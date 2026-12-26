"""ADR-018 / Stage 3.3 exact HMAC-SHA256 agent request authentication (zero backend imports).

Canonical message joined with single LF (0x0A) bytes:
    UPPERCASE_METHOD + "\\n" + RAW_PATH_AND_QUERY + "\\n" +
    UNIX_TIMESTAMP_SECONDS + "\\n" + BASE64URL_NONCE + "\\n" +
    LOWERCASE_HEX_SHA256_BODY
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time

from tymora_agent.security.credential_store import DEVICE_SECRET_LENGTH_BYTES, DeviceCredential

HEADER_DEVICE_ID = "X-Tymora-Device-Id"
HEADER_TIMESTAMP = "X-Tymora-Timestamp"
HEADER_NONCE = "X-Tymora-Nonce"
HEADER_SIGNATURE = "X-Tymora-Signature"

EMPTY_BODY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
NONCE_RANDOM_BYTES = 24  # 32 unpadded base64url chars (min 16B, max 64 chars)
HMAC_NONCE_MIN_DECODED_BYTES = 16
HMAC_NONCE_MAX_LENGTH = 64

_BASE64URL_NOPAD_RE = re.compile(r"^[A-Za-z0-9\-_]+$")
_ASCII_METHOD_RE = re.compile(r"^[A-Za-z]+$")


class HmacAuthError(ValueError):
    """Raised when HMAC signing inputs or secret material are invalid."""


def b64url_encode(data: bytes) -> str:
    """Encode bytes as strict unpadded RFC 4648 base64url ASCII text."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(encoded: str) -> bytes:
    """Strictly decode unpadded RFC 4648 base64url text (rejects padding and non-canonical form)."""
    if not isinstance(encoded, str) or not encoded or not _BASE64URL_NOPAD_RE.fullmatch(encoded):
        raise HmacAuthError("Invalid unpadded base64url encoding.")
    if len(encoded) % 4 == 1:
        raise HmacAuthError("Invalid unpadded base64url length.")
    padded = encoded + ("=" * ((4 - (len(encoded) % 4)) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise HmacAuthError("Failed to decode base64url data.") from exc
    if b64url_encode(decoded) != encoded:
        raise HmacAuthError("Non-canonical base64url encoding rejected.")
    return decoded


def decode_device_secret(encoded: str) -> bytes:
    """Decode and strictly verify a 32-byte unpadded base64url device HMAC secret."""
    raw = b64url_decode(encoded)
    if len(raw) != DEVICE_SECRET_LENGTH_BYTES:
        raise HmacAuthError(
            f"Decoded device secret must be exactly {DEVICE_SECRET_LENGTH_BYTES} bytes, got {len(raw)}."
        )
    return raw


def generate_nonce(num_bytes: int = NONCE_RANDOM_BYTES) -> str:
    """Generate a cryptographically random unpadded base64url nonce."""
    if num_bytes < HMAC_NONCE_MIN_DECODED_BYTES:
        raise HmacAuthError("Nonce entropy must be at least 16 bytes.")
    nonce = b64url_encode(secrets.token_bytes(num_bytes))
    if len(nonce) > HMAC_NONCE_MAX_LENGTH:
        raise HmacAuthError("Generated nonce exceeds maximum length.")
    return nonce


def validate_nonce(nonce_b64: str) -> str:
    if not isinstance(nonce_b64, str) or not (1 <= len(nonce_b64) <= HMAC_NONCE_MAX_LENGTH):
        raise HmacAuthError("Invalid request nonce format.")
    decoded = b64url_decode(nonce_b64)
    if len(decoded) < HMAC_NONCE_MIN_DECODED_BYTES:
        raise HmacAuthError("Request nonce entropy is below minimum requirement.")
    return nonce_b64


def build_canonical_message(
    *,
    method: str,
    raw_path_and_query: bytes,
    timestamp: int,
    nonce_b64: str,
    body: bytes,
) -> bytes:
    """Build exact byte-for-byte ADR-018 canonical HMAC request bytes."""
    if not isinstance(method, str) or not _ASCII_METHOD_RE.fullmatch(method):
        raise HmacAuthError("HTTP method must contain ASCII letters only.")
    if not isinstance(raw_path_and_query, (bytes, bytearray)):
        raise HmacAuthError("raw_path_and_query must be bytes.")
    path_bytes = bytes(raw_path_and_query)
    if not path_bytes.startswith(b"/") or b"\n" in path_bytes or b"\r" in path_bytes:
        raise HmacAuthError("raw_path_and_query must start with '/' and contain no CR/LF bytes.")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int):
        raise HmacAuthError("timestamp must be an integer Unix epoch second.")
    if not isinstance(body, (bytes, bytearray)):
        raise HmacAuthError("body must be bytes.")

    validated_nonce = validate_nonce(nonce_b64)
    body_sha256 = hashlib.sha256(bytes(body)).hexdigest() if body else EMPTY_BODY_SHA256

    return b"\n".join(
        [
            method.upper().encode("ascii"),
            path_bytes,
            str(timestamp).encode("ascii"),
            validated_nonce.encode("ascii"),
            body_sha256.encode("ascii"),
        ]
    )


def compute_signature_hex(*, secret: bytes, message: bytes) -> str:
    """Compute lowercase 64-char hex HMAC-SHA256 signature."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) != DEVICE_SECRET_LENGTH_BYTES:
        raise HmacAuthError(f"HMAC secret must be exactly {DEVICE_SECRET_LENGTH_BYTES} bytes.")
    return hmac.new(bytes(secret), message, hashlib.sha256).hexdigest()


def sign_request(
    *,
    credential: DeviceCredential,
    method: str,
    raw_path_and_query: bytes,
    body: bytes = b"",
    timestamp: int | None = None,
    nonce_b64: str | None = None,
) -> dict[str, str]:
    """Generate fresh ADR-018 HMAC authentication headers for one HTTP request attempt."""
    ts = int(time.time()) if timestamp is None else timestamp
    nonce = generate_nonce() if nonce_b64 is None else validate_nonce(nonce_b64)
    message = build_canonical_message(
        method=method,
        raw_path_and_query=raw_path_and_query,
        timestamp=ts,
        nonce_b64=nonce,
        body=body,
    )
    signature = compute_signature_hex(secret=credential.hmac_secret, message=message)
    return {
        HEADER_DEVICE_ID: credential.device_id,
        HEADER_TIMESTAMP: str(ts),
        HEADER_NONCE: nonce,
        HEADER_SIGNATURE: signature,
    }
