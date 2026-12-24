"""OS-protected key custody and fail-closed startup key validation (D6).

Supports:
- Windows DPAPI (CryptProtectData / CryptUnprotectData under current service identity).
- Protected filesystem / Linux systemd LoadCredential secret files (strict POSIX
  permissions check rejecting group/other access bits).

Never falls back to hardcoded keys, environment-variable plaintext secrets, or a
general-purpose security bypass flag.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from app.core.config import Settings
from app.core.crypto import (
    AES_GCM_KEY_LENGTH_BYTES,
    CryptoOperationError,
    CryptoVerificationError,
    verify_key_revocation_list,
    verify_signing_certificate,
)
from app.core.time import utc_now

_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class CryptoKeyConfigurationError(RuntimeError):
    """Raised when required cryptographic key material is missing, corrupted, or mismatched."""


# ---------------------------------------------------------------------------
# Windows DPAPI helpers
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL


def dpapi_protect(plaintext: bytes, *, description: str = "Tymora") -> bytes:
    """Protect bytes using Windows DPAPI under the current user/service identity."""
    if sys.platform != "win32":
        raise CryptoKeyConfigurationError("Windows DPAPI is only available on Windows.")
    if not plaintext:
        raise CryptoKeyConfigurationError("Cannot DPAPI-protect empty secret bytes.")
    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DATA_BLOB(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        description,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise CryptoKeyConfigurationError("Windows DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(protected: bytes) -> bytes:
    """Unprotect bytes using Windows DPAPI under the current user/service identity."""
    if sys.platform != "win32":
        raise CryptoKeyConfigurationError("Windows DPAPI is only available on Windows.")
    if not protected:
        raise CryptoKeyConfigurationError("DPAPI blob is empty.")
    buf = ctypes.create_string_buffer(protected, len(protected))
    in_blob = _DATA_BLOB(len(protected), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise CryptoKeyConfigurationError("Windows DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


# ---------------------------------------------------------------------------
# Protected file loading (Linux systemd LoadCredential / restricted secret file)
# ---------------------------------------------------------------------------

def _read_secret_file(path_str: str, *, label: str, use_dpapi: bool) -> bytes:
    path = Path(path_str)
    if not path.is_file():
        raise CryptoKeyConfigurationError(f"Required {label} file does not exist.")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise CryptoKeyConfigurationError(
                f"Required {label} file has overly permissive POSIX mode {oct(mode)}; group/other access forbidden."
            )
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CryptoKeyConfigurationError(f"Failed to read required {label} file.") from exc
    if not raw:
        raise CryptoKeyConfigurationError(f"Required {label} file is empty.")
    return dpapi_unprotect(raw) if use_dpapi else raw


def _read_public_file(path_str: str, *, label: str) -> bytes:
    path = Path(path_str)
    if not path.is_file():
        raise CryptoKeyConfigurationError(f"Required {label} file does not exist.")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CryptoKeyConfigurationError(f"Failed to read required {label} file.") from exc
    if not raw:
        raise CryptoKeyConfigurationError(f"Required {label} file is empty.")
    return raw


def _load_ed25519_private_key(raw: bytes) -> Ed25519PrivateKey:
    if len(raw) == 32:
        return Ed25519PrivateKey.from_private_bytes(raw)
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except Exception as exc:
        raise CryptoKeyConfigurationError("Ed25519 private signing key is corrupted or unsupported.") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise CryptoKeyConfigurationError("Configured signing private key is not an Ed25519 key.")
    return key


def _load_ed25519_public_key(raw: bytes) -> Ed25519PublicKey:
    if len(raw) == 32:
        return Ed25519PublicKey.from_public_bytes(raw)
    try:
        key = serialization.load_pem_public_key(raw)
    except Exception as exc:
        raise CryptoKeyConfigurationError("Offline root public key is corrupted or unsupported.") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise CryptoKeyConfigurationError("Configured offline root public key is not an Ed25519 key.")
    return key


@dataclass(frozen=True, slots=True)
class CryptoRuntimeContext:
    """Validated runtime cryptographic key context attached to FastAPI app.state."""

    hmac_master_key_id: str
    hmac_master_key: bytes = field(repr=False)
    signing_key_id: str
    signing_private_key: Ed25519PrivateKey = field(repr=False)
    signing_certificate: dict[str, Any]
    signing_certificate_signature: str
    root_public_key: Ed25519PublicKey = field(repr=False)
    key_revocation_list: dict[str, Any]
    key_revocation_list_signature: str


def _has_any_crypto_setting(settings: Settings) -> bool:
    return any(
        [
            settings.hmac_master_key_id,
            settings.hmac_master_key_file,
            settings.hmac_master_key_dpapi_file,
            settings.signing_key_id,
            settings.signing_private_key_file,
            settings.signing_private_key_dpapi_file,
            settings.signing_certificate_file,
            settings.root_public_key_file,
            settings.key_revocation_list_file,
        ]
    )


def load_and_validate_crypto_context(
    settings: Settings,
    *,
    now_utc: datetime | None = None,
) -> CryptoRuntimeContext | None:
    """Load and strictly validate OS-protected HMAC and Ed25519 key material.

    - In ``development`` and ``production``: ALWAYS fails closed if any required
      key, certificate, or root public key is missing, corrupted, expired, or
      mismatched.
    - In ``test``: validates strictly whenever any crypto setting is provided;
      returns ``None`` only when zero crypto settings are provided (legacy test
      isolation without introducing a bypass flag or dummy keys).
    """
    if settings.env == "test" and not _has_any_crypto_setting(settings):
        return None

    if not settings.hmac_master_key_id or not settings.hmac_master_key_id.strip():
        raise CryptoKeyConfigurationError("TYMORA_HMAC_MASTER_KEY_ID is required.")
    if bool(settings.hmac_master_key_file) == bool(settings.hmac_master_key_dpapi_file):
        raise CryptoKeyConfigurationError(
            "Configure exactly one of TYMORA_HMAC_MASTER_KEY_FILE or TYMORA_HMAC_MASTER_KEY_DPAPI_FILE."
        )

    if not settings.signing_key_id or not settings.signing_key_id.strip():
        raise CryptoKeyConfigurationError("TYMORA_SIGNING_KEY_ID is required.")
    if bool(settings.signing_private_key_file) == bool(settings.signing_private_key_dpapi_file):
        raise CryptoKeyConfigurationError(
            "Configure exactly one of TYMORA_SIGNING_PRIVATE_KEY_FILE or TYMORA_SIGNING_PRIVATE_KEY_DPAPI_FILE."
        )
    if not settings.signing_certificate_file:
        raise CryptoKeyConfigurationError("TYMORA_SIGNING_CERTIFICATE_FILE is required.")
    if not settings.root_public_key_file:
        raise CryptoKeyConfigurationError("TYMORA_ROOT_PUBLIC_KEY_FILE is required.")
    if not settings.key_revocation_list_file:
        raise CryptoKeyConfigurationError("TYMORA_KEY_REVOCATION_LIST_FILE is required.")

    hmac_master_key = _read_secret_file(
        settings.hmac_master_key_dpapi_file or settings.hmac_master_key_file or "",
        label="HMAC master key",
        use_dpapi=bool(settings.hmac_master_key_dpapi_file),
    )
    if len(hmac_master_key) != AES_GCM_KEY_LENGTH_BYTES:
        raise CryptoKeyConfigurationError("HMAC master key must be exactly 32 raw bytes.")

    signing_raw = _read_secret_file(
        settings.signing_private_key_dpapi_file or settings.signing_private_key_file or "",
        label="Ed25519 signing private key",
        use_dpapi=bool(settings.signing_private_key_dpapi_file),
    )
    signing_private_key = _load_ed25519_private_key(signing_raw)

    root_raw = _read_public_file(settings.root_public_key_file, label="offline root public key")
    root_public_key = _load_ed25519_public_key(root_raw)

    cert_raw = _read_public_file(settings.signing_certificate_file, label="signing certificate")
    try:
        cert_bundle = json.loads(cert_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoKeyConfigurationError("Signing certificate file is not valid UTF-8 JSON.") from exc
    if not isinstance(cert_bundle, dict) or set(cert_bundle.keys()) != {"certificate", "root_signature"}:
        raise CryptoKeyConfigurationError(
            "Signing certificate file must contain exactly 'certificate' and 'root_signature'."
        )
    certificate = cert_bundle["certificate"]
    root_signature = cert_bundle["root_signature"]

    resolved_now = now_utc or utc_now()
    try:
        cert_pub = verify_signing_certificate(
            root_public_key=root_public_key,
            certificate=certificate,
            root_signature=root_signature,
            now_utc=resolved_now,
            expected_kid=settings.signing_key_id.strip(),
        )
    except (CryptoOperationError, CryptoVerificationError) as exc:
        raise CryptoKeyConfigurationError(f"Signing certificate validation failed: {exc}") from exc

    if cert_pub.public_bytes_raw() != signing_private_key.public_key().public_bytes_raw():
        raise CryptoKeyConfigurationError(
            "Active Ed25519 signing private key does not match its root-signed certificate public key."
        )

    rev_raw = _read_public_file(
        settings.key_revocation_list_file, label="key revocation list"
    )
    try:
        rev_bundle = json.loads(rev_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoKeyConfigurationError(
            "Key revocation list file is not valid UTF-8 JSON."
        ) from exc
    if not isinstance(rev_bundle, dict) or set(rev_bundle.keys()) != {
        "revocation_list",
        "root_signature",
    }:
        raise CryptoKeyConfigurationError(
            "Key revocation list file must contain exactly 'revocation_list' and 'root_signature'."
        )
    revocation_list = rev_bundle["revocation_list"]
    rev_signature = rev_bundle["root_signature"]
    try:
        verified_rev_list = verify_key_revocation_list(
            root_public_key=root_public_key,
            revocation_list=revocation_list,
            root_signature=rev_signature,
            now_utc=resolved_now,
        )
    except (CryptoOperationError, CryptoVerificationError) as exc:
        raise CryptoKeyConfigurationError(
            f"Key revocation list validation failed: {exc}"
        ) from exc

    active_kid = settings.signing_key_id.strip()
    if active_kid in verified_rev_list["revoked_kids"]:
        raise CryptoKeyConfigurationError(
            f"Active signing key ID {active_kid!r} is revoked in the configured key revocation list."
        )

    return CryptoRuntimeContext(
        hmac_master_key_id=settings.hmac_master_key_id.strip(),
        hmac_master_key=hmac_master_key,
        signing_key_id=active_kid,
        signing_private_key=signing_private_key,
        signing_certificate=dict(certificate),
        signing_certificate_signature=root_signature,
        root_public_key=root_public_key,
        key_revocation_list=verified_rev_list,
        key_revocation_list_signature=rev_signature,
    )
