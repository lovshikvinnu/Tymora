"""Stage 3.3 T2/T3 device enrollment, revocation, read-only listing, and HMAC auth service.

Security invariants:
- Enrollment tokens store only lowercase 64-char hex SHA-256 verifiers.
- Initial enrollment requires NO Idempotency-Key and NO device HMAC auth (D7),
  NEVER caches responses in idempotency_records, and commits token consumption,
  device creation, and credential audit atomically inside BEGIN IMMEDIATE.
- Plaintext device HMAC secrets are generated with 256-bit CSPRNG entropy,
  encrypted with AES-256-GCM bound to (credential_key_id, device_id), returned
  ONLY in the initial HTTP 201 enrollment response, and never logged.
- Re-enrollment NEVER reactivates revoked rows; every re-enrollment creates a
  new device_id preserving replaces_device_id / replaced_device_id provenance (D4).
- Agent HMAC authentication verifies timestamp skew (±60s), decrypts the secret
  in memory only, verifies HMAC in constant time BEFORE inserting the nonce,
  and commits nonce consumption in BEGIN IMMEDIATE BEFORE domain dispatch.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from app.core.config import DEFAULT_MAX_ACTIVE_ENFORCEMENT_DEVICES
from app.core.crypto import (
    CryptoOperationError,
    CryptoVerificationError,
    HMAC_MAX_CLOCK_SKEW_SECONDS,
    HMAC_NONCE_RETENTION_MINUTES,
    build_canonical_hmac_message,
    decrypt_device_secret,
    encode_device_secret,
    encrypt_device_secret,
    generate_device_secret,
    generate_enrollment_token,
    hash_enrollment_token,
    verify_hmac_signature,
)
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    TymoraError,
    ValidationError,
)
from app.core.ids import new_uuid, parse_uuidv4
from app.core.key_custody import CryptoRuntimeContext
from app.core.time import coerce_utc, ensure_utc, to_utc_iso, utc_now
from app.database.session import create_session_factory, immediate_transaction
from app.models.enforcement import (
    DeviceCredentialAudit,
    DeviceManagementAudit,
    DeviceRequestNonce,
    EnforcementDevice,
    EnforcementEnrollmentToken,
)
from app.repositories import enforcement_repository
from app.services import idempotency_service

logger = logging.getLogger(__name__)

DEFAULT_ENROLLMENT_TOKEN_TTL_SECONDS = 600
MAX_ENROLLMENT_TOKEN_TTL_SECONDS = 86400
EMPTY_TARGETS_SHA256 = hashlib.sha256(b"[]").hexdigest()
HEARTBEAT_OFFLINE_THRESHOLD_SECONDS = 120
HEARTBEAT_MAX_PENDING_REPORTS = 100_000
HEARTBEAT_MAX_ACTIVE_TARGETS = 256
_VALID_HEARTBEAT_STATES = frozenset({"healthy", "recovering", "needs_attention"})

HEADER_DEVICE_ID = "x-tymora-device-id"
HEADER_TIMESTAMP = "x-tymora-timestamp"
HEADER_NONCE = "x-tymora-nonce"
HEADER_SIGNATURE = "x-tymora-signature"


class UnauthorizedError(TymoraError):
    """HTTP 401 error with standard Tymora error envelope."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, status_code=401)


class ServiceUnavailableError(TymoraError):
    """HTTP 503 error raised when required crypto key context is unavailable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, status_code=503)


@dataclass(frozen=True, slots=True)
class CreatedEnrollmentToken:
    token_id: UUID
    enrollment_token: str = field(repr=False)
    created_by: str
    replaces_device_id: UUID | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class EnrollmentTokenStatus:
    """Read-only non-secret metadata exposed by trusted local owner CLI inspection (D7)."""

    token_id: UUID
    status: Literal["pending", "redeemed", "expired"]
    created_by: str
    replaces_device_id: UUID | None
    created_at: datetime
    expires_at: datetime
    redeemed_at: datetime | None
    redeemed_device_id: UUID | None


@dataclass(frozen=True, slots=True)
class RedeemedEnrollmentResult:
    device_id: UUID
    display_name: str
    status: Literal["active"]
    replaced_device_id: UUID | None
    hmac_secret: str = field(repr=False)
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DeviceSummary:
    """Non-secret owner-facing device representation for GET /api/v1/devices."""

    device_id: UUID
    display_name: str
    status: Literal["active", "revoked"]
    created_at: datetime
    replaced_device_id: UUID | None
    last_seen_at: datetime | None
    revoked_at: datetime | None
    revoke_reason: Literal["decommission", "compromise"] | None
    target_version: int
    target_hash: str
    last_heartbeat_at: datetime | None
    is_online: bool
    is_stale: bool
    health_status: Literal["healthy", "recovering", "needs_attention", "offline"]
    pending_report_count: int | None
    active_target_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class HeartbeatResult:
    device_id: UUID
    last_heartbeat_at: datetime
    health_state: Literal["healthy", "recovering", "needs_attention"]
    pending_report_count: int
    active_target_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class RevokeDeviceResult:
    device_id: UUID
    display_name: str
    status: Literal["revoked"]
    revoked_at: datetime
    revoke_reason: Literal["decommission", "compromise"]
    replaced_device_id: UUID | None
    replayed: bool


@dataclass(frozen=True, slots=True)
class RenameDeviceResult:
    device_id: UUID
    display_name: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class AuthenticatedDevice:
    """Authenticated agent device identity after HMAC verification and nonce commit."""

    device_id: UUID
    status: Literal["active", "revoked"]
    revoke_reason: Literal["decommission", "compromise"] | None
    request_timestamp: int
    nonce: str


def _parse_strict_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _device_to_summary(device: EnforcementDevice, *, now_utc: datetime) -> DeviceSummary:
    last_hb = coerce_utc(device.last_heartbeat_at) if device.last_heartbeat_at is not None else None
    reported_state = device.reported_health_state
    if (
        device.status == "active"
        and last_hb is not None
        and reported_state in _VALID_HEARTBEAT_STATES
        and timedelta(0) <= (now_utc - last_hb) <= timedelta(seconds=HEARTBEAT_OFFLINE_THRESHOLD_SECONDS)
    ):
        is_online = True
        is_stale = False
        health_status: Literal["healthy", "recovering", "needs_attention", "offline"] = reported_state  # type: ignore[assignment]
    else:
        is_online = False
        is_stale = True
        health_status = "offline"

    raw_active_ids = device.active_target_ids if isinstance(device.active_target_ids, list) else []
    parsed_active_ids: list[UUID] = []
    for raw_id in raw_active_ids:
        try:
            parsed_active_ids.append(parse_uuidv4(raw_id, field_name="active_target_ids"))
        except ValueError:
            continue

    return DeviceSummary(
        device_id=device.id,
        display_name=device.display_name,
        status=device.status,  # type: ignore[arg-type]
        created_at=coerce_utc(device.created_at),
        replaced_device_id=device.replaced_device_id,
        last_seen_at=coerce_utc(device.last_seen_at) if device.last_seen_at is not None else None,
        revoked_at=coerce_utc(device.revoked_at) if device.revoked_at is not None else None,
        revoke_reason=device.revoke_reason,  # type: ignore[arg-type]
        target_version=device.target_version,
        target_hash=device.target_hash,
        last_heartbeat_at=last_hb,
        is_online=is_online,
        is_stale=is_stale,
        health_status=health_status,
        pending_report_count=device.pending_report_count,
        active_target_ids=parsed_active_ids,
    )


# ---------------------------------------------------------------------------
# T2: Enrollment token provisioning & read-only CLI inspection
# ---------------------------------------------------------------------------

def create_enrollment_token(
    engine: Engine,
    *,
    created_by: str,
    ttl_seconds: int = DEFAULT_ENROLLMENT_TOKEN_TTL_SECONDS,
    replaces_device_id: UUID | str | None = None,
    now_utc: datetime | None = None,
) -> CreatedEnrollmentToken:
    """Create a single-use enrollment token storing only its SHA-256 verifier."""
    if not isinstance(created_by, str) or not created_by.strip():
        raise ValidationError("created_by must be a non-empty string.")
    actor = created_by.strip()
    if len(actor) > 120:
        raise ValidationError("created_by must not exceed 120 characters.")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not (1 <= ttl_seconds <= MAX_ENROLLMENT_TOKEN_TTL_SECONDS):
        raise ValidationError(
            f"ttl_seconds must be an integer between 1 and {MAX_ENROLLMENT_TOKEN_TTL_SECONDS}."
        )
    parsed_replaces = (
        _parse_strict_uuid(replaces_device_id, field_name="replaces_device_id")
        if replaces_device_id is not None
        else None
    )
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    expires_at = resolved_now + timedelta(seconds=ttl_seconds)

    plaintext_token, token_verifier = generate_enrollment_token()
    token_id = new_uuid()

    with immediate_transaction(engine) as session:
        if parsed_replaces is not None:
            old_device = enforcement_repository.get_device_by_id(session, parsed_replaces)
            if old_device is None:
                raise NotFoundError(
                    code="DEVICE_NOT_FOUND",
                    message="Referenced replaces_device_id does not exist.",
                )
        token_row = EnforcementEnrollmentToken(
            id=token_id,
            token_verifier=token_verifier,
            replaces_device_id=parsed_replaces,
            created_at=resolved_now,
            expires_at=expires_at,
            redeemed_at=None,
            redeemed_device_id=None,
            created_by=actor,
        )
        enforcement_repository.create_enrollment_token(session, token_row)

    logger.info(
        "Created enrollment token token_id=%s replaces_device_id=%s expires_at=%s",
        token_id,
        parsed_replaces,
        to_utc_iso(expires_at),
    )
    return CreatedEnrollmentToken(
        token_id=token_id,
        enrollment_token=plaintext_token,
        created_by=actor,
        replaces_device_id=parsed_replaces,
        created_at=resolved_now,
        expires_at=expires_at,
    )


def inspect_enrollment_token_status(
    engine: Engine,
    *,
    token_id: UUID | str,
    now_utc: datetime | None = None,
) -> EnrollmentTokenStatus:
    """Strictly read-only local owner CLI lookup returning non-secret token metadata (D7)."""
    parsed_token_id = _parse_strict_uuid(token_id, field_name="token_id")
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        token_row = enforcement_repository.get_enrollment_token_by_id(session, parsed_token_id)
        if token_row is None:
            raise NotFoundError(
                code="ENROLLMENT_TOKEN_NOT_FOUND",
                message="Enrollment token was not found.",
            )
        created_at = coerce_utc(token_row.created_at)
        expires_at = coerce_utc(token_row.expires_at)
        redeemed_at = coerce_utc(token_row.redeemed_at) if token_row.redeemed_at is not None else None
        if redeemed_at is not None:
            status: Literal["pending", "redeemed", "expired"] = "redeemed"
        elif expires_at <= resolved_now:
            status = "expired"
        else:
            status = "pending"
        return EnrollmentTokenStatus(
            token_id=token_row.id,
            status=status,
            created_by=token_row.created_by,
            replaces_device_id=token_row.replaces_device_id,
            created_at=created_at,
            expires_at=expires_at,
            redeemed_at=redeemed_at,
            redeemed_device_id=token_row.redeemed_device_id,
        )


# ---------------------------------------------------------------------------
# T2: Atomic one-time enrollment redemption (D4, D7)
# ---------------------------------------------------------------------------

def redeem_enrollment_token(
    engine: Engine,
    *,
    crypto_context: CryptoRuntimeContext | None,
    enrollment_token: str,
    display_name: str,
    max_active_devices: int = DEFAULT_MAX_ACTIVE_ENFORCEMENT_DEVICES,
    now_utc: datetime | None = None,
) -> RedeemedEnrollmentResult:
    """Atomically redeem a one-time enrollment token under BEGIN IMMEDIATE (D4, D7).

    No Idempotency-Key is required, no idempotency_records row is created, and the
    plaintext device HMAC secret is returned exclusively in this initial result.
    """
    if crypto_context is None:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Cryptographic key context is not configured.",
        )
    if (
        isinstance(max_active_devices, bool)
        or not isinstance(max_active_devices, int)
        or max_active_devices < 1
    ):
        raise ValidationError("max_active_devices must be a positive integer.")
    if not isinstance(display_name, str):
        raise ValidationError("display_name must be a string.")
    trimmed_name = display_name.strip()
    if not (1 <= len(trimmed_name) <= 120):
        raise ValidationError("display_name must be 1 to 120 characters after trimming.")
    try:
        token_verifier = hash_enrollment_token(enrollment_token)
    except CryptoOperationError as exc:
        raise UnauthorizedError(
            code="ENROLLMENT_TOKEN_INVALID",
            message="Enrollment token is invalid.",
        ) from exc

    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    with immediate_transaction(engine) as session:
        token_row = enforcement_repository.get_enrollment_token_by_verifier(session, token_verifier)
        if token_row is None:
            raise UnauthorizedError(
                code="ENROLLMENT_TOKEN_INVALID",
                message="Enrollment token is invalid.",
            )
        if token_row.redeemed_at is not None or token_row.redeemed_device_id is not None:
            raise ConflictError(
                code="ENROLLMENT_TOKEN_USED",
                message="Enrollment token has already been consumed.",
            )
        expires_at = coerce_utc(token_row.expires_at)
        if expires_at <= resolved_now:
            raise UnauthorizedError(
                code="ENROLLMENT_TOKEN_EXPIRED",
                message="Enrollment token has expired.",
            )

        active_device_count = enforcement_repository.count_active_devices(session)
        if active_device_count >= max_active_devices:
            raise ConflictError(
                code="DEVICE_LIMIT_REACHED",
                message=(
                    f"Account has reached its active-device limit ({max_active_devices}). "
                    "Revoke an existing active device before enrolling another."
                ),
                details={
                    "active_device_count": active_device_count,
                    "max_active_devices": max_active_devices,
                },
            )

        replaces_id = token_row.replaces_device_id
        if replaces_id is not None:
            replaced_row = enforcement_repository.get_device_by_id(session, replaces_id)
            if replaced_row is None:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Referenced replacement device does not exist.",
                )

        # Always create a brand new device_id; never reactivate revoked rows (D4).
        new_device_id = new_uuid()
        raw_secret = generate_device_secret()
        encrypted_secret = encrypt_device_secret(
            plaintext=raw_secret,
            master_key=crypto_context.hmac_master_key,
            key_id=crypto_context.hmac_master_key_id,
            device_id=new_device_id,
        )

        device_row = EnforcementDevice(
            id=new_device_id,
            display_name=trimmed_name,
            status="active",
            credential_ciphertext=encrypted_secret,
            credential_key_id=crypto_context.hmac_master_key_id,
            credential_version=1,
            replaced_device_id=replaces_id,
            created_at=resolved_now,
            revoked_at=None,
            last_seen_at=None,
            revoke_reason=None,
            target_version=0,
            target_hash=EMPTY_TARGETS_SHA256,
        )
        enforcement_repository.create_device(session, device_row)

        token_row.redeemed_at = resolved_now
        token_row.redeemed_device_id = new_device_id
        session.flush()

        audit_action = "re-enrollment" if replaces_id is not None else "enrollment"
        audit_row = DeviceCredentialAudit(
            id=new_uuid(),
            device_id=new_device_id,
            replaced_device_id=replaces_id,
            action=audit_action,
            credential_version=1,
            actor_reference=token_row.created_by,
            review_note=None,
            idempotency_key=None,  # D7: initial enrollment uses single-use token uniqueness
            created_at=resolved_now,
        )
        enforcement_repository.create_credential_audit(session, audit_row)

    logger.info(
        "Enrolled device_id=%s action=%s replaced_device_id=%s",
        new_device_id,
        audit_action,
        replaces_id,
    )
    return RedeemedEnrollmentResult(
        device_id=new_device_id,
        display_name=trimmed_name,
        status="active",
        replaced_device_id=replaces_id,
        hmac_secret=encode_device_secret(raw_secret),
        created_at=resolved_now,
    )


# ---------------------------------------------------------------------------
# T2: Owner-facing device listing & revocation
# ---------------------------------------------------------------------------

def list_devices(session_factory, *, now_utc: datetime | None = None) -> list[DeviceSummary]:
    """Strictly read-only owner listing ordered created_at DESC, id DESC."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    with session_factory() as session:
        return [
            _device_to_summary(d, now_utc=resolved_now)
            for d in enforcement_repository.list_devices(session)
        ]


def record_device_heartbeat(
    engine: Engine,
    *,
    device_id: UUID | str,
    health_state: str,
    pending_report_count: int,
    active_target_ids: list[UUID] | list[str],
    now_utc: datetime | None = None,
) -> HeartbeatResult:
    """Persist an authenticated device's latest health snapshot atomically under BEGIN IMMEDIATE.

    Preserves last_seen_at, device identity, friendly name, status, credentials,
    enrollment/replacement provenance, target config/snapshots, sessions, leases,
    wallet, debt, commands, and recovery records.
    """
    parsed_device_id = _parse_strict_uuid(device_id, field_name="device_id")
    if health_state not in _VALID_HEARTBEAT_STATES:
        raise ValidationError(
            "health_state must be 'healthy', 'recovering', or 'needs_attention'."
        )
    if (
        isinstance(pending_report_count, bool)
        or not isinstance(pending_report_count, int)
        or not (0 <= pending_report_count <= HEARTBEAT_MAX_PENDING_REPORTS)
    ):
        raise ValidationError(
            f"pending_report_count must be an integer between 0 and {HEARTBEAT_MAX_PENDING_REPORTS}."
        )
    if not isinstance(active_target_ids, list) or len(active_target_ids) > HEARTBEAT_MAX_ACTIVE_TARGETS:
        raise ValidationError(
            f"active_target_ids must be a list of at most {HEARTBEAT_MAX_ACTIVE_TARGETS} UUIDv4 values."
        )
    unique_target_ids: list[UUID] = []
    seen_targets: set[UUID] = set()
    for raw_target in active_target_ids:
        parsed_target = _parse_strict_uuid(raw_target, field_name="active_target_ids")
        if parsed_target in seen_targets:
            raise ValidationError(
                f"Duplicate target ID in active_target_ids: {parsed_target}."
            )
        seen_targets.add(parsed_target)
        unique_target_ids.append(parsed_target)

    sorted_target_ids = sorted(unique_target_ids, key=str)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    with immediate_transaction(engine) as session:
        device = enforcement_repository.get_device_by_id(session, parsed_device_id)
        if device is None:
            raise NotFoundError(
                code="DEVICE_NOT_FOUND",
                message="Device was not found.",
            )
        if device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Device credential has been revoked.",
            )

        if sorted_target_ids:
            target_rows = enforcement_repository.get_targets_by_ids(session, sorted_target_ids)
            targets_by_id = {row.id: row for row in target_rows}
            for target_id in sorted_target_ids:
                row = targets_by_id.get(target_id)
                if row is None or row.device_id != parsed_device_id or not bool(row.enabled):
                    raise ValidationError(
                        "All active_target_ids must refer to enabled targets configured for this device.",
                        code="INVALID_ACTIVE_TARGET",
                    )

        device.last_heartbeat_at = resolved_now
        device.reported_health_state = health_state
        device.pending_report_count = pending_report_count
        device.active_target_ids = [str(tid) for tid in sorted_target_ids]
        session.flush()

    logger.info(
        "Recorded heartbeat device_id=%s health_state=%s pending_report_count=%d active_targets=%d",
        parsed_device_id,
        health_state,
        pending_report_count,
        len(sorted_target_ids),
    )
    return HeartbeatResult(
        device_id=parsed_device_id,
        last_heartbeat_at=resolved_now,
        health_state=health_state,  # type: ignore[arg-type]
        pending_report_count=pending_report_count,
        active_target_ids=sorted_target_ids,
    )


def revoke_device(
    engine: Engine,
    *,
    device_id: UUID | str,
    reason: str,
    review_note: str | None = None,
    actor_reference: str = "owner",
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> RevokeDeviceResult:
    """Revoke an active device with explicit reason ('decommission' | 'compromise')."""
    parsed_device_id = _parse_strict_uuid(device_id, field_name="device_id")
    if reason not in ("decommission", "compromise"):
        raise ValidationError("reason must be 'decommission' or 'compromise'.")
    normalized_note: str | None = None
    if review_note is not None:
        trimmed_note = review_note.strip()
        if len(trimmed_note) > 1000:
            raise ValidationError("review_note must not exceed 1000 characters.")
        normalized_note = trimmed_note or None
    actor = actor_reference.strip() if isinstance(actor_reference, str) and actor_reference.strip() else "owner"
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    request_hash = idempotency_service.compute_request_hash(
        operation="device_revoke",
        target_resource_id=parsed_device_id,
        payload={"reason": reason, "review_note": normalized_note},
    )

    with immediate_transaction(engine) as session:
        cached = idempotency_service.lookup_cached_response(
            session,
            operation="device_revoke",
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            data = json.loads(cached.body)
            return RevokeDeviceResult(
                device_id=UUID(data["device_id"]),
                display_name=data["display_name"],
                status="revoked",
                revoked_at=datetime.fromisoformat(data["revoked_at"].replace("Z", "+00:00")),
                revoke_reason=data["revoke_reason"],
                replaced_device_id=(
                    UUID(data["replaced_device_id"]) if data["replaced_device_id"] else None
                ),
                replayed=True,
            )

        device = enforcement_repository.get_device_by_id(session, parsed_device_id)
        if device is None:
            raise NotFoundError(
                code="DEVICE_NOT_FOUND",
                message="Device was not found.",
            )
        if device.status == "revoked":
            raise ConflictError(
                code="DEVICE_ALREADY_REVOKED",
                message="Device is already revoked.",
            )

        device.status = "revoked"
        device.revoked_at = resolved_now
        device.revoke_reason = reason
        session.flush()

        audit = DeviceCredentialAudit(
            id=new_uuid(),
            device_id=device.id,
            replaced_device_id=device.replaced_device_id,
            action="revocation",
            credential_version=device.credential_version,
            actor_reference=actor,
            review_note=normalized_note,
            idempotency_key=normalized_key,
            created_at=resolved_now,
        )
        enforcement_repository.create_credential_audit(session, audit)

        response_payload: dict[str, Any] = {
            "device_id": str(device.id),
            "display_name": device.display_name,
            "status": "revoked",
            "revoked_at": to_utc_iso(resolved_now),
            "revoke_reason": reason,
            "replaced_device_id": (
                str(device.replaced_device_id) if device.replaced_device_id else None
            ),
        }
        idempotency_service.store_cached_response(
            session,
            operation="device_revoke",
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=json.dumps(response_payload),
            now_utc=resolved_now,
        )

    logger.info("Revoked device_id=%s reason=%s", parsed_device_id, reason)
    return RevokeDeviceResult(
        device_id=parsed_device_id,
        display_name=response_payload["display_name"],
        status="revoked",
        revoked_at=resolved_now,
        revoke_reason=reason,  # type: ignore[arg-type]
        replaced_device_id=device.replaced_device_id,
        replayed=False,
    )


def update_device_display_name(
    engine: Engine,
    *,
    device_id: UUID | str,
    display_name: str,
    actor_reference: str = "owner",
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> RenameDeviceResult:
    """Update only a device's cosmetic display_name with an append-only management audit.

    Preserves immutable device_id, status, credential ciphertext/key/version,
    enrollment history, replacement provenance, target state, and session/lease bindings.
    """
    parsed_device_id = _parse_strict_uuid(device_id, field_name="device_id")
    if not isinstance(display_name, str):
        raise ValidationError("display_name must be a string.")
    trimmed_name = display_name.strip()
    if not (1 <= len(trimmed_name) <= 120):
        raise ValidationError("display_name must be 1 to 120 characters after trimming.")
    actor = (
        actor_reference.strip()
        if isinstance(actor_reference, str) and actor_reference.strip()
        else "owner"
    )
    if len(actor) > 120:
        raise ValidationError("actor_reference must not exceed 120 characters.")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    request_hash = idempotency_service.compute_request_hash(
        operation="device_display_name_update",
        target_resource_id=parsed_device_id,
        payload={"display_name": trimmed_name},
    )

    with immediate_transaction(engine) as session:
        cached = idempotency_service.lookup_cached_response(
            session,
            operation="device_display_name_update",
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            data = json.loads(cached.body)
            return RenameDeviceResult(
                device_id=UUID(data["device_id"]),
                display_name=data["display_name"],
                replayed=True,
            )

        device = enforcement_repository.get_device_by_id(session, parsed_device_id)
        if device is None:
            raise NotFoundError(
                code="DEVICE_NOT_FOUND",
                message="Device was not found.",
            )

        previous_display_name = device.display_name
        device.display_name = trimmed_name
        session.flush()

        audit = DeviceManagementAudit(
            id=new_uuid(),
            device_id=device.id,
            action="display_name_changed",
            previous_display_name=previous_display_name,
            new_display_name=trimmed_name,
            actor_reference=actor,
            idempotency_key=normalized_key,
            created_at=resolved_now,
        )
        enforcement_repository.create_management_audit(session, audit)

        response_payload: dict[str, str] = {
            "device_id": str(device.id),
            "display_name": trimmed_name,
        }
        idempotency_service.store_cached_response(
            session,
            operation="device_display_name_update",
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=json.dumps(response_payload),
            now_utc=resolved_now,
        )

    logger.info("Updated display_name for device_id=%s", parsed_device_id)
    return RenameDeviceResult(
        device_id=parsed_device_id,
        display_name=trimmed_name,
        replayed=False,
    )


# ---------------------------------------------------------------------------
# T3: HMAC-SHA256 agent request authentication & nonce consumption
# ---------------------------------------------------------------------------

def _auth_failed() -> UnauthorizedError:
    """Uniform auth error preventing oracle leaks across verification checks."""
    return UnauthorizedError(
        code="AGENT_AUTH_FAILED",
        message="Agent request authentication failed.",
    )


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def authenticate_agent_request(
    engine: Engine,
    *,
    crypto_context: CryptoRuntimeContext | None,
    method: str,
    raw_path: bytes,
    query_string: bytes,
    headers: Mapping[str, str],
    body: bytes,
    now_utc: datetime | None = None,
    allow_decommissioned_final_report: bool = False,
) -> AuthenticatedDevice:
    """Authenticate an agent request using HMAC-SHA256 and commit nonce before dispatch.

    Mandatory order per Stage 3.3 Security Addendum:
    1. Parse headers and enforce timestamp skew (±60s).
    2. Load device record (read-only) and enforce revocation status policy.
    3. Decrypt HMAC secret in memory and verify signature in constant time.
    4. ONLY after successful HMAC verification: open BEGIN IMMEDIATE, re-check
       device revocation status, prune expired nonces, insert (device_id, nonce),
       and commit BEFORE returning to the domain handler.
    """
    if crypto_context is None:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Cryptographic key context is not configured.",
        )

    raw_device_id = _get_header_ci(headers, HEADER_DEVICE_ID)
    raw_timestamp = _get_header_ci(headers, HEADER_TIMESTAMP)
    raw_nonce = _get_header_ci(headers, HEADER_NONCE)
    raw_signature = _get_header_ci(headers, HEADER_SIGNATURE)
    if not raw_device_id or not raw_timestamp or not raw_nonce or not raw_signature:
        raise _auth_failed()

    try:
        device_id = parse_uuidv4(raw_device_id, field_name="X-Tymora-Device-Id")
    except ValueError as exc:
        raise _auth_failed() from exc

    if raw_timestamp != raw_timestamp.strip() or not raw_timestamp.isdigit():
        raise _auth_failed()
    req_ts = int(raw_timestamp)

    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    now_epoch = int(resolved_now.timestamp())
    if abs(now_epoch - req_ts) > HMAC_MAX_CLOCK_SKEW_SECONDS:
        raise _auth_failed()

    try:
        canonical_message = build_canonical_hmac_message(
            method=method,
            raw_path=raw_path,
            query_string=query_string,
            timestamp=req_ts,
            nonce_b64=raw_nonce,
            body=body,
        )
    except CryptoVerificationError as exc:
        raise _auth_failed() from exc

    # Read-only lookup first so invalid signatures never open a write tx or consume nonces.
    session_factory = create_session_factory(engine)
    with session_factory() as read_sess:
        device = enforcement_repository.get_device_by_id(read_sess, device_id)
        if device is None:
            raise _auth_failed()
        status_snapshot = device.status
        revoke_reason_snapshot = device.revoke_reason
        key_id_snapshot = device.credential_key_id
        ciphertext_snapshot = bytes(device.credential_ciphertext)

    if status_snapshot == "revoked":
        if revoke_reason_snapshot == "compromise" or not allow_decommissioned_final_report:
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Device credential has been revoked.",
            )

    if key_id_snapshot != crypto_context.hmac_master_key_id:
        raise _auth_failed()

    try:
        plaintext_secret = decrypt_device_secret(
            blob=ciphertext_snapshot,
            master_key=crypto_context.hmac_master_key,
            key_id=key_id_snapshot,
            device_id=device_id,
        )
    except CryptoOperationError as exc:
        raise _auth_failed() from exc

    # Constant-time HMAC comparison MUST succeed before any nonce insert!
    if not verify_hmac_signature(
        secret=plaintext_secret,
        message=canonical_message,
        signature_hex=raw_signature,
    ):
        raise _auth_failed()

    req_dt = datetime.fromtimestamp(req_ts, tz=resolved_now.tzinfo)
    expires_at = resolved_now + timedelta(minutes=HMAC_NONCE_RETENTION_MINUTES)

    # Commit nonce consumption inside its own BEGIN IMMEDIATE before domain dispatch.
    try:
        with immediate_transaction(engine) as tx:
            current_device = enforcement_repository.get_device_by_id(tx, device_id)
            if current_device is None:
                raise _auth_failed()
            if current_device.status == "revoked":
                if (
                    current_device.revoke_reason == "compromise"
                    or not allow_decommissioned_final_report
                ):
                    raise ForbiddenError(
                        code="DEVICE_REVOKED",
                        message="Device credential has been revoked.",
                    )

            enforcement_repository.prune_expired_nonces(tx, now_utc=resolved_now)
            enforcement_repository.insert_request_nonce(
                tx,
                DeviceRequestNonce(
                    id=new_uuid(),
                    device_id=device_id,
                    nonce=raw_nonce,
                    request_timestamp=req_dt,
                    expires_at=expires_at,
                    created_at=resolved_now,
                ),
            )
            if current_device.status == "active":
                current_device.last_seen_at = resolved_now
                tx.flush()
            final_status: Literal["active", "revoked"] = current_device.status  # type: ignore[assignment]
            final_reason: Literal["decommission", "compromise"] | None = current_device.revoke_reason  # type: ignore[assignment]
    except IntegrityError as exc:
        raise UnauthorizedError(
            code="REPLAY_DETECTED",
            message="Request nonce has already been used.",
        ) from exc

    return AuthenticatedDevice(
        device_id=device_id,
        status=final_status,
        revoke_reason=final_reason,
        request_timestamp=req_ts,
        nonce=raw_nonce,
    )
