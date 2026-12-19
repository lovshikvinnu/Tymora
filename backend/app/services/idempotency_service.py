"""Reusable request-fingerprinting and cached-response idempotency service."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, TymoraError
from app.core.time import ensure_utc, to_utc_iso, utc_now
from app.models.wallet import IdempotencyRecord
from app.repositories import idempotency_repository

IDEMPOTENCY_KEY_MAX_LENGTH = 64
IDEMPOTENCY_RETENTION_DAYS = 7


class InvalidIdempotencyKeyError(TymoraError):
    """Raised when an Idempotency-Key fails UUIDv4 or length validation."""

    def __init__(self, message: str) -> None:
        super().__init__(
            code="VALIDATION_ERROR",
            message=message,
            status_code=422,
        )


@dataclass(frozen=True, slots=True)
class CachedIdempotencyResponse:
    """Cached HTTP response metadata replayed on an identical idempotent retry."""

    record_id: UUID
    status_code: int
    body: str
    expires_at: datetime


def _coerce_utc(dt: datetime) -> datetime:
    """Interpret SQLite-returned naive datetimes as UTC or convert aware datetimes to UTC."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return ensure_utc(dt)


def validate_idempotency_key(raw_key: str) -> str:
    """Validate and normalize a UUIDv4 Idempotency-Key string (max length 64)."""
    if not isinstance(raw_key, str):
        raise InvalidIdempotencyKeyError("Idempotency-Key must be a UUIDv4 string.")
    if not raw_key or raw_key != raw_key.strip():
        raise InvalidIdempotencyKeyError(
            "Idempotency-Key must not be empty or contain leading/trailing whitespace."
        )
    if len(raw_key) > IDEMPOTENCY_KEY_MAX_LENGTH:
        raise InvalidIdempotencyKeyError(
            f"Idempotency-Key exceeds maximum length of {IDEMPOTENCY_KEY_MAX_LENGTH} characters."
        )
    if raw_key.startswith("{") or raw_key.lower().startswith("urn:"):
        raise InvalidIdempotencyKeyError(
            "Idempotency-Key must be a standard UUIDv4 string without braces or URN prefix."
        )

    try:
        parsed = UUID(raw_key)
    except ValueError as exc:
        raise InvalidIdempotencyKeyError("Idempotency-Key must be a valid UUIDv4.") from exc

    if parsed.version != 4:
        raise InvalidIdempotencyKeyError(
            f"Idempotency-Key must be UUID version 4, got version {parsed.version}."
        )
    return str(parsed)


def _normalize_json_value(value: Any) -> Any:
    """Recursively normalize payload values into deterministic JSON-compatible primitives."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite float values are not permitted in idempotent payloads.")
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return to_utc_iso(value)
    if isinstance(value, Mapping):
        normalized_map: dict[str, Any] = {}
        for k, v in sorted(value.items(), key=lambda item: str(item[0])):
            if not isinstance(k, str):
                raise TypeError(f"Payload mapping keys must be strings, got {type(k).__name__}.")
            normalized_map[k] = _normalize_json_value(v)
        return normalized_map
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, memoryview)):
        return [_normalize_json_value(item) for item in value]
    raise TypeError(
        f"Unsupported value type {type(value).__name__} in idempotent request payload."
    )


def compute_request_hash(
    *,
    operation: str,
    payload: Mapping[str, Any] | None = None,
    target_resource_id: UUID | str | None = None,
) -> str:
    """Compute a deterministic SHA-256 hex digest over operation, target ID, and payload."""
    if not isinstance(operation, str) or not operation.strip():
        raise ValueError("Operation identifier must be a non-empty string.")
    normalized_op = operation.strip()

    if isinstance(target_resource_id, UUID):
        normalized_target: str | None = str(target_resource_id)
    elif isinstance(target_resource_id, str):
        stripped_target = target_resource_id.strip()
        if not stripped_target:
            normalized_target = None
        else:
            try:
                normalized_target = str(UUID(stripped_target))
            except ValueError:
                normalized_target = stripped_target
    elif target_resource_id is None:
        normalized_target = None
    else:
        raise TypeError(
            f"Unsupported target_resource_id type {type(target_resource_id).__name__}."
        )

    normalized_payload = _normalize_json_value(dict(payload) if payload is not None else {})
    canonical = json.dumps(
        {
            "operation": normalized_op,
            "target_resource_id": normalized_target,
            "payload": normalized_payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def prune_expired_records(session: Session, *, now_utc: datetime | None = None) -> int:
    """Remove expired idempotency cache records inside the caller's write transaction."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    return idempotency_repository.delete_expired_records(session, now_utc=resolved_now)


def lookup_cached_response(
    session: Session,
    *,
    operation: str,
    idempotency_key: str,
    request_hash: str,
    now_utc: datetime | None = None,
    prune_expired: bool = True,
) -> CachedIdempotencyResponse | None:
    """Check cached response for (operation, idempotency_key) inside caller's transaction.

    Prunes expired cache rows first by default (disable only when caller already pruned).
    Raises ConflictError(409 IDEMPOTENCY_KEY_CONFLICT) on fingerprint mismatch.
    """
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    if prune_expired:
        prune_expired_records(session, now_utc=resolved_now)

    existing = idempotency_repository.get_by_operation_and_key(
        session,
        operation=operation,
        idempotency_key=normalized_key,
    )
    if existing is None:
        return None

    existing_expires = _coerce_utc(existing.expires_at)
    if existing_expires <= resolved_now:
        return None

    if existing.request_hash != request_hash:
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used with a different request payload or target resource.",
            details={"operation": operation, "idempotency_key": normalized_key},
        )

    return CachedIdempotencyResponse(
        record_id=existing.id,
        status_code=existing.response_status,
        body=existing.response_body,
        expires_at=existing_expires,
    )


def store_cached_response(
    session: Session,
    *,
    operation: str,
    idempotency_key: str,
    request_hash: str,
    response_status: int,
    response_body: str,
    now_utc: datetime | None = None,
) -> IdempotencyRecord:
    """Persist a cached idempotent response inside the caller's write transaction."""
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    expires_at = resolved_now + timedelta(days=IDEMPOTENCY_RETENTION_DAYS)

    record = IdempotencyRecord(
        operation=operation,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        response_status=response_status,
        response_body=response_body,
        created_at=resolved_now,
        expires_at=expires_at,
    )
    return idempotency_repository.create_record(session, record)
