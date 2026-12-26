"""Stage 3.3 Ed25519 signature, certificate, KRL, and lease contract verifier (Slice J).

Enforces the exact ADR-018 / Stage 3.3 D5 verification protocol using pinned offline
root trust material and strict RFC 8785 JCS canonicalization. Zero backend imports.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tymora_agent.security.jcs import JCSSerializationError, canonicalize_jcs

# Exact ASCII domain separators terminated by a single LF byte (0x0A).
LEASE_DOMAIN_SEPARATOR = b"Tymora-Lease-v1\n"
SIGNING_CERT_DOMAIN_SEPARATOR = b"Tymora-SigningCert-v1\n"
KEY_REVOCATION_DOMAIN_SEPARATOR = b"Tymora-KeyRevocation-v1\n"

SUPPORTED_DOMAINS = frozenset(
    {
        LEASE_DOMAIN_SEPARATOR,
        SIGNING_CERT_DOMAIN_SEPARATOR,
        KEY_REVOCATION_DOMAIN_SEPARATOR,
    }
)

_BASE64URL_NOPAD_RE = re.compile(r"^[A-Za-z0-9\-_]+$")
_LOWER_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")

_CERT_ENVELOPE_KEYS = frozenset({"certificate", "root_signature"})
_KRL_ENVELOPE_KEYS = frozenset({"revocation_list", "root_signature"})
_LEASE_CONTRACT_KEYS = frozenset({"payload", "signature", "signing_certificate"})

_CERT_KEYS = frozenset(
    {"schema_version", "kid", "algorithm", "public_key", "not_before", "not_after"}
)
_REVOCATION_KEYS = frozenset(
    {"schema_version", "list_version", "issued_at", "expires_at", "revoked_kids"}
)
_LEASE_PAYLOAD_KEYS = frozenset(
    {
        "authorized_seconds",
        "contract_version",
        "device_id",
        "entertainment_session_id",
        "entitlement_type",
        "expires_at",
        "extension_authorization_id",
        "issued_at",
        "kid",
        "lease_id",
        "policy_snapshot_hash",
        "sequence_number",
        "target_snapshot_hash",
    }
)


class VerificationError(ValueError):
    """Base error raised when any cryptographic verification check fails closed."""


class TrustAnchorError(VerificationError):
    """Raised when the pinned offline root public key is missing or invalid."""


class CertificateVerificationError(VerificationError):
    """Raised when a root-signed online signing certificate fails validation."""


class RevocationListError(VerificationError):
    """Raised when a root-signed KRL is malformed, invalid, expired, or rolled back."""


class KeyRevokedError(VerificationError):
    """Raised when a signing key ID is listed as revoked in the verified KRL."""


class LeaseVerificationError(VerificationError):
    """Raised when a signed lease contract fails schema, binding, validity, or signature checks."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode_strict(encoded: Any, *, field_name: str) -> bytes:
    if not isinstance(encoded, str) or not encoded or not _BASE64URL_NOPAD_RE.fullmatch(encoded):
        raise VerificationError(f"{field_name} must be non-empty unpadded base64url text.")
    if len(encoded) % 4 == 1:
        raise VerificationError(f"{field_name} has invalid unpadded base64url length.")
    padded = encoded + ("=" * ((4 - (len(encoded) % 4)) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise VerificationError(f"{field_name} failed base64url decoding.") from exc
    if _b64url_encode(decoded) != encoded:
        raise VerificationError(f"{field_name} uses non-canonical base64url encoding.")
    return decoded


def _ensure_aware_utc(dt: datetime, field_name: str) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise VerificationError(f"{field_name} must be a timezone-aware UTC datetime.")
    return dt.astimezone(timezone.utc)


def _parse_utc_iso_strict(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise VerificationError(f"{field_name} must be a UTC ISO-8601 string ending in 'Z'.")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise VerificationError(f"{field_name} is not a valid ISO-8601 timestamp.") from exc
    return _ensure_aware_utc(parsed, field_name)


def _validate_uuidv4(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise VerificationError(f"{field_name} must be a UUIDv4 string.")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise VerificationError(f"{field_name} is not a valid UUID.") from exc
    if parsed.version != 4 or str(parsed) != value:
        raise VerificationError(f"{field_name} must be a canonical lowercase UUIDv4 string.")
    return value


def _validate_hex_sha256(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not _LOWER_HEX_64_RE.fullmatch(value):
        raise VerificationError(f"{field_name} must be a lowercase 64-character hex SHA-256.")
    return value


def _validate_trimmed_id(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise VerificationError(f"{field_name} must be a non-empty trimmed string.")
    return value


def _verify_ed25519_jcs(
    *,
    public_key: Ed25519PublicKey,
    domain_separator: bytes,
    payload: Mapping[str, Any],
    signature_b64: Any,
    error_cls: type[VerificationError],
) -> None:
    if domain_separator not in SUPPORTED_DOMAINS:
        raise error_cls("Unsupported Ed25519 domain separator.")
    try:
        signature = _b64url_decode_strict(signature_b64, field_name="signature")
    except VerificationError as exc:
        raise error_cls(str(exc)) from exc
    if len(signature) != 64:
        raise error_cls("Ed25519 signature must be exactly 64 bytes.")
    try:
        canonical = canonicalize_jcs(payload)
    except JCSSerializationError as exc:
        raise error_cls(f"Signed payload failed strict RFC 8785 JCS canonicalization: {exc}") from exc
    message = domain_separator + canonical
    try:
        public_key.verify(signature, message)
    except InvalidSignature as exc:
        raise error_cls("Ed25519 signature verification failed.") from exc


@dataclass(frozen=True, slots=True)
class PinnedTrustAnchor:
    """Immutable pinned offline Ed25519 root public key trust anchor.

    Never construct this from an unverified HTTP response payload.
    """

    public_key: Ed25519PublicKey = field(repr=False)
    fingerprint_sha256: str

    @classmethod
    def from_raw_bytes(cls, raw: bytes) -> PinnedTrustAnchor:
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 32:
            raise TrustAnchorError("Pinned offline root Ed25519 public key must be exactly 32 raw bytes.")
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes(raw))
        except ValueError as exc:
            raise TrustAnchorError("Invalid raw Ed25519 root public key bytes.") from exc
        fp = hashlib.sha256(bytes(raw)).hexdigest()
        return cls(public_key=key, fingerprint_sha256=fp)

    @classmethod
    def from_base64url(cls, encoded: str) -> PinnedTrustAnchor:
        try:
            raw = _b64url_decode_strict(encoded, field_name="root_public_key")
        except VerificationError as exc:
            raise TrustAnchorError(str(exc)) from exc
        return cls.from_raw_bytes(raw)

    @classmethod
    def from_pem(cls, pem_bytes: bytes) -> PinnedTrustAnchor:
        if not isinstance(pem_bytes, (bytes, bytearray)) or not pem_bytes:
            raise TrustAnchorError("Pinned offline root public key PEM must be non-empty bytes.")
        try:
            key = serialization.load_pem_public_key(bytes(pem_bytes))
        except Exception as exc:
            raise TrustAnchorError("Pinned offline root public key PEM is invalid.") from exc
        if not isinstance(key, Ed25519PublicKey):
            raise TrustAnchorError("Pinned offline root public key must be Ed25519.")
        raw = key.public_bytes_raw()
        return cls(public_key=key, fingerprint_sha256=hashlib.sha256(raw).hexdigest())


@dataclass(frozen=True, slots=True)
class VerifiedSigningCertificate:
    kid: str
    public_key: Ed25519PublicKey = field(repr=False)
    not_before: datetime
    not_after: datetime


@dataclass(frozen=True, slots=True)
class VerifiedKeyRevocationList:
    list_version: int
    issued_at: datetime
    expires_at: datetime
    revoked_kids: frozenset[str]


@dataclass(frozen=True, slots=True)
class VerifiedLeaseContract:
    lease_id: str
    entertainment_session_id: str
    device_id: str
    sequence_number: int
    entitlement_type: str
    authorized_seconds: int
    issued_at: datetime
    expires_at: datetime
    target_snapshot_hash: str
    policy_snapshot_hash: str
    signing_key_id: str
    contract_version: int
    extension_authorization_id: str | None


def verify_signing_certificate_envelope(
    *,
    trust_anchor: PinnedTrustAnchor,
    envelope: Mapping[str, Any],
    now_utc: datetime,
    expected_kid: str | None = None,
) -> VerifiedSigningCertificate:
    """Validate and verify a root-signed online Ed25519 signing-certificate envelope."""
    if not isinstance(trust_anchor, PinnedTrustAnchor):
        raise TrustAnchorError("trust_anchor must be a PinnedTrustAnchor instance.")
    if not isinstance(envelope, Mapping) or set(envelope.keys()) != _CERT_ENVELOPE_KEYS:
        raise CertificateVerificationError(
            "Signing certificate envelope must contain exactly 'certificate' and 'root_signature'."
        )
    certificate = envelope["certificate"]
    root_signature = envelope["root_signature"]
    if not isinstance(certificate, Mapping) or set(certificate.keys()) != _CERT_KEYS:
        raise CertificateVerificationError("Signing certificate schema keys do not match contract.")
    if type(certificate["schema_version"]) is not int or certificate["schema_version"] != 1:
        raise CertificateVerificationError("Unsupported signing certificate schema_version.")

    try:
        kid = _validate_trimmed_id(certificate["kid"], "kid")
        if expected_kid is not None and kid != expected_kid:
            raise CertificateVerificationError("Signing certificate kid does not match expected key ID.")
        if certificate["algorithm"] != "Ed25519":
            raise CertificateVerificationError("Signing certificate algorithm must be 'Ed25519'.")
        raw_pub = _b64url_decode_strict(certificate["public_key"], field_name="public_key")
        if len(raw_pub) != 32:
            raise CertificateVerificationError(
                "Signing certificate public_key must be a 32-byte raw Ed25519 key."
            )
        nb = _parse_utc_iso_strict(certificate["not_before"], "not_before")
        na = _parse_utc_iso_strict(certificate["not_after"], "not_after")
        current = _ensure_aware_utc(now_utc, "now_utc")
    except VerificationError as exc:
        if isinstance(exc, CertificateVerificationError):
            raise
        raise CertificateVerificationError(str(exc)) from exc

    if nb >= na:
        raise CertificateVerificationError("Signing certificate validity interval is invalid.")
    if current < nb or current >= na:
        raise CertificateVerificationError("Signing certificate is not currently valid.")

    _verify_ed25519_jcs(
        public_key=trust_anchor.public_key,
        domain_separator=SIGNING_CERT_DOMAIN_SEPARATOR,
        payload=certificate,
        signature_b64=root_signature,
        error_cls=CertificateVerificationError,
    )
    try:
        online_pub = Ed25519PublicKey.from_public_bytes(raw_pub)
    except ValueError as exc:
        raise CertificateVerificationError("Invalid Ed25519 public key bytes in certificate.") from exc
    return VerifiedSigningCertificate(
        kid=kid,
        public_key=online_pub,
        not_before=nb,
        not_after=na,
    )


def verify_key_revocation_list_envelope(
    *,
    trust_anchor: PinnedTrustAnchor,
    envelope: Mapping[str, Any],
    now_utc: datetime,
    min_list_version: int | None = None,
) -> VerifiedKeyRevocationList:
    """Validate and verify a root-signed Ed25519 KRL envelope, rejecting expiry and rollbacks."""
    if not isinstance(trust_anchor, PinnedTrustAnchor):
        raise TrustAnchorError("trust_anchor must be a PinnedTrustAnchor instance.")
    if not isinstance(envelope, Mapping) or set(envelope.keys()) != _KRL_ENVELOPE_KEYS:
        raise RevocationListError(
            "Key revocation list envelope must contain exactly 'revocation_list' and 'root_signature'."
        )
    rev_list = envelope["revocation_list"]
    root_signature = envelope["root_signature"]
    if not isinstance(rev_list, Mapping) or set(rev_list.keys()) != _REVOCATION_KEYS:
        raise RevocationListError("Key revocation list schema keys do not match contract.")
    if type(rev_list["schema_version"]) is not int or rev_list["schema_version"] != 1:
        raise RevocationListError("Unsupported key revocation list schema_version.")

    list_version = rev_list["list_version"]
    if type(list_version) is not int or list_version < 1:
        raise RevocationListError("Key revocation list_version must be a positive integer.")
    if min_list_version is not None:
        if type(min_list_version) is not int or min_list_version < 0:
            raise RevocationListError("Invalid min_list_version constraint.")
        if list_version < min_list_version:
            raise RevocationListError(
                f"Key revocation list rollback rejected (received version {list_version} < {min_list_version})."
            )

    try:
        issued = _parse_utc_iso_strict(rev_list["issued_at"], "issued_at")
        expires = _parse_utc_iso_strict(rev_list["expires_at"], "expires_at")
        current = _ensure_aware_utc(now_utc, "now_utc")
    except VerificationError as exc:
        raise RevocationListError(str(exc)) from exc

    if issued >= expires:
        raise RevocationListError("Key revocation list validity interval is invalid.")
    if current < issued or current >= expires:
        raise RevocationListError("Key revocation list is not currently valid or is expired.")

    revoked_kids = rev_list["revoked_kids"]
    if (
        not isinstance(revoked_kids, list)
        or not all(isinstance(k, str) and k and k == k.strip() for k in revoked_kids)
        or revoked_kids != sorted(set(revoked_kids))
    ):
        raise RevocationListError("Key revocation list revoked_kids must be sorted unique trimmed strings.")

    _verify_ed25519_jcs(
        public_key=trust_anchor.public_key,
        domain_separator=KEY_REVOCATION_DOMAIN_SEPARATOR,
        payload=rev_list,
        signature_b64=root_signature,
        error_cls=RevocationListError,
    )
    return VerifiedKeyRevocationList(
        list_version=list_version,
        issued_at=issued,
        expires_at=expires,
        revoked_kids=frozenset(revoked_kids),
    )


def verify_signed_lease_contract(
    *,
    trust_anchor: PinnedTrustAnchor,
    contract: Mapping[str, Any],
    verified_krl: VerifiedKeyRevocationList,
    now_utc: datetime,
    require_currently_valid: bool = True,
    expected_device_id: str | None = None,
    expected_session_id: str | None = None,
    expected_lease_id: str | None = None,
    expected_sequence_number: int | None = None,
    expected_entitlement_type: str | None = None,
    expected_authorized_seconds: int | None = None,
    expected_target_snapshot_hash: str | None = None,
    expected_kid: str | None = None,
    expected_contract_version: int | None = None,
    expected_extension_authorization_id: str | None = None,
    check_extension_authorization_id: bool = False,
    expected_issued_at: datetime | None = None,
    expected_expires_at: datetime | None = None,
) -> VerifiedLeaseContract:
    """Verify an Ed25519/JCS signed lease contract against pinned root trust and verified KRL."""
    if not isinstance(trust_anchor, PinnedTrustAnchor):
        raise TrustAnchorError("trust_anchor must be a PinnedTrustAnchor instance.")
    if not isinstance(verified_krl, VerifiedKeyRevocationList):
        raise RevocationListError("A verified key revocation list is required before lease verification.")
    if not isinstance(contract, Mapping) or set(contract.keys()) != _LEASE_CONTRACT_KEYS:
        raise LeaseVerificationError(
            "Signed lease contract must contain exactly 'payload', 'signature', and 'signing_certificate'."
        )

    payload = contract["payload"]
    signature = contract["signature"]
    cert_envelope = contract["signing_certificate"]
    if not isinstance(payload, Mapping) or set(payload.keys()) != _LEASE_PAYLOAD_KEYS:
        raise LeaseVerificationError("Signed lease payload schema keys do not match contract.")

    try:
        contract_version = payload["contract_version"]
        if type(contract_version) is not int or contract_version != 1:
            raise LeaseVerificationError("Unsupported lease contract_version.")
        kid = _validate_trimmed_id(payload["kid"], "kid")
        device_id = _validate_uuidv4(payload["device_id"], "device_id")
        session_id = _validate_uuidv4(payload["entertainment_session_id"], "entertainment_session_id")
        lease_id = _validate_uuidv4(payload["lease_id"], "lease_id")
        entitlement_type = payload["entitlement_type"]
        if entitlement_type not in ("wallet", "extension"):
            raise LeaseVerificationError("Lease entitlement_type must be 'wallet' or 'extension'.")
        ext_auth_raw = payload["extension_authorization_id"]
        if entitlement_type == "wallet":
            if ext_auth_raw is not None:
                raise LeaseVerificationError(
                    "Wallet lease must have extension_authorization_id set to null."
                )
            ext_auth_id: str | None = None
        else:
            ext_auth_id = _validate_uuidv4(ext_auth_raw, "extension_authorization_id")

        seq = payload["sequence_number"]
        if type(seq) is not int or seq < 1:
            raise LeaseVerificationError("Lease sequence_number must be a positive integer.")
        auth_sec = payload["authorized_seconds"]
        if type(auth_sec) is not int or auth_sec < 1:
            raise LeaseVerificationError("Lease authorized_seconds must be a positive integer.")

        policy_hash = _validate_hex_sha256(payload["policy_snapshot_hash"], "policy_snapshot_hash")
        target_hash = _validate_hex_sha256(payload["target_snapshot_hash"], "target_snapshot_hash")
        issued_at = _parse_utc_iso_strict(payload["issued_at"], "issued_at")
        expires_at = _parse_utc_iso_strict(payload["expires_at"], "expires_at")
        current = _ensure_aware_utc(now_utc, "now_utc")
    except VerificationError as exc:
        if isinstance(exc, LeaseVerificationError):
            raise
        raise LeaseVerificationError(str(exc)) from exc

    if issued_at >= expires_at:
        raise LeaseVerificationError("Lease validity interval is invalid.")
    if require_currently_valid and (current < issued_at or current >= expires_at):
        raise LeaseVerificationError("Signed lease is not currently valid or is expired.")

    # Reject revoked signing key BEFORE trusting its certificate or signature.
    if kid in verified_krl.revoked_kids:
        raise KeyRevokedError(f"Lease signing key {kid!r} is revoked by KRL v{verified_krl.list_version}.")

    # Verify binding expectations.
    if expected_device_id is not None and device_id != expected_device_id:
        raise LeaseVerificationError("Lease device_id does not match expected device.")
    if expected_session_id is not None and session_id != expected_session_id:
        raise LeaseVerificationError("Lease entertainment_session_id does not match expected session.")
    if expected_lease_id is not None and lease_id != expected_lease_id:
        raise LeaseVerificationError("Lease lease_id does not match expected lease.")
    if expected_sequence_number is not None and seq != expected_sequence_number:
        raise LeaseVerificationError("Lease sequence_number does not match expected sequence.")
    if expected_entitlement_type is not None and entitlement_type != expected_entitlement_type:
        raise LeaseVerificationError("Lease entitlement_type does not match expected entitlement.")
    if expected_authorized_seconds is not None and auth_sec != expected_authorized_seconds:
        raise LeaseVerificationError("Lease authorized_seconds does not match expected value.")
    if expected_target_snapshot_hash is not None and target_hash != expected_target_snapshot_hash:
        raise LeaseVerificationError("Lease target_snapshot_hash does not match expected target snapshot.")
    if expected_kid is not None and kid != expected_kid:
        raise LeaseVerificationError("Lease kid does not match expected signing key ID.")
    if expected_contract_version is not None and contract_version != expected_contract_version:
        raise LeaseVerificationError("Lease contract_version does not match expected version.")
    if check_extension_authorization_id and ext_auth_id != expected_extension_authorization_id:
        raise LeaseVerificationError(
            "Lease extension_authorization_id does not match expected value."
        )
    if expected_issued_at is not None:
        exp_issued = _ensure_aware_utc(expected_issued_at, "expected_issued_at")
        if issued_at != exp_issued:
            raise LeaseVerificationError("Lease issued_at does not match expected timestamp.")
    if expected_expires_at is not None:
        exp_expires = _ensure_aware_utc(expected_expires_at, "expected_expires_at")
        if expires_at != exp_expires:
            raise LeaseVerificationError("Lease expires_at does not match expected timestamp.")

    # Verify root-signed certificate matches the payload's signing key ID and is valid now.
    cert = verify_signing_certificate_envelope(
        trust_anchor=trust_anchor,
        envelope=cert_envelope,
        now_utc=current,
        expected_kid=kid,
    )
    if cert.kid in verified_krl.revoked_kids:
        raise KeyRevokedError(
            f"Signing certificate key {cert.kid!r} is revoked by KRL v{verified_krl.list_version}."
        )

    # Verify exact Ed25519 signature over Tymora-Lease-v1\n + JCS(payload).
    _verify_ed25519_jcs(
        public_key=cert.public_key,
        domain_separator=LEASE_DOMAIN_SEPARATOR,
        payload=payload,
        signature_b64=signature,
        error_cls=LeaseVerificationError,
    )
    return VerifiedLeaseContract(
        lease_id=lease_id,
        entertainment_session_id=session_id,
        device_id=device_id,
        sequence_number=seq,
        entitlement_type=entitlement_type,
        authorized_seconds=auth_sec,
        issued_at=issued_at,
        expires_at=expires_at,
        target_snapshot_hash=target_hash,
        policy_snapshot_hash=policy_hash,
        signing_key_id=kid,
        contract_version=contract_version,
        extension_authorization_id=ext_auth_id,
    )
