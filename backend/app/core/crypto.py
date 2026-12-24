"""Stage 3.3 cryptographic primitives: AES-256-GCM, HMAC-SHA256, and Ed25519."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from datetime import datetime
import hashlib
import hmac
import re
import secrets
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.jcs import canonicalize_jcs
from app.core.time import ensure_utc, to_utc_iso

# Exact ASCII domain separators terminated by a single LF byte (0x0A).
LEASE_DOMAIN_SEPARATOR = b"Tymora-Lease-v1\n"
SIGNING_CERT_DOMAIN_SEPARATOR = b"Tymora-SigningCert-v1\n"
KEY_REVOCATION_DOMAIN_SEPARATOR = b"Tymora-KeyRevocation-v1\n"

assert len(LEASE_DOMAIN_SEPARATOR) == 16
assert len(SIGNING_CERT_DOMAIN_SEPARATOR) == 22
assert len(KEY_REVOCATION_DOMAIN_SEPARATOR) == 24

EMPTY_BODY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

DEVICE_SECRET_LENGTH_BYTES = 32
AES_GCM_KEY_LENGTH_BYTES = 32
AES_GCM_NONCE_LENGTH_BYTES = 12
_SECRET_BLOB_PREFIX = b"v1\n"

HMAC_MAX_CLOCK_SKEW_SECONDS = 60
HMAC_NONCE_RETENTION_MINUTES = 10
HMAC_NONCE_MIN_DECODED_BYTES = 16
HMAC_NONCE_MAX_LENGTH = 64

_LOWER_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_BASE64URL_NOPAD_RE = re.compile(r"^[A-Za-z0-9\-_]+$")

_CERT_KEYS = frozenset({"schema_version", "kid", "algorithm", "public_key", "not_before", "not_after"})
_REVOCATION_KEYS = frozenset({"schema_version", "list_version", "issued_at", "expires_at", "revoked_kids"})


class CryptoOperationError(Exception):
    """Raised when a cryptographic operation fails closed."""


class CryptoVerificationError(CryptoOperationError):
    """Raised when a signature, certificate, or revocation list fails verification."""


# ---------------------------------------------------------------------------
# Base64url helpers (RFC 4648 §5, unpadded, strict)
# ---------------------------------------------------------------------------

def b64url_encode(data: bytes) -> str:
    """Encode bytes as unpadded base64url ASCII text."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(encoded: str) -> bytes:
    """Strictly decode unpadded base64url text; reject padding or invalid chars."""
    if not isinstance(encoded, str) or not encoded or not _BASE64URL_NOPAD_RE.fullmatch(encoded):
        raise CryptoOperationError("Invalid unpadded base64url encoding.")
    if len(encoded) % 4 == 1:
        raise CryptoOperationError("Invalid unpadded base64url length.")
    padded = encoded + ("=" * ((4 - (len(encoded) % 4)) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise CryptoOperationError("Failed to decode base64url data.") from exc
    if b64url_encode(decoded) != encoded:
        raise CryptoOperationError("Non-canonical base64url encoding rejected.")
    return decoded


# ---------------------------------------------------------------------------
# Enrollment tokens (one-way SHA-256 verifier)
# ---------------------------------------------------------------------------

def generate_enrollment_token() -> tuple[str, str]:
    """Generate a high-entropy one-time enrollment token and its SHA-256 verifier."""
    token = b64url_encode(secrets.token_bytes(32))
    return token, hash_enrollment_token(token)


def hash_enrollment_token(token: str) -> str:
    """Return the lowercase 64-char hex SHA-256 verifier for an enrollment token."""
    if not isinstance(token, str) or not token or token != token.strip():
        raise CryptoOperationError("Enrollment token must be a non-empty unpadded string.")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Device HMAC secrets & AES-256-GCM encryption at rest
# ---------------------------------------------------------------------------

def generate_device_secret() -> bytes:
    """Generate a unique cryptographically random 256-bit (32-byte) device secret."""
    return secrets.token_bytes(DEVICE_SECRET_LENGTH_BYTES)


def encode_device_secret(secret: bytes) -> str:
    """Encode a 32-byte device secret as unpadded base64url."""
    if len(secret) != DEVICE_SECRET_LENGTH_BYTES:
        raise CryptoOperationError("Device secret must be exactly 32 bytes.")
    return b64url_encode(secret)


def decode_device_secret(encoded: str) -> bytes:
    """Decode and validate a 32-byte device secret."""
    raw = b64url_decode(encoded)
    if len(raw) != DEVICE_SECRET_LENGTH_BYTES:
        raise CryptoOperationError("Decoded device secret must be exactly 32 bytes.")
    return raw


def _device_secret_aad(*, key_id: str, device_id: UUID | str) -> bytes:
    if not isinstance(key_id, str) or not key_id.strip():
        raise CryptoOperationError("Credential key ID must be a non-empty string.")
    device_str = str(device_id).strip()
    if not device_str:
        raise CryptoOperationError("Device ID must be a non-empty identifier.")
    return f"Tymora-DeviceSecret-v1\n{key_id.strip()}\n{device_str}".encode("utf-8")


def encrypt_device_secret(
    *,
    plaintext: bytes,
    master_key: bytes,
    key_id: str,
    device_id: UUID | str,
) -> bytes:
    """Encrypt a 32-byte device HMAC secret using AES-256-GCM bound to key_id and device_id."""
    if len(master_key) != AES_GCM_KEY_LENGTH_BYTES:
        raise CryptoOperationError("AES-256-GCM master key must be exactly 32 bytes.")
    if len(plaintext) != DEVICE_SECRET_LENGTH_BYTES:
        raise CryptoOperationError("Device secret plaintext must be exactly 32 bytes.")
    nonce = secrets.token_bytes(AES_GCM_NONCE_LENGTH_BYTES)
    aad = _device_secret_aad(key_id=key_id, device_id=device_id)
    ciphertext = AESGCM(master_key).encrypt(nonce, plaintext, aad)
    return _SECRET_BLOB_PREFIX + nonce + ciphertext


def decrypt_device_secret(
    *,
    blob: bytes,
    master_key: bytes,
    key_id: str,
    device_id: UUID | str,
) -> bytes:
    """Decrypt and authenticate an AES-256-GCM device HMAC secret blob."""
    if len(master_key) != AES_GCM_KEY_LENGTH_BYTES:
        raise CryptoOperationError("AES-256-GCM master key must be exactly 32 bytes.")
    min_len = len(_SECRET_BLOB_PREFIX) + AES_GCM_NONCE_LENGTH_BYTES + DEVICE_SECRET_LENGTH_BYTES + 16
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < min_len:
        raise CryptoOperationError("Encrypted device credential blob is corrupted or truncated.")
    raw = bytes(blob)
    if not raw.startswith(_SECRET_BLOB_PREFIX):
        raise CryptoOperationError("Unsupported encrypted device credential format.")
    nonce_start = len(_SECRET_BLOB_PREFIX)
    nonce_end = nonce_start + AES_GCM_NONCE_LENGTH_BYTES
    nonce = raw[nonce_start:nonce_end]
    ciphertext = raw[nonce_end:]
    aad = _device_secret_aad(key_id=key_id, device_id=device_id)
    try:
        plaintext = AESGCM(master_key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise CryptoOperationError("Device credential authentication failed.") from exc
    if len(plaintext) != DEVICE_SECRET_LENGTH_BYTES:
        raise CryptoOperationError("Decrypted device secret has unexpected length.")
    return plaintext


# ---------------------------------------------------------------------------
# HMAC-SHA256 agent request authentication
# ---------------------------------------------------------------------------

def validate_hmac_nonce(nonce_b64: str) -> str:
    """Validate an unpadded base64url request nonce."""
    if not isinstance(nonce_b64, str) or not (1 <= len(nonce_b64) <= HMAC_NONCE_MAX_LENGTH):
        raise CryptoVerificationError("Invalid request nonce format.")
    decoded = b64url_decode(nonce_b64)
    if len(decoded) < HMAC_NONCE_MIN_DECODED_BYTES:
        raise CryptoVerificationError("Request nonce entropy is below minimum requirement.")
    return nonce_b64


def build_canonical_hmac_message(
    *,
    method: str,
    raw_path: bytes,
    query_string: bytes,
    timestamp: int,
    nonce_b64: str,
    body: bytes,
) -> bytes:
    """Construct the exact byte-for-byte canonical HMAC request message.

    Format joined with single LF (0x0A) bytes:
      UPPERCASE_METHOD + "\\n" + RAW_PATH_AND_QUERY + "\\n" +
      UNIX_TIMESTAMP_SECONDS + "\\n" + BASE64URL_NONCE + "\\n" +
      LOWERCASE_HEX_SHA256_BODY
    """
    if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z]+", method):
        raise CryptoVerificationError("HTTP method must contain ASCII letters only.")
    if not isinstance(raw_path, (bytes, bytearray)) or not isinstance(query_string, (bytes, bytearray)):
        raise CryptoVerificationError("raw_path and query_string must be bytes.")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int):
        raise CryptoVerificationError("Request timestamp must be an integer unix epoch second.")
    if not isinstance(body, (bytes, bytearray)):
        raise CryptoVerificationError("Request body must be bytes.")

    validated_nonce = validate_hmac_nonce(nonce_b64)
    raw_path_bytes = bytes(raw_path)
    query_bytes = bytes(query_string)
    if b"\n" in raw_path_bytes or b"\r" in raw_path_bytes:
        raise CryptoVerificationError("raw_path must not contain raw CR or LF control bytes.")
    if b"\n" in query_bytes or b"\r" in query_bytes:
        raise CryptoVerificationError("query_string must not contain raw CR or LF control bytes.")
    raw_path_and_query = raw_path_bytes + (b"?" + query_bytes if query_bytes else b"")
    body_sha256 = hashlib.sha256(bytes(body)).hexdigest() if body else EMPTY_BODY_SHA256

    return b"\n".join(
        [
            method.upper().encode("ascii"),
            raw_path_and_query,
            str(timestamp).encode("ascii"),
            validated_nonce.encode("ascii"),
            body_sha256.encode("ascii"),
        ]
    )


def compute_hmac_signature(*, secret: bytes, message: bytes) -> str:
    """Compute lowercase hexadecimal HMAC-SHA256 signature."""
    if len(secret) != DEVICE_SECRET_LENGTH_BYTES:
        raise CryptoOperationError("HMAC secret must be exactly 32 bytes.")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def verify_hmac_signature(*, secret: bytes, message: bytes, signature_hex: str) -> bool:
    """Constant-time verification of a lowercase 64-char hex HMAC-SHA256 signature."""
    if not isinstance(signature_hex, str) or not _LOWER_HEX_64_RE.fullmatch(signature_hex):
        return False
    expected = compute_hmac_signature(secret=secret, message=message)
    return hmac.compare_digest(expected, signature_hex)


# ---------------------------------------------------------------------------
# Ed25519 signing, certificates, and key-revocation lists
# ---------------------------------------------------------------------------

def _parse_utc_iso(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise CryptoVerificationError(f"{field_name} must be a UTC ISO-8601 string ending in 'Z'.")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise CryptoVerificationError(f"{field_name} is not a valid ISO-8601 timestamp.") from exc
    return ensure_utc(parsed)


def sign_with_domain(
    *,
    private_key: Ed25519PrivateKey,
    domain_separator: bytes,
    payload: Mapping[str, Any],
) -> str:
    """Sign domain_separator + JCS(payload) using Ed25519 and return unpadded base64url."""
    if domain_separator not in {
        LEASE_DOMAIN_SEPARATOR,
        SIGNING_CERT_DOMAIN_SEPARATOR,
        KEY_REVOCATION_DOMAIN_SEPARATOR,
    }:
        raise CryptoOperationError("Unsupported Ed25519 domain separator.")
    message = domain_separator + canonicalize_jcs(payload)
    signature = private_key.sign(message)
    return b64url_encode(signature)


def verify_with_domain(
    *,
    public_key: Ed25519PublicKey,
    domain_separator: bytes,
    payload: Mapping[str, Any],
    signature_b64: str,
) -> None:
    """Verify an Ed25519 signature over domain_separator + JCS(payload)."""
    if domain_separator not in {
        LEASE_DOMAIN_SEPARATOR,
        SIGNING_CERT_DOMAIN_SEPARATOR,
        KEY_REVOCATION_DOMAIN_SEPARATOR,
    }:
        raise CryptoOperationError("Unsupported Ed25519 domain separator.")
    signature = b64url_decode(signature_b64)
    if len(signature) != 64:
        raise CryptoVerificationError("Ed25519 signature must be exactly 64 bytes.")
    message = domain_separator + canonicalize_jcs(payload)
    try:
        public_key.verify(signature, message)
    except InvalidSignature as exc:
        raise CryptoVerificationError("Ed25519 signature verification failed.") from exc


def sign_lease_payload(*, private_key: Ed25519PrivateKey, payload: Mapping[str, Any]) -> str:
    """Sign a lease contract payload using the exact 16-byte lease domain separator."""
    return sign_with_domain(
        private_key=private_key,
        domain_separator=LEASE_DOMAIN_SEPARATOR,
        payload=payload,
    )


def verify_lease_payload(
    *,
    public_key: Ed25519PublicKey,
    payload: Mapping[str, Any],
    signature_b64: str,
) -> None:
    """Verify a lease contract payload signature using the exact 16-byte lease domain separator."""
    verify_with_domain(
        public_key=public_key,
        domain_separator=LEASE_DOMAIN_SEPARATOR,
        payload=payload,
        signature_b64=signature_b64,
    )


def create_signing_certificate(
    *,
    root_private_key: Ed25519PrivateKey,
    kid: str,
    online_public_key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    schema_version: int = 1,
) -> tuple[dict[str, Any], str]:
    """Create a root-signed online Ed25519 signing-key certificate."""
    nb = ensure_utc(not_before)
    na = ensure_utc(not_after)
    if nb >= na:
        raise CryptoOperationError("Certificate not_before must be strictly before not_after.")
    if not isinstance(kid, str) or not kid.strip():
        raise CryptoOperationError("Certificate kid must be non-empty.")
    certificate: dict[str, Any] = {
        "schema_version": schema_version,
        "kid": kid.strip(),
        "algorithm": "Ed25519",
        "public_key": b64url_encode(online_public_key.public_bytes_raw()),
        "not_before": to_utc_iso(nb),
        "not_after": to_utc_iso(na),
    }
    signature = sign_with_domain(
        private_key=root_private_key,
        domain_separator=SIGNING_CERT_DOMAIN_SEPARATOR,
        payload=certificate,
    )
    return certificate, signature


def verify_signing_certificate(
    *,
    root_public_key: Ed25519PublicKey,
    certificate: Mapping[str, Any],
    root_signature: str,
    now_utc: datetime,
    expected_kid: str | None = None,
) -> Ed25519PublicKey:
    """Validate and verify a root-signed online Ed25519 signing-key certificate."""
    if not isinstance(certificate, Mapping) or set(certificate.keys()) != _CERT_KEYS:
        raise CryptoVerificationError("Signing certificate schema keys do not match contract.")
    if type(certificate["schema_version"]) is not int or certificate["schema_version"] != 1:
        raise CryptoVerificationError("Unsupported signing certificate schema_version.")
    kid = certificate["kid"]
    if not isinstance(kid, str) or not kid.strip() or kid != kid.strip():
        raise CryptoVerificationError("Signing certificate kid must be a non-empty trimmed string.")
    if expected_kid is not None and kid != expected_kid:
        raise CryptoVerificationError("Signing certificate kid does not match expected key ID.")
    if certificate["algorithm"] != "Ed25519":
        raise CryptoVerificationError("Signing certificate algorithm must be 'Ed25519'.")
    raw_pub = b64url_decode(certificate["public_key"])
    if len(raw_pub) != 32:
        raise CryptoVerificationError("Signing certificate public_key must be a 32-byte raw Ed25519 key.")
    nb = _parse_utc_iso(certificate["not_before"], "not_before")
    na = _parse_utc_iso(certificate["not_after"], "not_after")
    if nb >= na:
        raise CryptoVerificationError("Signing certificate validity interval is invalid.")
    current = ensure_utc(now_utc)
    if current < nb or current >= na:
        raise CryptoVerificationError("Signing certificate is not currently valid.")

    verify_with_domain(
        public_key=root_public_key,
        domain_separator=SIGNING_CERT_DOMAIN_SEPARATOR,
        payload=certificate,
        signature_b64=root_signature,
    )
    try:
        return Ed25519PublicKey.from_public_bytes(raw_pub)
    except ValueError as exc:
        raise CryptoVerificationError("Invalid Ed25519 public key bytes in certificate.") from exc


def create_key_revocation_list(
    *,
    root_private_key: Ed25519PrivateKey,
    list_version: int,
    issued_at: datetime,
    expires_at: datetime,
    revoked_kids: list[str] | tuple[str, ...],
    schema_version: int = 1,
) -> tuple[dict[str, Any], str]:
    """Create a root-signed Ed25519 key-revocation list."""
    if type(list_version) is not int or list_version < 1:
        raise CryptoOperationError("Revocation list_version must be a positive integer.")
    issued = ensure_utc(issued_at)
    expires = ensure_utc(expires_at)
    if issued >= expires:
        raise CryptoOperationError("Revocation list issued_at must be strictly before expires_at.")
    normalized_kids = sorted({k.strip() for k in revoked_kids if isinstance(k, str) and k.strip()})
    if len(normalized_kids) != len(revoked_kids):
        raise CryptoOperationError("Revocation list revoked_kids must be unique non-empty strings.")
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "list_version": list_version,
        "issued_at": to_utc_iso(issued),
        "expires_at": to_utc_iso(expires),
        "revoked_kids": normalized_kids,
    }
    signature = sign_with_domain(
        private_key=root_private_key,
        domain_separator=KEY_REVOCATION_DOMAIN_SEPARATOR,
        payload=payload,
    )
    return payload, signature


def verify_key_revocation_list(
    *,
    root_public_key: Ed25519PublicKey,
    revocation_list: Mapping[str, Any],
    root_signature: str,
    now_utc: datetime,
    min_list_version: int | None = None,
) -> dict[str, Any]:
    """Validate and verify a root-signed key-revocation list, rejecting rollbacks and expiry."""
    if not isinstance(revocation_list, Mapping) or set(revocation_list.keys()) != _REVOCATION_KEYS:
        raise CryptoVerificationError("Key revocation list schema keys do not match contract.")
    if type(revocation_list["schema_version"]) is not int or revocation_list["schema_version"] != 1:
        raise CryptoVerificationError("Unsupported key revocation list schema_version.")
    list_version = revocation_list["list_version"]
    if type(list_version) is not int or list_version < 1:
        raise CryptoVerificationError("Key revocation list_version must be a positive integer.")
    if min_list_version is not None and list_version < min_list_version:
        raise CryptoVerificationError("Key revocation list rollback rejected.")
    issued = _parse_utc_iso(revocation_list["issued_at"], "issued_at")
    expires = _parse_utc_iso(revocation_list["expires_at"], "expires_at")
    if issued >= expires:
        raise CryptoVerificationError("Key revocation list validity interval is invalid.")
    current = ensure_utc(now_utc)
    if current < issued or current >= expires:
        raise CryptoVerificationError("Key revocation list is not currently valid.")
    revoked_kids = revocation_list["revoked_kids"]
    if (
        not isinstance(revoked_kids, list)
        or not all(isinstance(k, str) and k and k == k.strip() for k in revoked_kids)
        or revoked_kids != sorted(set(revoked_kids))
    ):
        raise CryptoVerificationError("Key revocation list revoked_kids must be sorted unique strings.")

    verify_with_domain(
        public_key=root_public_key,
        domain_separator=KEY_REVOCATION_DOMAIN_SEPARATOR,
        payload=revocation_list,
        signature_b64=root_signature,
    )
    return dict(revocation_list)
