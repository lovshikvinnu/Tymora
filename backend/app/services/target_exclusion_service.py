"""Stage 3.4 PR E temporary app exclusion service.

Invariants:
- Fixed duration is strictly 1,800 seconds (30 minutes); clients cannot control duration
  or authoritative timestamps.
- Underlying EnforcementTarget.enabled is NEVER modified by an exclusion.
- Signed leases and historical target snapshots are NEVER mutated.
- Activation, expiry, and early restoration apply only at a safe boundary (no open
  session bound to this device with an unsettled lease or unresolved command).
- All state transitions run inside BEGIN IMMEDIATE and append immutable audit rows.
- Read-only GETs never mutate database state.
- Idempotency falls back to permanent audit records scoped by
  (operation, idempotency_key, request_hash, device_id/resource_id) after the
  7-day idempotency cache expires so retries replay only matching requests and
  mismatches or cross-resource reuses return 409 IDEMPOTENCY_KEY_CONFLICT instead
  of colliding or raising permanent IntegrityErrors.
- Expiry semantics: ``expires_at`` is the earliest server UTC time at which an
  active exclusion becomes eligible for expiration/restoration. If a bound
  session is not at a safe boundary, the target stays ``effectively_excluded=True``
  with ``expiry_elapsed=True`` until safe-boundary reconciliation completes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.ids import new_uuid, parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.enforcement import (
    EnforcementDevice,
    TargetExclusionAudit,
    TargetTemporaryExclusion,
)
from app.repositories import (
    enforcement_repository,
    entertainment_repository,
    target_exclusion_repository,
    wallet_repository,
)
from app.schemas.target_exclusions import (
    DeviceTargetExclusionsResponse,
    TargetExclusionItemResponse,
    TargetExclusionMutationResponse,
)
from app.services import idempotency_service, target_service

TEMPORARY_EXCLUSION_DURATION_SECONDS = 1800
OP_TARGET_EXCLUSION_CREATE = "target_exclusion_create"
OP_TARGET_EXCLUSION_RESTORE = "target_exclusion_restore"
ACTOR_OWNER = "owner"
ACTOR_SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class ExclusionMutationResult:
    response: TargetExclusionMutationResponse
    status_code: int


def _resolve_now(now_utc: datetime | None = None) -> datetime:
    return ensure_utc(now_utc) if now_utc is not None else ensure_utc(utc_now())


def _parse_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _append_audit(
    session: Session,
    *,
    exclusion: TargetTemporaryExclusion,
    event_type: str,
    previous_status: str | None,
    new_status: str,
    actor_reference: str,
    occurred_at: datetime,
    operation: str | None = None,
    idempotency_key: str | None = None,
    request_hash: str | None = None,
    details: dict[str, Any] | None = None,
) -> TargetExclusionAudit:
    return target_exclusion_repository.create_audit(
        session,
        TargetExclusionAudit(
            id=new_uuid(),
            exclusion_id=exclusion.id,
            device_id=exclusion.device_id,
            target_id=exclusion.target_id,
            target_key=exclusion.target_key,
            target_display_name=exclusion.target_display_name,
            event_type=event_type,
            previous_status=previous_status,
            new_status=new_status,
            actor_reference=actor_reference,
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            details=details,
            occurred_at=occurred_at,
        ),
    )


def compute_exclusion_view(
    row: TargetTemporaryExclusion, *, now_utc: datetime
) -> TargetExclusionItemResponse:
    """Project a persisted exclusion row with derived remaining time and snapshot flags."""
    resolved_now = ensure_utc(now_utc)
    eff_at = coerce_utc(row.effective_at) if row.effective_at is not None else None
    exp_at = coerce_utc(row.expires_at) if row.expires_at is not None else None
    rest_req_at = (
        coerce_utc(row.restoration_requested_at)
        if row.restoration_requested_at is not None
        else None
    )
    ended_at = coerce_utc(row.ended_at) if row.ended_at is not None else None

    effectively_excluded = row.status in target_exclusion_repository.EFFECTIVE_EXCLUDED_STATUSES
    expiry_elapsed = bool(
        effectively_excluded and exp_at is not None and resolved_now >= exp_at
    )
    if effectively_excluded and exp_at is not None:
        remaining_seconds: int | None = max(0, int((exp_at - resolved_now).total_seconds()))
    else:
        remaining_seconds = None

    return TargetExclusionItemResponse(
        id=row.id,
        device_id=row.device_id,
        target_id=row.target_id,
        target_key=row.target_key,
        target_display_name=row.target_display_name,
        status=row.status,  # type: ignore[arg-type]
        duration_seconds=row.duration_seconds,
        requested_at=coerce_utc(row.requested_at),
        effective_at=eff_at,
        expires_at=exp_at,
        restoration_requested_at=rest_req_at,
        restoration_reason=row.restoration_reason,  # type: ignore[arg-type]
        ended_at=ended_at,
        end_reason=row.end_reason,  # type: ignore[arg-type]
        version=row.version,
        updated_at=coerce_utc(row.updated_at),
        remaining_seconds=remaining_seconds,
        effectively_excluded=effectively_excluded,
        expiry_elapsed=expiry_elapsed,
    )


def is_device_at_safe_boundary_in_tx(session: Session, device_id: UUID) -> bool:
    """Return True iff changing this device's effective target snapshot is provably safe.

    Fails closed whenever an open entertainment session is bound to this device and
    either has an unsettled lease (active/unsettled_missing) or an unresolved command
    (pending/acknowledged/recovery_required).
    """
    open_session = entertainment_repository.get_current_open_session(session)
    if open_session is None or open_session.device_id != device_id:
        return True
    unsettled = wallet_repository.get_unsettled_lease_for_session(session, open_session.id)
    if unsettled is not None:
        return False
    unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
        session, open_session.id
    )
    if unresolved_cmd is not None:
        return False
    return True


def get_effectively_excluded_target_ids_in_tx(
    session: Session, device_id: UUID
) -> set[UUID]:
    return target_exclusion_repository.list_effectively_excluded_target_ids(
        session, device_id
    )


def cancel_exclusions_for_targets_in_tx(
    session: Session,
    *,
    device_id: UUID,
    removed_target_ids: Iterable[UUID],
    disabled_target_ids: Iterable[UUID],
    now_utc: datetime,
    actor_reference: str = ACTOR_OWNER,
) -> int:
    """Cancel non-terminal exclusions for targets removed or disabled by owner target PUT."""
    removed_set = set(removed_target_ids)
    disabled_set = set(disabled_target_ids)
    if not removed_set and not disabled_set:
        return 0

    cancelled_count = 0
    for excl in target_exclusion_repository.list_non_terminal_exclusions_for_device(
        session, device_id
    ):
        reason: str | None = None
        if excl.target_id in removed_set:
            reason = "target_removed"
        elif excl.target_id in disabled_set:
            reason = "target_disabled"
        if reason is None:
            continue

        prev_status = excl.status
        excl.status = "cancelled"
        excl.ended_at = now_utc
        excl.end_reason = reason
        excl.version += 1
        excl.updated_at = now_utc
        session.flush()

        _append_audit(
            session,
            exclusion=excl,
            event_type="cancelled",
            previous_status=prev_status,
            new_status="cancelled",
            actor_reference=actor_reference,
            occurred_at=now_utc,
            details={"reason": reason},
        )
        cancelled_count += 1

    return cancelled_count


def reconcile_device_exclusions_in_tx(
    session: Session,
    *,
    device: EnforcementDevice,
    now_utc: datetime,
    actor_reference: str = ACTOR_SYSTEM,
) -> bool:
    """Advance eligible exclusion transitions and sync effective snapshot if safe.

    Returns True if any exclusion transitioned or the target snapshot changed.
    Strictly fails closed (zero writes) when the device is not at a safe boundary.
    """
    if device.status != "active":
        return False
    if not is_device_at_safe_boundary_in_tx(session, device.id):
        return False

    non_terminal = target_exclusion_repository.list_non_terminal_exclusions_for_device(
        session, device.id
    )
    if not non_terminal:
        return False

    transitioned = False
    for excl in non_terminal:
        if excl.status == "pending_activation":
            prev_status = excl.status
            excl.status = "active"
            excl.effective_at = now_utc
            excl.expires_at = now_utc + timedelta(seconds=TEMPORARY_EXCLUSION_DURATION_SECONDS)
            excl.version += 1
            excl.updated_at = now_utc
            session.flush()
            _append_audit(
                session,
                exclusion=excl,
                event_type="activated",
                previous_status=prev_status,
                new_status="active",
                actor_reference=actor_reference,
                occurred_at=now_utc,
                details={
                    "duration_seconds": TEMPORARY_EXCLUSION_DURATION_SECONDS,
                    "source": "safe_boundary_reconciliation",
                },
            )
            transitioned = True

        elif excl.status == "active":
            exp_at = coerce_utc(excl.expires_at) if excl.expires_at is not None else None
            if exp_at is not None and now_utc >= exp_at:
                prev_status = excl.status
                excl.status = "expired"
                excl.ended_at = now_utc
                excl.end_reason = "expired"
                excl.version += 1
                excl.updated_at = now_utc
                session.flush()
                _append_audit(
                    session,
                    exclusion=excl,
                    event_type="expired",
                    previous_status=prev_status,
                    new_status="expired",
                    actor_reference=actor_reference,
                    occurred_at=now_utc,
                    details={"reason": "expired"},
                )
                transitioned = True

        elif excl.status == "pending_restoration":
            prev_status = excl.status
            if excl.restoration_reason == "early_restore":
                new_status = "ended_early"
                end_reason = "early_restore"
                event_type = "ended_early"
            else:
                new_status = "expired"
                end_reason = "expired"
                event_type = "expired"
            excl.status = new_status
            excl.ended_at = now_utc
            excl.end_reason = end_reason
            excl.version += 1
            excl.updated_at = now_utc
            session.flush()
            _append_audit(
                session,
                exclusion=excl,
                event_type=event_type,
                previous_status=prev_status,
                new_status=new_status,
                actor_reference=actor_reference,
                occurred_at=now_utc,
                details={"reason": end_reason, "source": "safe_boundary_reconciliation"},
            )
            transitioned = True

    if transitioned:
        excluded_ids = get_effectively_excluded_target_ids_in_tx(session, device.id)
        target_service.sync_effective_target_snapshot_in_tx(
            session,
            device=device,
            excluded_target_ids=excluded_ids,
            now_utc=now_utc,
        )

    return transitioned


def _lookup_audit_idempotency_fallback(
    session: Session,
    *,
    device: EnforcementDevice,
    operation: str,
    idempotency_key: str,
    request_hash: str,
    resolved_now: datetime,
    expected_exclusion_id: UUID | None = None,
) -> ExclusionMutationResult | None:
    """Fallback after 7-day idempotency cache pruning using operation-scoped immutable audits."""
    prior_audit = target_exclusion_repository.get_first_audit_by_operation_and_idempotency_key(
        session,
        operation=operation,
        idempotency_key=idempotency_key,
    )
    if prior_audit is None:
        return None
    if (
        prior_audit.request_hash != request_hash
        or prior_audit.device_id != device.id
        or (
            expected_exclusion_id is not None
            and prior_audit.exclusion_id != expected_exclusion_id
        )
    ):
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used with a different request payload or target resource.",
            details={"operation": operation, "idempotency_key": idempotency_key},
        )
    prior_exclusion = target_exclusion_repository.get_exclusion_by_id(
        session, prior_audit.exclusion_id
    )
    if prior_exclusion is None or prior_exclusion.device_id != device.id:
        raise NotFoundError(code="EXCLUSION_NOT_FOUND", message="Exclusion was not found.")
    return ExclusionMutationResult(
        response=TargetExclusionMutationResponse(
            exclusion=compute_exclusion_view(prior_exclusion, now_utc=resolved_now),
            target_version=device.target_version,
            target_hash=device.target_hash,
            replayed=True,
            server_time=resolved_now,
        ),
        status_code=200,
    )


def list_exclusions_for_device(
    session_factory: sessionmaker[Session],
    *,
    device_id: UUID | str,
    include_terminal: bool = True,
    now_utc: datetime | None = None,
) -> DeviceTargetExclusionsResponse:
    """Strictly read-only fetch of temporary exclusions for a device."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    resolved_now = _resolve_now(now_utc)
    with session_factory() as session:
        device = enforcement_repository.get_device_by_id(session, parsed_device_id)
        if device is None:
            raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
        rows = target_exclusion_repository.list_exclusions_for_device(
            session, parsed_device_id, include_terminal=include_terminal
        )
        return DeviceTargetExclusionsResponse(
            device_id=device.id,
            target_version=device.target_version,
            target_hash=device.target_hash,
            server_time=resolved_now,
            exclusions=[compute_exclusion_view(r, now_utc=resolved_now) for r in rows],
        )


def request_exclusion(
    engine: Engine,
    *,
    device_id: UUID | str,
    target_id: UUID | str,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> ExclusionMutationResult:
    """Request a fixed 30-minute temporary exclusion for a configured enabled target."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    parsed_target_id = _parse_uuid(target_id, field_name="target_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)
    request_hash = idempotency_service.compute_request_hash(
        operation=OP_TARGET_EXCLUSION_CREATE,
        target_resource_id=parsed_device_id,
        payload={"target_id": str(parsed_target_id)},
    )

    with immediate_transaction(engine) as tx:
        device = enforcement_repository.get_device_by_id(tx, parsed_device_id)
        if device is None:
            raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
        if device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Temporary exclusions cannot be modified for a revoked device.",
            )

        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_TARGET_EXCLUSION_CREATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            replayed = TargetExclusionMutationResponse.model_validate_json(cached.body)
            return ExclusionMutationResult(
                response=replayed.model_copy(update={"replayed": True}),
                status_code=cached.status_code,
            )

        audit_replay = _lookup_audit_idempotency_fallback(
            tx,
            device=device,
            operation=OP_TARGET_EXCLUSION_CREATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            resolved_now=resolved_now,
        )
        if audit_replay is not None:
            return audit_replay

        # Validate target ownership and enabled status.
        targets = enforcement_repository.get_targets_by_ids(tx, [parsed_target_id])
        target = targets[0] if targets else None
        if target is None or target.device_id != device.id:
            raise NotFoundError(
                code="TARGET_NOT_FOUND",
                message="Configured target was not found for this device.",
            )
        if not bool(target.enabled):
            raise ConflictError(
                code="TARGET_DISABLED",
                message="Disabled targets cannot be temporarily excluded.",
            )

        # If safe, reconcile any already-elapsed exclusions before checking duplicates.
        safe_now = is_device_at_safe_boundary_in_tx(tx, device.id)
        if safe_now:
            reconcile_device_exclusions_in_tx(
                tx,
                device=device,
                now_utc=resolved_now,
                actor_reference=ACTOR_SYSTEM,
            )

        existing = target_exclusion_repository.get_non_terminal_exclusion_for_target(
            tx, device.id, target.id
        )
        if existing is not None:
            raise ConflictError(
                code="EXCLUSION_ALREADY_EXISTS",
                message="A non-terminal temporary exclusion already exists for this target.",
                details={
                    "exclusion_id": str(existing.id),
                    "status": existing.status,
                },
            )

        if safe_now:
            excl = TargetTemporaryExclusion(
                id=new_uuid(),
                device_id=device.id,
                target_id=target.id,
                target_key=target.target_key,
                target_display_name=target.display_name,
                status="active",
                duration_seconds=TEMPORARY_EXCLUSION_DURATION_SECONDS,
                requested_at=resolved_now,
                effective_at=resolved_now,
                expires_at=resolved_now + timedelta(seconds=TEMPORARY_EXCLUSION_DURATION_SECONDS),
                version=1,
                updated_at=resolved_now,
            )
            event_type = "activated"
            status_code = 201
        else:
            excl = TargetTemporaryExclusion(
                id=new_uuid(),
                device_id=device.id,
                target_id=target.id,
                target_key=target.target_key,
                target_display_name=target.display_name,
                status="pending_activation",
                duration_seconds=TEMPORARY_EXCLUSION_DURATION_SECONDS,
                requested_at=resolved_now,
                effective_at=None,
                expires_at=None,
                version=1,
                updated_at=resolved_now,
            )
            event_type = "requested_pending"
            status_code = 202

        target_exclusion_repository.create_exclusion(tx, excl)
        _append_audit(
            tx,
            exclusion=excl,
            event_type=event_type,
            previous_status=None,
            new_status=excl.status,
            actor_reference=ACTOR_OWNER,
            occurred_at=resolved_now,
            operation=OP_TARGET_EXCLUSION_CREATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            details={"duration_seconds": TEMPORARY_EXCLUSION_DURATION_SECONDS},
        )

        if safe_now:
            excluded_ids = get_effectively_excluded_target_ids_in_tx(tx, device.id)
            target_service.sync_effective_target_snapshot_in_tx(
                tx,
                device=device,
                excluded_target_ids=excluded_ids,
                now_utc=resolved_now,
            )

        resp = TargetExclusionMutationResponse(
            exclusion=compute_exclusion_view(excl, now_utc=resolved_now),
            target_version=device.target_version,
            target_hash=device.target_hash,
            replayed=False,
            server_time=resolved_now,
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_TARGET_EXCLUSION_CREATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=status_code,
            response_body=resp.model_dump_json(),
            now_utc=resolved_now,
        )
        return ExclusionMutationResult(response=resp, status_code=status_code)


def restore_exclusion(
    engine: Engine,
    *,
    device_id: UUID | str,
    exclusion_id: UUID | str,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> ExclusionMutationResult:
    """Request early restoration of a temporary target exclusion (safe-boundary gated)."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    parsed_exclusion_id = _parse_uuid(exclusion_id, field_name="exclusion_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)
    request_hash = idempotency_service.compute_request_hash(
        operation=OP_TARGET_EXCLUSION_RESTORE,
        target_resource_id=parsed_exclusion_id,
        payload={"device_id": str(parsed_device_id)},
    )

    with immediate_transaction(engine) as tx:
        device = enforcement_repository.get_device_by_id(tx, parsed_device_id)
        if device is None:
            raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
        if device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Temporary exclusions cannot be modified for a revoked device.",
            )

        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_TARGET_EXCLUSION_RESTORE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            replayed = TargetExclusionMutationResponse.model_validate_json(cached.body)
            return ExclusionMutationResult(
                response=replayed.model_copy(update={"replayed": True}),
                status_code=cached.status_code,
            )

        audit_replay = _lookup_audit_idempotency_fallback(
            tx,
            device=device,
            operation=OP_TARGET_EXCLUSION_RESTORE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            resolved_now=resolved_now,
            expected_exclusion_id=parsed_exclusion_id,
        )
        if audit_replay is not None:
            return audit_replay

        excl = target_exclusion_repository.get_exclusion_by_id(tx, parsed_exclusion_id)
        if excl is None or excl.device_id != device.id:
            raise NotFoundError(
                code="EXCLUSION_NOT_FOUND",
                message="Temporary exclusion was not found for this device.",
            )

        if excl.status not in ("pending_activation", "active"):
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot restore exclusion in status {excl.status!r}.",
                details={"exclusion_id": str(excl.id), "status": excl.status},
            )

        prev_status = excl.status
        safe_now = is_device_at_safe_boundary_in_tx(tx, device.id)
        need_snapshot_sync = False

        if prev_status == "pending_activation":
            # Never activated and never altered snapshot — end immediately without lease impact.
            excl.status = "ended_early"
            excl.ended_at = resolved_now
            excl.end_reason = "early_restore"
            excl.version += 1
            excl.updated_at = resolved_now
            event_type = "ended_early"
            status_code = 200
            details: dict[str, Any] = {"reason": "early_restore"}
        else:
            exp_at = coerce_utc(excl.expires_at) if excl.expires_at is not None else None
            already_expired = exp_at is not None and resolved_now >= exp_at
            if safe_now:
                if already_expired:
                    excl.status = "expired"
                    excl.ended_at = resolved_now
                    excl.end_reason = "expired"
                    event_type = "expired"
                    details = {"reason": "expired"}
                else:
                    excl.status = "ended_early"
                    excl.ended_at = resolved_now
                    excl.end_reason = "early_restore"
                    event_type = "ended_early"
                    details = {"reason": "early_restore"}
                excl.version += 1
                excl.updated_at = resolved_now
                status_code = 200
                need_snapshot_sync = True
            else:
                reason = "expired" if already_expired else "early_restore"
                excl.status = "pending_restoration"
                excl.restoration_requested_at = resolved_now
                excl.restoration_reason = reason
                excl.version += 1
                excl.updated_at = resolved_now
                event_type = "restoration_requested"
                status_code = 202
                details = {"reason": reason}

        tx.flush()
        _append_audit(
            tx,
            exclusion=excl,
            event_type=event_type,
            previous_status=prev_status,
            new_status=excl.status,
            actor_reference=ACTOR_OWNER,
            occurred_at=resolved_now,
            operation=OP_TARGET_EXCLUSION_RESTORE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            details=details,
        )

        if need_snapshot_sync:
            excluded_ids = get_effectively_excluded_target_ids_in_tx(tx, device.id)
            target_service.sync_effective_target_snapshot_in_tx(
                tx,
                device=device,
                excluded_target_ids=excluded_ids,
                now_utc=resolved_now,
            )

        resp = TargetExclusionMutationResponse(
            exclusion=compute_exclusion_view(excl, now_utc=resolved_now),
            target_version=device.target_version,
            target_hash=device.target_hash,
            replayed=False,
            server_time=resolved_now,
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_TARGET_EXCLUSION_RESTORE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=status_code,
            response_body=resp.model_dump_json(),
            now_utc=resolved_now,
        )
        return ExclusionMutationResult(response=resp, status_code=status_code)
