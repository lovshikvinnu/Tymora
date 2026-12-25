"""Stage 3.3 PR G (T7) recovery waiver, periodic reconciler, and startup integrity scan.

Scope strictly bounded to T7:
- Owner-only audited recovery waiver (POST /api/v1/entertainment-sessions/{session_id}/recovery/waive)
  preserving D3 explicit target_action for command-less waivers, append-only lease_recovery_audits,
  wallet reservation release + overdue lot materialization (no synthetic spend/report), and
  extension cancellation without DebtLot/consumed_seconds mutation (Pause preserves; Stop releases).
- Bounded multi-process-safe periodic command-deadline and expired-lease reconciler (5s interval,
  read-only SELECT pre-check, BEGIN IMMEDIATE only when overdue work exists, zero auto-settlement).
- Strictly read-only startup recovery integrity scan raising EntertainmentRecoveryIntegrityError.

PR H (T8 integration/release gate) is NOT implemented here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    InternalError,
    NotFoundError,
    ValidationError,
)
from app.core.ids import new_uuid, parse_uuidv4
from app.core.key_custody import CryptoRuntimeContext
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import create_session_factory, immediate_transaction
from app.models.debt import ExtensionAuthorization
from app.models.enforcement import (
    EnforcementDevice,
    EnforcementTargetSnapshot,
    LeaseRecoveryAudit,
    SessionCommand,
    SessionCommandEvent,
)
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
)
from app.models.wallet import IdempotencyRecord
from app.repositories import (
    debt_repository,
    enforcement_repository,
    entertainment_repository,
    idempotency_repository,
    wallet_repository,
)
from app.schemas.recovery import RecoveryWaiveRequest, RecoveryWaiveResponse
from app.services import command_service, debt_service, idempotency_service, wallet_service
from app.services.device_service import EMPTY_TARGETS_SHA256

logger = logging.getLogger(__name__)

LEASE_RECONCILIATION_GRACE_SECONDS = 10
RECONCILER_INTERVAL_SECONDS = 5.0
RECONCILER_BATCH_SIZE = 50
OP_RECOVERY_WAIVE = "recovery_waive"
# Permanent cross-path key ledger stored in existing idempotency_records using its
# schema-enforced UNIQUE(operation, idempotency_key) constraint (uq_idempotency_op_key).
# expires_at is pinned to UTC max-sentinel so prune_expired_records() never removes it,
# guaranteeing permanent DB-level uniqueness across BOTH lease-backed and zero-lease waivers
# without modifying Migration 0007.
OP_RECOVERY_WAIVE_PERMANENT = "recovery_waive_permanent"
PERMANENT_IDEMPOTENCY_EXPIRES_AT = datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
_SHA256_LOWER_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z")

CRITICAL_UNIQUE_INDEXES = (
    "uq_entertainment_sessions_single_open",
    "uq_entertainment_lease_single_unsettled",
    "uq_session_commands_single_unresolved",
    "uq_entertainment_segment_single_open",
    "uq_ext_auth_single_active_per_session",
    "uq_wallet_tx_entertainment_lease",
)

# SQLite implements table-level UniqueConstraint(...) as unnamed sqlite_autoindex_*
# entries, so verify them by unique index column list via PRAGMA index_list/index_info.
CRITICAL_UNIQUE_CONSTRAINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("lease_recovery_audits", ("lease_id",)),
    ("lease_recovery_audits", ("idempotency_key",)),
)


class EntertainmentRecoveryIntegrityError(RuntimeError):
    """Raised when the read-only startup entertainment recovery integrity scan fails."""


@dataclass(frozen=True, slots=True)
class ReconcilerTickResult:
    """Summary of one bounded reconciler tick."""

    pending_commands_moved: int
    acknowledged_commands_moved: int
    leases_marked_missing: int
    wrote: bool
    checked_at: datetime


def _resolve_now(now_utc: datetime | None = None) -> datetime:
    return ensure_utc(now_utc) if now_utc is not None else ensure_utc(utc_now())


def _parse_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


# ---------------------------------------------------------------------------
# A–E: Owner-authorized recovery waiver
# ---------------------------------------------------------------------------

def _build_replay_from_audit(
    tx: Session,
    audit: LeaseRecoveryAudit,
) -> RecoveryWaiveResponse:
    ent_session = entertainment_repository.get_session_by_id(
        tx, audit.entertainment_session_id
    )
    if ent_session is None:
        raise InternalError("Recovery audit references missing entertainment session.")
    session_status: Literal["paused", "completed"] = (
        "completed" if audit.target_action == "stop" else "paused"
    )
    return RecoveryWaiveResponse(
        audit_id=audit.id,
        entertainment_session_id=audit.entertainment_session_id,
        lease_id=audit.lease_id,
        device_id=audit.device_id,
        command_id=audit.command_id,
        command_status="waived" if audit.command_id is not None else None,
        action="owner_waiver",
        target_action=audit.target_action,  # type: ignore[arg-type]
        entitlement_type=audit.entitlement_type,  # type: ignore[arg-type]
        previous_lease_status=audit.previous_lease_status,  # type: ignore[arg-type]
        final_lease_status="cancelled",
        session_status=session_status,
        # Transient per-execution metrics are not stored in lease_recovery_audits;
        # return explicit NULL with metrics_available=False after 7-day cache expiry
        # rather than fabricating zero values (consistent with IMPL-002).
        released_reservation_seconds=None,
        expired_lot_count=None,
        expired_lot_seconds=None,
        released_extension_authorization_id=None,
        released_extension_seconds=None,
        closed_segment_id=None,
        closed_segment_duration_seconds=None,
        review_note=audit.review_note,
        actor_reference=audit.actor_reference,
        resolved_at=coerce_utc(audit.resolved_at),
        replayed=True,
        metrics_available=False,
    )


def _store_permanent_waiver_key_claim(
    tx: Session,
    *,
    idempotency_key: str,
    request_hash: str,
    claim_metadata: dict[str, str],
    resolved_now: datetime,
) -> IdempotencyRecord:
    """Persist a permanent DB-unique cross-path key claim in idempotency_records."""
    record = IdempotencyRecord(
        operation=OP_RECOVERY_WAIVE_PERMANENT,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        response_status=200,
        response_body=json.dumps(claim_metadata, separators=(",", ":"), sort_keys=True),
        created_at=resolved_now,
        expires_at=PERMANENT_IDEMPOTENCY_EXPIRES_AT,
    )
    return idempotency_repository.create_record(tx, record)


def _build_replay_from_waived_event(
    tx: Session,
    event: SessionCommandEvent,
) -> RecoveryWaiveResponse:
    cmd = entertainment_repository.get_command_by_id(tx, event.command_id)
    if cmd is None:
        raise InternalError("Waived command event references missing session command.")
    if cmd.lease_id is not None:
        raise InternalError(
            "Zero-lease waived command event references a command with a non-NULL lease_id."
        )
    if cmd.status != "waived" or cmd.resolved_at is None or cmd.completed_at is not None:
        raise InternalError(
            f"Zero-lease waived command {cmd.id} is in invalid terminal state ({cmd.status!r})."
        )
    if coerce_utc(cmd.resolved_at) != coerce_utc(event.occurred_at):
        raise InternalError(
            f"Zero-lease waived event {event.id} timestamp does not match command resolved_at."
        )
    details = event.details
    if not isinstance(details, dict) or details.get("zero_lease") is not True:
        raise InternalError(
            f"Waived command event {event.id} is missing valid zero_lease=true metadata."
        )
    raw_target = details.get("target_action")
    if raw_target not in ("pause", "stop"):
        raise InternalError(
            f"Zero-lease waived event {event.id} has missing or invalid target_action ({raw_target!r})."
        )
    if raw_target != cmd.command_type:
        raise InternalError(
            f"Zero-lease waived event {event.id} target_action ({raw_target!r}) "
            f"does not match command_type ({cmd.command_type!r})."
        )
    raw_key = details.get("idempotency_key")
    if not isinstance(raw_key, str) or not (1 <= len(raw_key.strip()) <= 64):
        raise InternalError(
            f"Zero-lease waived event {event.id} has missing or invalid idempotency_key."
        )
    raw_note = details.get("review_note")
    if not isinstance(raw_note, str) or not (1 <= len(raw_note.strip()) <= 1000):
        raise InternalError(
            f"Zero-lease waived event {event.id} has missing or invalid review_note."
        )
    raw_actor = details.get("actor_reference")
    if not isinstance(raw_actor, str) or not (1 <= len(raw_actor.strip()) <= 120):
        raise InternalError(
            f"Zero-lease waived event {event.id} has missing or invalid actor_reference."
        )
    target_action: Literal["pause", "stop"] = raw_target  # type: ignore[assignment]
    return RecoveryWaiveResponse(
        audit_id=None,
        entertainment_session_id=cmd.entertainment_session_id,
        lease_id=None,
        device_id=cmd.device_id,
        command_id=cmd.id,
        command_status="waived",
        action="owner_waiver",
        target_action=target_action,
        entitlement_type=None,
        previous_lease_status=None,
        final_lease_status=None,
        session_status="completed" if target_action == "stop" else "paused",
        released_reservation_seconds=None,
        expired_lot_count=None,
        expired_lot_seconds=None,
        released_extension_authorization_id=None,
        released_extension_seconds=None,
        closed_segment_id=None,
        closed_segment_duration_seconds=None,
        review_note=raw_note,
        actor_reference=raw_actor,
        resolved_at=coerce_utc(event.occurred_at),
        replayed=True,
        metrics_available=False,
    )


def _waive_zero_lease_command_in_tx(
    tx: Session,
    *,
    parsed_session_id: UUID,
    request: RecoveryWaiveRequest,
    normalized_key: str,
    request_hash: str,
    resolved_now: datetime,
) -> RecoveryWaiveResponse:
    """Resolve an overdue/revoked zero-lease command (lease_id IS NULL) via owner waiver.

    Migration 0007 requires non-NULL lease_recovery_audits.lease_id, so this path
    never creates a fake lease, fake LeaseRecoveryAudit, report, spend, or DebtLot.
    Instead it durably records the owner waiver in append-only session_command_events
    (event_type='waived', actor_class='owner') with the idempotency_key and review metadata.
    """
    if request.command_id is None:
        raise ValidationError(
            "Either lease_id or command_id (for a zero-lease command) must be provided."
        )

    ent_session = entertainment_repository.get_session_by_id(tx, parsed_session_id)
    if ent_session is None:
        raise NotFoundError(
            code="ENTERTAINMENT_SESSION_NOT_FOUND",
            message="Entertainment session was not found.",
        )
    if ent_session.device_id is None:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Entertainment session has no bound device.",
        )
    device = enforcement_repository.get_device_by_id(tx, ent_session.device_id)
    if device is None:
        raise NotFoundError(
            code="DEVICE_NOT_FOUND",
            message="Bound enforcement device was not found.",
        )

    bound_cmd = entertainment_repository.get_command_by_id(tx, request.command_id)
    if bound_cmd is None:
        raise NotFoundError(
            code="COMMAND_NOT_FOUND",
            message="Referenced session command was not found.",
        )
    if bound_cmd.entertainment_session_id != ent_session.id:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Command does not belong to the specified entertainment session.",
        )
    if bound_cmd.device_id != ent_session.device_id:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Command device binding does not match session device.",
        )
    if bound_cmd.lease_id is not None:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Command is bound to a lease; supply its exact lease_id for recovery waiver.",
            details={"command_id": str(bound_cmd.id), "lease_id": str(bound_cmd.lease_id)},
        )
    if bound_cmd.status not in entertainment_repository.UNRESOLVED_COMMAND_STATUSES:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot waive command in terminal status {bound_cmd.status!r}.",
            details={"command_id": str(bound_cmd.id), "status": bound_cmd.status},
        )
    if request.target_action is not None and request.target_action != bound_cmd.command_type:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=(
                f"Requested target_action {request.target_action!r} contradicts "
                f"active command type {bound_cmd.command_type!r}."
            ),
            details={
                "command_id": str(bound_cmd.id),
                "command_type": bound_cmd.command_type,
                "target_action": request.target_action,
            },
        )
    effective_target_action: Literal["pause", "stop"] = bound_cmd.command_type  # type: ignore[assignment]

    # Ensure no unsettled lease actually exists on this session.
    unsettled_lease = wallet_repository.get_unsettled_lease_for_session(tx, ent_session.id)
    if unsettled_lease is not None:
        raise ConflictError(
            code="LEASE_UNRECONCILED",
            message="Session has an unsettled lease; cannot execute zero-lease command waiver.",
            details={"lease_id": str(unsettled_lease.id)},
        )

    # Eligibility: recovery_required, revoked device, or elapsed ack/completion deadline.
    is_device_revoked = device.status == "revoked" and device.revoked_at is not None
    is_recovery_required = bound_cmd.status == "recovery_required"
    is_deadline_elapsed = (
        bound_cmd.status == "pending"
        and resolved_now
        >= coerce_utc(bound_cmd.created_at)
        + timedelta(seconds=command_service.COMMAND_ACK_DEADLINE_SECONDS)
    ) or (
        bound_cmd.status == "acknowledged"
        and bound_cmd.acknowledged_at is not None
        and resolved_now
        >= coerce_utc(bound_cmd.acknowledged_at)
        + timedelta(seconds=command_service.COMMAND_COMPLETION_DEADLINE_SECONDS)
    )
    if not (is_recovery_required or is_device_revoked or is_deadline_elapsed):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=(
                "Zero-lease command is not yet eligible for owner waiver; must be "
                "recovery_required, past its ack/completion deadline, or belong to a revoked device."
            ),
            details={"command_id": str(bound_cmd.id), "status": bound_cmd.status},
        )

    # Release unused active extension auth on Stop; preserve on Pause. Zero lease/debt/wallet mutation.
    released_ext_auth_id: UUID | None = None
    released_ext_seconds: int | None = None
    if effective_target_action == "stop":
        released_ext_auth_id, released_ext_seconds = (
            command_service._release_unused_extension_if_active(
                tx, entertainment_session_id=ent_session.id
            )
        )

    closed_seg_id, closed_seg_duration = (
        command_service._close_open_segments_with_accepted_usage(
            tx, ent_session=ent_session, resolved_now=resolved_now
        )
    )

    bound_cmd.status = "waived"
    bound_cmd.resolved_at = resolved_now
    bound_cmd.failure_code = "owner_waiver"
    tx.flush()
    waived_event = command_service._append_event(
        tx,
        command_id=bound_cmd.id,
        event_type="waived",
        actor_class="owner",
        occurred_at=resolved_now,
        details={
            "zero_lease": True,
            "idempotency_key": normalized_key,
            "target_action": effective_target_action,
            "review_note": request.review_note,
            "actor_reference": request.actor_reference,
            "confirm_unknown_usage": True,
        },
    )

    if effective_target_action == "pause":
        ent_session.status = "paused"
        ent_session.paused_at = resolved_now
        ent_session.updated_at = resolved_now
    else:
        ent_session.status = "completed"
        ent_session.ended_at = resolved_now
        ent_session.updated_at = resolved_now
    tx.flush()

    # No lease exists for a zero-lease command waiver, so lease-level metrics are
    # explicitly NULL (not fabricated zeros; consistent with IMPL-002).
    resp = RecoveryWaiveResponse(
        audit_id=None,
        entertainment_session_id=ent_session.id,
        lease_id=None,
        device_id=device.id,
        command_id=bound_cmd.id,
        command_status="waived",
        action="owner_waiver",
        target_action=effective_target_action,
        entitlement_type=None,
        previous_lease_status=None,
        final_lease_status=None,
        session_status=ent_session.status,  # type: ignore[arg-type]
        released_reservation_seconds=None,
        expired_lot_count=None,
        expired_lot_seconds=None,
        released_extension_authorization_id=released_ext_auth_id,
        released_extension_seconds=released_ext_seconds,
        closed_segment_id=closed_seg_id,
        closed_segment_duration_seconds=closed_seg_duration,
        review_note=request.review_note,
        actor_reference=request.actor_reference,
        resolved_at=resolved_now,
        replayed=False,
        metrics_available=True,
    )
    _store_permanent_waiver_key_claim(
        tx,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        claim_metadata={
            "path": "zero_lease",
            "command_id": str(bound_cmd.id),
            "event_id": str(waived_event.id),
        },
        resolved_now=resolved_now,
    )
    idempotency_service.store_cached_response(
        tx,
        operation=OP_RECOVERY_WAIVE,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        response_status=200,
        response_body=resp.model_dump_json(),
        now_utc=resolved_now,
    )
    return resp


def waive_lease_recovery(
    engine: Engine,
    *,
    session_id: UUID | str,
    request: RecoveryWaiveRequest,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> RecoveryWaiveResponse:
    """Atomically resolve an uncertain expired/revoked lease via explicit owner waiver."""
    parsed_session_id = _parse_uuid(session_id, field_name="session_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)

    request_hash = idempotency_service.compute_request_hash(
        operation=OP_RECOVERY_WAIVE,
        target_resource_id=parsed_session_id,
        payload=request.model_dump(mode="json"),
    )

    with immediate_transaction(engine) as tx:
        # 1. Check 7-day idempotency cache first (exact replay or conflict).
        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_RECOVERY_WAIVE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            return RecoveryWaiveResponse.model_validate_json(cached.body).model_copy(
                update={"replayed": True}
            )

        # 2. Permanent cross-path DB-unique key ledger check (survives 7d cache pruning
        #    and spans BOTH lease-backed and zero-lease waivers via uq_idempotency_op_key).
        permanent_claim = idempotency_repository.get_by_operation_and_key(
            tx,
            operation=OP_RECOVERY_WAIVE_PERMANENT,
            idempotency_key=normalized_key,
        )
        if permanent_claim is not None:
            if request.command_id is None and request.target_action is None:
                raise ValidationError(
                    "target_action ('pause' or 'stop') is required for command-less owner waiver."
                )
            if permanent_claim.request_hash != request_hash:
                raise ConflictError(
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency-Key was already used for a different recovery waiver.",
                    details={"idempotency_key": normalized_key},
                )
            try:
                claim_meta = json.loads(permanent_claim.response_body)
            except (TypeError, ValueError) as exc:
                raise InternalError("Permanent recovery waiver claim metadata is corrupted.") from exc
            if not isinstance(claim_meta, dict):
                raise InternalError("Permanent recovery waiver claim metadata is not an object.")
            claim_path = claim_meta.get("path")
            if claim_path == "lease":
                raw_audit_id = claim_meta.get("audit_id")
                try:
                    audit_id = parse_uuidv4(raw_audit_id, field_name="audit_id")
                except ValueError as exc:
                    raise InternalError(
                        "Permanent waiver claim has missing or invalid audit_id."
                    ) from exc
                audit = tx.get(LeaseRecoveryAudit, audit_id)
                if audit is None:
                    raise InternalError("Permanent waiver claim references missing LeaseRecoveryAudit.")
                if (
                    audit.idempotency_key != normalized_key
                    or audit.action != "owner_waiver"
                    or audit.entertainment_session_id != parsed_session_id
                    or audit.lease_id != request.lease_id
                    or audit.command_id != request.command_id
                    or audit.target_action != request.target_action
                    or audit.review_note != request.review_note
                    or audit.actor_reference != request.actor_reference
                ):
                    raise InternalError(
                        "Permanent waiver claim linkage does not match referenced LeaseRecoveryAudit or request."
                    )
                return _build_replay_from_audit(tx, audit)
            if claim_path == "zero_lease":
                raw_cmd_id = claim_meta.get("command_id")
                raw_event_id = claim_meta.get("event_id")
                try:
                    claim_cmd_id = parse_uuidv4(raw_cmd_id, field_name="command_id")
                    event_id = parse_uuidv4(raw_event_id, field_name="event_id")
                except ValueError as exc:
                    raise InternalError(
                        "Permanent waiver claim has missing or invalid command_id/event_id."
                    ) from exc
                event = tx.get(SessionCommandEvent, event_id)
                if event is None:
                    raise InternalError("Permanent waiver claim references missing SessionCommandEvent.")
                if event.event_type != "waived" or event.actor_class != "owner":
                    raise InternalError(
                        "Permanent waiver claim references event that is not an owner 'waived' event."
                    )
                if event.command_id != claim_cmd_id:
                    raise InternalError(
                        "Permanent waiver claim command_id does not match referenced SessionCommandEvent."
                    )
                replay_resp = _build_replay_from_waived_event(tx, event)
                ev_details = event.details if isinstance(event.details, dict) else {}
                if (
                    ev_details.get("idempotency_key") != normalized_key
                    or replay_resp.entertainment_session_id != parsed_session_id
                    or request.lease_id is not None
                    or request.command_id != event.command_id
                    or replay_resp.target_action != request.target_action
                    or replay_resp.review_note != request.review_note
                    or replay_resp.actor_reference != request.actor_reference
                ):
                    raise InternalError(
                        "Permanent waiver claim linkage does not match referenced SessionCommandEvent or request."
                    )
                return replay_resp
            raise InternalError(f"Permanent waiver claim has unknown path {claim_path!r}.")

        # 2b. Defense-in-depth durable record checks (in case idempotency_records rows were
        #     manually deleted outside prune_expired_records()).
        existing_audit_by_key = enforcement_repository.get_recovery_audit_by_idempotency_key(
            tx, normalized_key
        )
        if existing_audit_by_key is not None:
            if request.command_id is None and request.target_action is None:
                raise ValidationError(
                    "target_action ('pause' or 'stop') is required for command-less owner waiver."
                )
            same_target = (
                existing_audit_by_key.entertainment_session_id == parsed_session_id
                and existing_audit_by_key.lease_id == request.lease_id
                and existing_audit_by_key.command_id == request.command_id
                and existing_audit_by_key.target_action == request.target_action
                and existing_audit_by_key.review_note == request.review_note
                and existing_audit_by_key.actor_reference == request.actor_reference
            )
            if not same_target:
                raise ConflictError(
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency-Key was already used for a different recovery waiver.",
                    details={"idempotency_key": normalized_key},
                )
            return _build_replay_from_audit(tx, existing_audit_by_key)

        existing_waived_event = entertainment_repository.find_waived_event_by_idempotency_key(
            tx, normalized_key
        )
        if existing_waived_event is not None:
            cmd = entertainment_repository.get_command_by_id(tx, existing_waived_event.command_id)
            details = (
                existing_waived_event.details
                if isinstance(existing_waived_event.details, dict)
                else {}
            )
            same_zero_target = (
                cmd is not None
                and cmd.entertainment_session_id == parsed_session_id
                and request.lease_id is None
                and request.command_id == existing_waived_event.command_id
                and details.get("target_action") == request.target_action
                and details.get("review_note") == request.review_note
                and details.get("actor_reference") == request.actor_reference
            )
            if not same_zero_target:
                raise ConflictError(
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency-Key was already used for a different recovery waiver.",
                    details={"idempotency_key": normalized_key},
                )
            return _build_replay_from_waived_event(tx, existing_waived_event)

        # Zero-lease command waiver path (lease_id IS NULL).
        if request.lease_id is None:
            return _waive_zero_lease_command_in_tx(
                tx,
                parsed_session_id=parsed_session_id,
                request=request,
                normalized_key=normalized_key,
                request_hash=request_hash,
                resolved_now=resolved_now,
            )

        existing_audit_by_lease = enforcement_repository.get_recovery_audit_by_lease_id(
            tx, request.lease_id
        )
        if existing_audit_by_lease is not None:
            raise ConflictError(
                code="LEASE_ALREADY_RESOLVED",
                message="Lease has already been resolved by recovery waiver.",
                details={
                    "lease_id": str(request.lease_id),
                    "audit_id": str(existing_audit_by_lease.id),
                },
            )

        # 3. Re-read session, lease, device, and command inside BEGIN IMMEDIATE.
        ent_session = entertainment_repository.get_session_by_id(tx, parsed_session_id)
        if ent_session is None:
            raise NotFoundError(
                code="ENTERTAINMENT_SESSION_NOT_FOUND",
                message="Entertainment session was not found.",
            )
        if ent_session.device_id is None:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Entertainment session has no bound device.",
            )

        lease = wallet_repository.get_lease_by_id(tx, request.lease_id)
        if lease is None:
            raise NotFoundError(
                code="LEASE_NOT_FOUND",
                message=f"Entertainment lease {request.lease_id} was not found.",
            )
        if lease.entertainment_session_id != ent_session.id:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Lease does not belong to the specified entertainment session.",
            )
        if lease.device_id != ent_session.device_id:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Lease device binding does not match entertainment session device.",
            )

        device = enforcement_repository.get_device_by_id(tx, ent_session.device_id)
        if device is None:
            raise NotFoundError(
                code="DEVICE_NOT_FOUND",
                message="Bound enforcement device was not found.",
            )

        if lease.status not in ("active", "unsettled_missing"):
            raise ConflictError(
                code="LEASE_ALREADY_RESOLVED",
                message=f"Cannot waive lease in status {lease.status!r}.",
                details={"lease_id": str(lease.id), "status": lease.status},
            )
        previous_lease_status: Literal["active", "unsettled_missing"] = lease.status  # type: ignore[assignment]

        # 4. Validate command binding & explicit D3 target_action.
        unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
            tx, ent_session.id
        )
        bound_cmd: SessionCommand | None = None
        if request.command_id is not None:
            bound_cmd = entertainment_repository.get_command_by_id(tx, request.command_id)
            if bound_cmd is None:
                raise NotFoundError(
                    code="COMMAND_NOT_FOUND",
                    message="Referenced session command was not found.",
                )
            if bound_cmd.entertainment_session_id != ent_session.id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Command does not belong to the specified entertainment session.",
                )
            if bound_cmd.device_id != ent_session.device_id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Command device binding does not match session device.",
                )
            if bound_cmd.lease_id != lease.id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Command lease binding does not match the waived lease.",
                )
            if bound_cmd.status not in entertainment_repository.UNRESOLVED_COMMAND_STATUSES:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message=f"Cannot waive command in terminal status {bound_cmd.status!r}.",
                    details={"command_id": str(bound_cmd.id), "status": bound_cmd.status},
                )
            if request.target_action is not None and request.target_action != bound_cmd.command_type:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message=(
                        f"Requested target_action {request.target_action!r} contradicts "
                        f"active command type {bound_cmd.command_type!r}."
                    ),
                    details={
                        "command_id": str(bound_cmd.id),
                        "command_type": bound_cmd.command_type,
                        "target_action": request.target_action,
                    },
                )
            effective_target_action: Literal["pause", "stop"] = bound_cmd.command_type  # type: ignore[assignment]
        else:
            if unresolved_cmd is not None:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Command-less waiver cannot bypass an unresolved active command.",
                    details={
                        "existing_command_id": str(unresolved_cmd.id),
                        "existing_command_type": unresolved_cmd.command_type,
                        "existing_command_status": unresolved_cmd.status,
                    },
                )
            if request.target_action is None:
                raise ValidationError(
                    "target_action ('pause' or 'stop') is required for command-less owner waiver."
                )
            effective_target_action = request.target_action

        # 5. Waiver eligibility gate: past expiry + 10s grace OR revoked device.
        grace_deadline = coerce_utc(lease.expires_at) + timedelta(
            seconds=LEASE_RECONCILIATION_GRACE_SECONDS
        )
        is_past_grace = resolved_now >= grace_deadline
        is_device_revoked = device.status == "revoked" and device.revoked_at is not None
        if not (is_past_grace or is_device_revoked):
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=(
                    "Lease is not yet eligible for owner waiver; must pass signed expiry "
                    "plus 10-second reconciliation grace or belong to a revoked device."
                ),
                details={
                    "lease_id": str(lease.id),
                    "grace_deadline_at": grace_deadline.isoformat(),
                },
            )

        # 6. Entitlement-specific waiver accounting (NO report, NO spend/alloc, NO DebtLot).
        released_reservation_seconds = 0
        expired_lot_count = 0
        expired_lot_seconds = 0
        released_ext_auth_id: UUID | None = None
        released_ext_seconds: int | None = None

        if lease.entitlement_type == "wallet":
            active_reservations = wallet_repository.list_reservations_for_lease(
                tx, lease.id, active_only=True
            )
            total_reserved = sum(r.reserved_seconds for r in active_reservations)
            if total_reserved != lease.authorized_seconds:
                raise InternalError(
                    "Active wallet reservations do not match lease authorized_seconds."
                )
            for res in active_reservations:
                wallet_repository.resolve_reservation(
                    tx,
                    res,
                    consumed_seconds=0,
                    released_seconds=res.reserved_seconds,
                    status="released",
                    resolved_at=resolved_now,
                )
                released_reservation_seconds += res.reserved_seconds

            lease.status = "cancelled"
            lease.updated_at = resolved_now
            tx.flush()

            # Materialize expired lots ONLY after reservation release in the same transaction.
            expiry_res = wallet_service.materialize_expired_lots(tx, now_utc=resolved_now)
            expired_lot_count = expiry_res.expired_lot_count
            expired_lot_seconds = expiry_res.expired_seconds

            # If Stop waiver on a wallet lease while an active extension auth somehow exists, release it.
            if effective_target_action == "stop":
                released_ext_auth_id, released_ext_seconds = (
                    command_service._release_unused_extension_if_active(
                        tx, entertainment_session_id=ent_session.id
                    )
                )
        elif lease.entitlement_type == "extension":
            if lease.extension_authorization_id is None:
                raise InternalError("Extension lease is missing extension_authorization_id.")
            auth = debt_repository.get_extension_authorization_by_id(
                tx, lease.extension_authorization_id
            )
            if auth is None:
                raise InternalError("Extension lease references missing extension authorization.")
            debt_service.reconcile_extension_authorization_in_tx(tx, auth)

            lease.status = "cancelled"
            lease.updated_at = resolved_now
            tx.flush()

            if effective_target_action == "stop" and auth.status == "active":
                released = debt_service.release_extension_authorization_in_tx(
                    tx, authorization_id=auth.id
                )
                released_ext_auth_id = released.authorization_id
                released_ext_seconds = released.released_seconds
        else:
            raise InternalError(f"Unsupported entitlement_type {lease.entitlement_type!r}.")

        # 7. Close any open segment using accepted usage ONLY (never infer missing usage).
        closed_seg_id, closed_seg_duration = (
            command_service._close_open_segments_with_accepted_usage(
                tx, ent_session=ent_session, resolved_now=resolved_now
            )
        )

        # 8. Resolve bound command as 'waived' (if any) and finalize session state.
        if bound_cmd is not None:
            bound_cmd.status = "waived"
            bound_cmd.resolved_at = resolved_now
            bound_cmd.failure_code = "owner_waiver"
            tx.flush()
            command_service._append_event(
                tx,
                command_id=bound_cmd.id,
                event_type="waived",
                actor_class="owner",
                occurred_at=resolved_now,
                details={
                    "lease_id": str(lease.id),
                    "target_action": effective_target_action,
                    "actor_reference": request.actor_reference,
                },
            )

        if effective_target_action == "pause":
            ent_session.status = "paused"
            ent_session.paused_at = resolved_now
            ent_session.updated_at = resolved_now
        else:
            ent_session.status = "completed"
            ent_session.ended_at = resolved_now
            ent_session.updated_at = resolved_now
        tx.flush()

        # 9. Persist append-only immutable recovery audit record (D3 CHECKs enforced by DB).
        audit = LeaseRecoveryAudit(
            id=new_uuid(),
            entertainment_session_id=ent_session.id,
            lease_id=lease.id,
            device_id=device.id,
            command_id=bound_cmd.id if bound_cmd is not None else None,
            action="owner_waiver",
            target_action=effective_target_action,
            entitlement_type=lease.entitlement_type,
            previous_lease_status=previous_lease_status,
            final_lease_status="cancelled",
            review_note=request.review_note,
            actor_reference=request.actor_reference,
            idempotency_key=normalized_key,
            resolved_at=resolved_now,
            created_at=resolved_now,
        )
        enforcement_repository.create_recovery_audit(tx, audit)

        resp = RecoveryWaiveResponse(
            audit_id=audit.id,
            entertainment_session_id=ent_session.id,
            lease_id=lease.id,
            device_id=device.id,
            command_id=bound_cmd.id if bound_cmd is not None else None,
            command_status="waived" if bound_cmd is not None else None,
            action="owner_waiver",
            target_action=effective_target_action,
            entitlement_type=lease.entitlement_type,  # type: ignore[arg-type]
            previous_lease_status=previous_lease_status,
            final_lease_status="cancelled",
            session_status=ent_session.status,  # type: ignore[arg-type]
            released_reservation_seconds=released_reservation_seconds,
            expired_lot_count=expired_lot_count,
            expired_lot_seconds=expired_lot_seconds,
            released_extension_authorization_id=released_ext_auth_id,
            released_extension_seconds=released_ext_seconds,
            closed_segment_id=closed_seg_id,
            closed_segment_duration_seconds=closed_seg_duration,
            review_note=request.review_note,
            actor_reference=request.actor_reference,
            resolved_at=resolved_now,
            replayed=False,
        )
        _store_permanent_waiver_key_claim(
            tx,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            claim_metadata={
                "path": "lease",
                "audit_id": str(audit.id),
            },
            resolved_now=resolved_now,
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_RECOVERY_WAIVE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=resp.model_dump_json(),
            now_utc=resolved_now,
        )
        return resp


# ---------------------------------------------------------------------------
# F–I: Periodic bounded command-deadline & expired-lease reconciler
# ---------------------------------------------------------------------------

def run_reconciler_tick(
    engine: Engine,
    *,
    now_utc: datetime | None = None,
    batch_size: int = RECONCILER_BATCH_SIZE,
) -> ReconcilerTickResult:
    """Execute one bounded, multi-process-safe reconciliation tick.

    1. Short read-only SELECT identifies overdue pending commands, overdue
       acknowledged commands, and overdue active leases.
    2. If no overdue work exists, exits without acquiring a write transaction.
    3. Otherwise processes each batch inside BEGIN IMMEDIATE, re-validating
       every candidate predicate before updating status or appending events.
    Never settles, cancels, waives, synthesizes reports, or finalizes sessions.
    """
    resolved_now = _resolve_now(now_utc)
    ack_cutoff = resolved_now - timedelta(seconds=command_service.COMMAND_ACK_DEADLINE_SECONDS)
    comp_cutoff = resolved_now - timedelta(
        seconds=command_service.COMMAND_COMPLETION_DEADLINE_SECONDS
    )
    lease_cutoff = resolved_now - timedelta(seconds=LEASE_RECONCILIATION_GRACE_SECONDS)

    # 1. Read-only pre-check (no write lock when idle).
    session_factory = create_session_factory(engine)
    with session_factory() as read_sess:
        pending_ids = entertainment_repository.list_overdue_pending_command_ids(
            read_sess, created_cutoff=ack_cutoff, limit=batch_size
        )
        acked_ids = entertainment_repository.list_overdue_acknowledged_command_ids(
            read_sess, acknowledged_cutoff=comp_cutoff, limit=batch_size
        )
        lease_ids = entertainment_repository.list_overdue_active_lease_ids(
            read_sess, expires_cutoff=lease_cutoff, limit=batch_size
        )

    if not pending_ids and not acked_ids and not lease_ids:
        return ReconcilerTickResult(
            pending_commands_moved=0,
            acknowledged_commands_moved=0,
            leases_marked_missing=0,
            wrote=False,
            checked_at=resolved_now,
        )

    pending_moved = 0
    acked_moved = 0
    leases_moved = 0

    # 2. Separate short BEGIN IMMEDIATE transactions per category to bound lock duration.
    if pending_ids:
        with immediate_transaction(engine) as tx:
            for cmd_id in pending_ids:
                cmd = entertainment_repository.get_command_by_id(tx, cmd_id)
                if cmd is None or cmd.status != "pending":
                    continue
                if coerce_utc(cmd.created_at) > ack_cutoff:
                    continue
                cmd.status = "recovery_required"
                cmd.failure_code = "ack_deadline_elapsed"
                tx.flush()
                command_service._append_event(
                    tx,
                    command_id=cmd.id,
                    event_type="deadline_elapsed",
                    actor_class="reconciler",
                    occurred_at=resolved_now,
                    details={"deadline": "acknowledgement"},
                )
                pending_moved += 1

    if acked_ids:
        with immediate_transaction(engine) as tx:
            for cmd_id in acked_ids:
                cmd = entertainment_repository.get_command_by_id(tx, cmd_id)
                if cmd is None or cmd.status != "acknowledged" or cmd.acknowledged_at is None:
                    continue
                if coerce_utc(cmd.acknowledged_at) > comp_cutoff:
                    continue
                cmd.status = "recovery_required"
                cmd.failure_code = "completion_deadline_elapsed"
                tx.flush()
                command_service._append_event(
                    tx,
                    command_id=cmd.id,
                    event_type="deadline_elapsed",
                    actor_class="reconciler",
                    occurred_at=resolved_now,
                    details={"deadline": "completion"},
                )
                acked_moved += 1

    if lease_ids:
        with immediate_transaction(engine) as tx:
            for lease_id in lease_ids:
                lease = wallet_repository.get_lease_by_id(tx, lease_id)
                if lease is None or lease.status != "active":
                    continue
                if coerce_utc(lease.expires_at) > lease_cutoff:
                    continue
                wallet_service.mark_lease_unsettled_missing_in_tx(
                    tx, lease_id=lease.id, now_utc=resolved_now
                )
                leases_moved += 1

    wrote = (pending_moved + acked_moved + leases_moved) > 0
    if wrote:
        logger.info(
            "Reconciler tick moved pending_commands=%d acknowledged_commands=%d leases_missing=%d",
            pending_moved,
            acked_moved,
            leases_moved,
        )
    return ReconcilerTickResult(
        pending_commands_moved=pending_moved,
        acknowledged_commands_moved=acked_moved,
        leases_marked_missing=leases_moved,
        wrote=wrote,
        checked_at=resolved_now,
    )


async def reconciler_loop(
    engine: Engine,
    stop_event: asyncio.Event,
    *,
    interval_seconds: float = RECONCILER_INTERVAL_SECONDS,
) -> None:
    """Periodic background loop running run_reconciler_tick in a worker thread."""
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                break
            except TimeoutError:
                pass
            if stop_event.is_set():
                break
            try:
                await asyncio.to_thread(run_reconciler_tick, engine)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Periodic recovery reconciler tick failed.")
    except asyncio.CancelledError:
        logger.info("Periodic recovery reconciler task cancelled cleanly.")
        raise


# ---------------------------------------------------------------------------
# J: Strictly read-only startup entertainment recovery integrity scan
# ---------------------------------------------------------------------------

def run_startup_entertainment_integrity_scan(
    engine: Engine,
    *,
    crypto_context: CryptoRuntimeContext | None = None,
) -> None:
    """Validate all Stage 3.3 recovery invariants read-only before accepting agent traffic.

    Never mutates, settles, cancels, waives, expires, synthesizes, or repairs any row.
    Raises ``EntertainmentRecoveryIntegrityError`` on any invariant violation.
    """
    violations: list[str] = []

    with engine.connect() as conn:
        fk_enabled = conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        if fk_enabled != 1:
            violations.append(f"SQLite PRAGMA foreign_keys is {fk_enabled}, expected 1.")
        fk_errors = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            violations.append(f"SQLite PRAGMA foreign_key_check reported {len(fk_errors)} violation(s).")
        existing_indexes = {
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        missing_indexes = [idx for idx in CRITICAL_UNIQUE_INDEXES if idx not in existing_indexes]
        if missing_indexes:
            violations.append(f"Missing critical unique index(es): {', '.join(missing_indexes)}.")

        # Verify table-level UNIQUE constraints via PRAGMA index_list/index_info.
        unique_cols_by_table: dict[str, set[tuple[str, ...]]] = {}
        for table_name, required_cols in CRITICAL_UNIQUE_CONSTRAINTS:
            if table_name not in unique_cols_by_table:
                idx_rows = conn.exec_driver_sql(
                    f'PRAGMA index_list("{table_name}")'
                ).fetchall()
                col_sets: set[tuple[str, ...]] = set()
                for row in idx_rows:
                    idx_name = row[1]
                    is_unique = bool(row[2])
                    is_partial = bool(row[4]) if len(row) > 4 else False
                    if not is_unique or is_partial:
                        continue
                    info_rows = conn.exec_driver_sql(
                        f'PRAGMA index_info("{idx_name}")'
                    ).fetchall()
                    cols = tuple(info[2] for info in sorted(info_rows, key=lambda r: r[0]))
                    col_sets.add(cols)
                unique_cols_by_table[table_name] = col_sets
            if required_cols not in unique_cols_by_table[table_name]:
                violations.append(
                    f"Missing critical unique constraint on {table_name}({', '.join(required_cols)})."
                )

    if violations:
        raise EntertainmentRecoveryIntegrityError("; ".join(violations))

    session_factory = create_session_factory(engine)
    with session_factory() as session:
        # 1. Every active entertainment session has a non-null existing device binding.
        #    (A revoked bound device is a valid recovery condition.)
        active_sessions = list(
            session.execute(
                select(EntertainmentSession).where(EntertainmentSession.status == "active")
            ).scalars().all()
        )
        for ent in active_sessions:
            if ent.device_id is None:
                violations.append(f"Active entertainment session {ent.id} has NULL device_id.")
                continue
            dev = session.get(EnforcementDevice, ent.device_id)
            if dev is None:
                violations.append(
                    f"Active entertainment session {ent.id} references missing device {ent.device_id}."
                )

        # 2. No session has more than one unresolved command.
        multi_cmd_rows = session.execute(
            select(SessionCommand.entertainment_session_id, func.count(SessionCommand.id))
            .where(SessionCommand.status.in_(entertainment_repository.UNRESOLVED_COMMAND_STATUSES))
            .group_by(SessionCommand.entertainment_session_id)
            .having(func.count(SessionCommand.id) > 1)
        ).all()
        for sess_id, cnt in multi_cmd_rows:
            violations.append(
                f"Entertainment session {sess_id} has {cnt} unresolved commands (max 1)."
            )

        # 3. No session or device has more than one unsettled lease.
        multi_lease_sess = session.execute(
            select(
                EntertainmentSessionLease.entertainment_session_id,
                func.count(EntertainmentSessionLease.id),
            )
            .where(EntertainmentSessionLease.status.in_(("active", "unsettled_missing")))
            .group_by(EntertainmentSessionLease.entertainment_session_id)
            .having(func.count(EntertainmentSessionLease.id) > 1)
        ).all()
        for sess_id, cnt in multi_lease_sess:
            violations.append(
                f"Entertainment session {sess_id} has {cnt} unsettled leases (max 1)."
            )
        multi_lease_dev = session.execute(
            select(
                EntertainmentSessionLease.device_id,
                func.count(EntertainmentSessionLease.id),
            )
            .where(
                EntertainmentSessionLease.device_id.is_not(None),
                EntertainmentSessionLease.status.in_(("active", "unsettled_missing")),
            )
            .group_by(EntertainmentSessionLease.device_id)
            .having(func.count(EntertainmentSessionLease.id) > 1)
        ).all()
        for dev_id, cnt in multi_lease_dev:
            violations.append(
                f"Enforcement device {dev_id} has {cnt} unsettled leases (max 1)."
            )

        # 4–7. Command/session/device/lease binding agreement, timestamps, and terminal-command check.
        all_commands = list(session.execute(select(SessionCommand)).scalars().all())
        for cmd in all_commands:
            ent = session.get(EntertainmentSession, cmd.entertainment_session_id)
            dev = session.get(EnforcementDevice, cmd.device_id)
            if ent is None:
                violations.append(f"Command {cmd.id} references missing session {cmd.entertainment_session_id}.")
            elif ent.device_id is None:
                violations.append(
                    f"Command {cmd.id} references session {ent.id} with NULL device_id."
                )
            elif ent.device_id != cmd.device_id:
                violations.append(
                    f"Command {cmd.id} device_id {cmd.device_id} != session device_id {ent.device_id}."
                )
            if dev is None:
                violations.append(f"Command {cmd.id} references missing device {cmd.device_id}.")

            # Timestamp/status consistency.
            if cmd.status in ("pending", "acknowledged", "recovery_required"):
                if cmd.resolved_at is not None or cmd.completed_at is not None:
                    violations.append(
                        f"Unresolved command {cmd.id} ({cmd.status}) has non-NULL resolved_at/completed_at."
                    )
                if cmd.status == "acknowledged" and cmd.acknowledged_at is None:
                    violations.append(f"Acknowledged command {cmd.id} has NULL acknowledged_at.")
            elif cmd.status == "completed":
                if cmd.acknowledged_at is None or cmd.completed_at is None or cmd.resolved_at is None:
                    violations.append(f"Completed command {cmd.id} is missing required timestamps.")
            elif cmd.status in ("waived", "superseded"):
                if cmd.resolved_at is None or cmd.completed_at is not None:
                    violations.append(f"Terminal command {cmd.id} ({cmd.status}) has invalid timestamps.")

            if cmd.lease_id is not None:
                lease = session.get(EntertainmentSessionLease, cmd.lease_id)
                if lease is None:
                    violations.append(f"Command {cmd.id} references missing lease {cmd.lease_id}.")
                else:
                    if lease.entertainment_session_id != cmd.entertainment_session_id:
                        violations.append(
                            f"Command {cmd.id} lease {lease.id} belongs to different session."
                        )
                    if lease.device_id is None:
                        violations.append(
                            f"Command {cmd.id} lease {lease.id} has NULL device_id."
                        )
                    elif lease.device_id != cmd.device_id:
                        violations.append(
                            f"Command {cmd.id} lease {lease.id} device_id does not match command."
                        )
                    if cmd.status in ("completed", "waived") and lease.status in (
                        "active",
                        "unsettled_missing",
                    ):
                        violations.append(
                            f"Terminal command {cmd.id} ({cmd.status}) still references unresolved lease {lease.id} ({lease.status})."
                        )

        # 8. Extension authorization exposure reconciles with debt lots.
        all_auths = list(session.execute(select(ExtensionAuthorization)).scalars().all())
        for auth in all_auths:
            try:
                debt_service.reconcile_extension_authorization_in_tx(session, auth)
            except InternalError as exc:
                violations.append(
                    f"Extension authorization {auth.id} failed reconciliation: {exc.message}"
                )

        # 9. Completed sessions must not retain active unused extension exposure.
        completed_active_auths = list(
            session.execute(
                select(ExtensionAuthorization)
                .join(
                    EntertainmentSession,
                    ExtensionAuthorization.entertainment_session_id == EntertainmentSession.id,
                )
                .where(
                    EntertainmentSession.status == "completed",
                    ExtensionAuthorization.status == "active",
                )
            ).scalars().all()
        )
        for auth in completed_active_auths:
            violations.append(
                f"Completed session {auth.entertainment_session_id} retains active extension authorization {auth.id}."
            )

        # 10. Outstanding leases: non-NULL device/session agreement and required Stage 3.3
        #     contract metadata (target_snapshot_id, target_snapshot_hash, signing_key_id,
        #     contract_version), plus snapshot/key resolvability.
        unsettled_leases = list(
            session.execute(
                select(EntertainmentSessionLease).where(
                    EntertainmentSessionLease.status.in_(("active", "unsettled_missing"))
                )
            ).scalars().all()
        )
        for lease in unsettled_leases:
            ent = session.get(EntertainmentSession, lease.entertainment_session_id)
            if ent is None:
                violations.append(
                    f"Outstanding lease {lease.id} references missing session {lease.entertainment_session_id}."
                )
            elif ent.device_id is None:
                violations.append(
                    f"Outstanding lease {lease.id} references session {ent.id} with NULL device_id."
                )
            if lease.device_id is None:
                violations.append(f"Outstanding lease {lease.id} has NULL device_id.")
            elif ent is not None and ent.device_id is not None and ent.device_id != lease.device_id:
                violations.append(
                    f"Outstanding lease {lease.id} device_id {lease.device_id} != session device_id {ent.device_id}."
                )

            if lease.target_snapshot_id is None:
                # Per lease_service._resolve_current_target_snapshot(), a freshly enrolled
                # device at target_version == 0 has no enforcement_target_snapshots row yet
                # and binds EMPTY_TARGETS_SHA256. Any other NULL target_snapshot_id fails closed.
                bound_dev = (
                    session.get(EnforcementDevice, lease.device_id)
                    if lease.device_id is not None
                    else None
                )
                is_valid_empty_v0 = (
                    bound_dev is not None
                    and bound_dev.target_version == 0
                    and bound_dev.target_hash == EMPTY_TARGETS_SHA256
                    and lease.target_snapshot_hash == EMPTY_TARGETS_SHA256
                )
                if not is_valid_empty_v0:
                    violations.append(
                        f"Outstanding lease {lease.id} has NULL target_snapshot_id without canonical empty target_version=0 binding."
                    )
            if lease.target_snapshot_hash is None:
                violations.append(f"Outstanding lease {lease.id} has NULL target_snapshot_hash.")
            if lease.signing_key_id is None:
                violations.append(f"Outstanding lease {lease.id} has NULL signing_key_id.")
            if lease.contract_version is None or lease.contract_version < 1:
                violations.append(
                    f"Outstanding lease {lease.id} has missing or invalid contract_version ({lease.contract_version!r})."
                )

            if lease.target_snapshot_id is not None:
                snap = session.get(EnforcementTargetSnapshot, lease.target_snapshot_id)
                if snap is None:
                    violations.append(
                        f"Outstanding lease {lease.id} references missing target snapshot {lease.target_snapshot_id}."
                    )
                else:
                    if lease.device_id is not None and snap.device_id != lease.device_id:
                        violations.append(
                            f"Outstanding lease {lease.id} target snapshot belongs to different device."
                        )
                    if (
                        lease.target_snapshot_hash is not None
                        and snap.hash != lease.target_snapshot_hash
                    ):
                        violations.append(
                            f"Outstanding lease {lease.id} target_snapshot_hash mismatches snapshot hash."
                        )
            # Per Architecture Resolution §8.6, signing_key_id resolvability is required ONLY for
            # outstanding (active / unsettled_missing) leases. Terminal/historical leases
            # (settled / cancelled) may legitimately reference retired keys from earlier rotations.
            if lease.signing_key_id is not None:
                if crypto_context is None or lease.signing_key_id != crypto_context.signing_key_id:
                    violations.append(
                        f"Outstanding lease {lease.id} references unresolvable signing_key_id {lease.signing_key_id!r}."
                    )

        # 11. Recovery audit cross-row integrity (session/lease/device/command agreement
        #     and expected owner_waiver terminal states).
        all_audits = list(session.execute(select(LeaseRecoveryAudit)).scalars().all())
        for audit in all_audits:
            ent = session.get(EntertainmentSession, audit.entertainment_session_id)
            dev = session.get(EnforcementDevice, audit.device_id)
            lease = session.get(EntertainmentSessionLease, audit.lease_id)

            if ent is None:
                violations.append(
                    f"Recovery audit {audit.id} references missing session {audit.entertainment_session_id}."
                )
            elif ent.device_id is None:
                violations.append(
                    f"Recovery audit {audit.id} references session {ent.id} with NULL device_id."
                )
            elif ent.device_id != audit.device_id:
                violations.append(
                    f"Recovery audit {audit.id} device_id {audit.device_id} != session device_id {ent.device_id}."
                )

            if dev is None:
                violations.append(
                    f"Recovery audit {audit.id} references missing device {audit.device_id}."
                )

            if lease is None:
                violations.append(
                    f"Recovery audit {audit.id} references missing lease {audit.lease_id}."
                )
            else:
                if lease.entertainment_session_id != audit.entertainment_session_id:
                    violations.append(
                        f"Recovery audit {audit.id} lease {lease.id} belongs to different session."
                    )
                if lease.device_id is None:
                    violations.append(
                        f"Recovery audit {audit.id} lease {lease.id} has NULL device_id."
                    )
                elif lease.device_id != audit.device_id:
                    violations.append(
                        f"Recovery audit {audit.id} lease {lease.id} device_id does not match audit."
                    )
                if lease.entitlement_type != audit.entitlement_type:
                    violations.append(
                        f"Recovery audit {audit.id} entitlement_type {audit.entitlement_type!r} != lease {lease.entitlement_type!r}."
                    )
                if lease.status != audit.final_lease_status:
                    violations.append(
                        f"Recovery audit {audit.id} final_lease_status {audit.final_lease_status!r} != lease status {lease.status!r}."
                    )

            if audit.action == "owner_waiver":
                if audit.target_action not in ("pause", "stop"):
                    violations.append(
                        f"Owner waiver audit {audit.id} has invalid target_action {audit.target_action!r}."
                    )
                if audit.previous_lease_status not in ("active", "unsettled_missing"):
                    violations.append(
                        f"Owner waiver audit {audit.id} has invalid previous_lease_status {audit.previous_lease_status!r}."
                    )
                if audit.final_lease_status != "cancelled":
                    violations.append(
                        f"Owner waiver audit {audit.id} must have final_lease_status='cancelled', got {audit.final_lease_status!r}."
                    )
                if ent is not None:
                    if audit.target_action == "stop" and ent.status != "completed":
                        violations.append(
                            f"Stop owner waiver audit {audit.id} references session in status {ent.status!r} (expected 'completed')."
                        )
                    elif audit.target_action == "pause" and ent.status not in (
                        "paused",
                        "active",
                        "completed",
                    ):
                        violations.append(
                            f"Pause owner waiver audit {audit.id} references session in invalid status {ent.status!r}."
                        )
            elif audit.action == "evidence_reconciled":
                # Current T7 creates only owner_waiver audits; evidence_reconciled is reserved
                # in the frozen schema. Validate strictly schema-supported invariants below.
                if audit.target_action is not None:
                    violations.append(
                        f"Evidence-reconciled audit {audit.id} must have NULL target_action."
                    )
                if audit.previous_lease_status not in ("active", "unsettled_missing"):
                    violations.append(
                        f"Evidence-reconciled audit {audit.id} has invalid previous_lease_status {audit.previous_lease_status!r}."
                    )
                if audit.final_lease_status not in ("settled", "cancelled"):
                    violations.append(
                        f"Evidence-reconciled audit {audit.id} has unresolved final_lease_status {audit.final_lease_status!r}."
                    )
                if audit.final_lease_status == "settled" and lease is not None:
                    has_report = (
                        session.execute(
                            select(EntertainmentLeaseReport.id).where(
                                EntertainmentLeaseReport.lease_id == lease.id
                            )
                        ).scalar_one_or_none()
                        is not None
                    )
                    if not has_report:
                        violations.append(
                            f"Evidence-reconciled audit {audit.id} claims settled lease {lease.id} with no EntertainmentLeaseReport."
                        )
            else:
                violations.append(
                    f"Recovery audit {audit.id} has invalid action {audit.action!r}."
                )

            if audit.command_id is not None:
                cmd = session.get(SessionCommand, audit.command_id)
                if cmd is None:
                    violations.append(
                        f"Recovery audit {audit.id} references missing command {audit.command_id}."
                    )
                else:
                    if cmd.entertainment_session_id != audit.entertainment_session_id:
                        violations.append(
                            f"Recovery audit {audit.id} command {cmd.id} belongs to different session."
                        )
                    if cmd.device_id != audit.device_id:
                        violations.append(
                            f"Recovery audit {audit.id} command {cmd.id} device_id does not match audit."
                        )
                    if cmd.lease_id != audit.lease_id:
                        violations.append(
                            f"Recovery audit {audit.id} command {cmd.id} lease_id does not match audit."
                        )
                    if audit.action == "owner_waiver":
                        if cmd.status != "waived":
                            violations.append(
                                f"Owner waiver audit {audit.id} command {cmd.id} is in status {cmd.status!r} (expected 'waived')."
                            )
                        if cmd.command_type != audit.target_action:
                            violations.append(
                                f"Owner waiver audit {audit.id} target_action {audit.target_action!r} != command_type {cmd.command_type!r}."
                            )
                        if cmd.resolved_at is None:
                            violations.append(
                                f"Owner waiver audit {audit.id} waived command {cmd.id} has NULL resolved_at."
                            )
                    elif audit.action == "evidence_reconciled":
                        if cmd.status != "completed":
                            violations.append(
                                f"Evidence-reconciled audit {audit.id} command {cmd.id} is in status {cmd.status!r} (expected 'completed')."
                            )
                        if cmd.resolved_at is None or cmd.completed_at is None:
                            violations.append(
                                f"Evidence-reconciled audit {audit.id} completed command {cmd.id} is missing resolved_at/completed_at."
                            )

        # 12. Zero-lease owner-waiver SessionCommandEvent consistency & cross-path key uniqueness.
        #     Leaves ordinary agent/owner 'waived' events (without details.zero_lease == true) untouched.
        seen_audit_keys = {audit.idempotency_key for audit in all_audits}
        seen_zero_lease_keys: dict[str, UUID] = {}
        waived_owner_events = list(
            session.execute(
                select(SessionCommandEvent).where(
                    SessionCommandEvent.event_type == "waived",
                    SessionCommandEvent.actor_class == "owner",
                )
            ).scalars().all()
        )
        for ev in waived_owner_events:
            details = ev.details
            if not isinstance(details, dict) or details.get("zero_lease") is not True:
                continue
            cmd = session.get(SessionCommand, ev.command_id)
            if cmd is None:
                violations.append(
                    f"Zero-lease waived event {ev.id} references missing command {ev.command_id}."
                )
                continue
            if cmd.lease_id is not None:
                violations.append(
                    f"Zero-lease waived event {ev.id} references command {cmd.id} with non-NULL lease_id {cmd.lease_id}."
                )
            if cmd.status != "waived":
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} is in status {cmd.status!r} (expected 'waived')."
                )
            if cmd.resolved_at is None or cmd.completed_at is not None:
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} has invalid resolved_at/completed_at."
                )
            elif coerce_utc(cmd.resolved_at) != coerce_utc(ev.occurred_at):
                violations.append(
                    f"Zero-lease waived event {ev.id} occurred_at does not match command {cmd.id} resolved_at."
                )

            ent = session.get(EntertainmentSession, cmd.entertainment_session_id)
            dev = session.get(EnforcementDevice, cmd.device_id)
            if ent is None:
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} references missing session {cmd.entertainment_session_id}."
                )
            elif ent.device_id is None:
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} references session {ent.id} with NULL device_id."
                )
            elif ent.device_id != cmd.device_id:
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} device_id != session device_id."
                )
            if dev is None:
                violations.append(
                    f"Zero-lease waived event {ev.id} command {cmd.id} references missing device {cmd.device_id}."
                )

            raw_target = details.get("target_action")
            if raw_target not in ("pause", "stop"):
                violations.append(
                    f"Zero-lease waived event {ev.id} has missing or invalid target_action {raw_target!r}."
                )
            elif raw_target != cmd.command_type:
                violations.append(
                    f"Zero-lease waived event {ev.id} target_action {raw_target!r} != command_type {cmd.command_type!r}."
                )
            if ent is not None:
                if cmd.command_type == "stop" and ent.status != "completed":
                    violations.append(
                        f"Zero-lease stop waived event {ev.id} session {ent.id} status is {ent.status!r} (expected 'completed')."
                    )
                elif cmd.command_type == "pause" and ent.status not in (
                    "paused",
                    "active",
                    "completed",
                ):
                    violations.append(
                        f"Zero-lease pause waived event {ev.id} session {ent.id} has invalid status {ent.status!r}."
                    )

            raw_key = details.get("idempotency_key")
            if not isinstance(raw_key, str) or not (1 <= len(raw_key.strip()) <= 64):
                violations.append(
                    f"Zero-lease waived event {ev.id} has missing or invalid idempotency_key."
                )
            else:
                if raw_key in seen_zero_lease_keys:
                    violations.append(
                        f"Duplicate zero-lease waiver idempotency_key {raw_key!r} across events {seen_zero_lease_keys[raw_key]} and {ev.id}."
                    )
                else:
                    seen_zero_lease_keys[raw_key] = ev.id
                if raw_key in seen_audit_keys:
                    violations.append(
                        f"Zero-lease waiver event {ev.id} idempotency_key {raw_key!r} collides with LeaseRecoveryAudit."
                    )

            raw_note = details.get("review_note")
            if not isinstance(raw_note, str) or not (1 <= len(raw_note.strip()) <= 1000):
                violations.append(
                    f"Zero-lease waived event {ev.id} has missing or invalid review_note."
                )
            raw_actor = details.get("actor_reference")
            if not isinstance(raw_actor, str) or not (1 <= len(raw_actor.strip()) <= 120):
                violations.append(
                    f"Zero-lease waived event {ev.id} has missing or invalid actor_reference."
                )

        # 13. Permanent recovery_waive_permanent key-claim linkage integrity.
        permanent_claims = list(
            session.execute(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.operation == OP_RECOVERY_WAIVE_PERMANENT
                )
            ).scalars().all()
        )
        claimed_audit_ids: dict[UUID, UUID] = {}
        claimed_event_ids: dict[UUID, UUID] = {}
        for claim in permanent_claims:
            if (
                not isinstance(claim.request_hash, str)
                or _SHA256_LOWER_HEX_RE.fullmatch(claim.request_hash) is None
            ):
                violations.append(
                    f"Permanent waiver claim {claim.id} has malformed request_hash {claim.request_hash!r} (expected 64 lowercase hex chars)."
                )
            if (
                not isinstance(claim.idempotency_key, str)
                or claim.idempotency_key != claim.idempotency_key.strip()
                or not (1 <= len(claim.idempotency_key) <= idempotency_service.IDEMPOTENCY_KEY_MAX_LENGTH)
            ):
                violations.append(
                    f"Permanent waiver claim {claim.id} has malformed idempotency_key {claim.idempotency_key!r}."
                )
            if claim.response_status != 200:
                violations.append(
                    f"Permanent waiver claim {claim.id} has response_status {claim.response_status!r} (expected 200)."
                )
            if coerce_utc(claim.expires_at) != PERMANENT_IDEMPOTENCY_EXPIRES_AT:
                violations.append(
                    f"Permanent waiver claim {claim.id} has non-permanent expires_at {claim.expires_at!r}."
                )
            try:
                claim_meta = json.loads(claim.response_body)
            except (TypeError, ValueError):
                violations.append(
                    f"Permanent waiver claim {claim.id} has invalid JSON response_body."
                )
                continue
            if not isinstance(claim_meta, dict):
                violations.append(
                    f"Permanent waiver claim {claim.id} response_body is not a JSON object."
                )
                continue
            claim_path = claim_meta.get("path")
            if claim_path == "lease":
                try:
                    audit_id = parse_uuidv4(claim_meta.get("audit_id"), field_name="audit_id")
                except ValueError:
                    violations.append(
                        f"Permanent lease waiver claim {claim.id} has missing or invalid audit_id."
                    )
                    continue
                if audit_id in claimed_audit_ids:
                    violations.append(
                        f"Duplicate permanent waiver claims reference LeaseRecoveryAudit {audit_id}."
                    )
                else:
                    claimed_audit_ids[audit_id] = claim.id
                audit = session.get(LeaseRecoveryAudit, audit_id)
                if audit is None:
                    violations.append(
                        f"Permanent lease waiver claim {claim.id} references missing LeaseRecoveryAudit {audit_id}."
                    )
                else:
                    if audit.idempotency_key != claim.idempotency_key:
                        violations.append(
                            f"Permanent lease waiver claim {claim.id} key {claim.idempotency_key!r} != audit key {audit.idempotency_key!r}."
                        )
                    if audit.action != "owner_waiver":
                        violations.append(
                            f"Permanent lease waiver claim {claim.id} references non-owner_waiver audit {audit.id} ({audit.action!r})."
                        )
            elif claim_path == "zero_lease":
                try:
                    claim_cmd_id = parse_uuidv4(claim_meta.get("command_id"), field_name="command_id")
                    event_id = parse_uuidv4(claim_meta.get("event_id"), field_name="event_id")
                except ValueError:
                    violations.append(
                        f"Permanent zero-lease waiver claim {claim.id} has missing or invalid command_id/event_id."
                    )
                    continue
                if event_id in claimed_event_ids:
                    violations.append(
                        f"Duplicate permanent waiver claims reference SessionCommandEvent {event_id}."
                    )
                else:
                    claimed_event_ids[event_id] = claim.id
                ev = session.get(SessionCommandEvent, event_id)
                if ev is None:
                    violations.append(
                        f"Permanent zero-lease waiver claim {claim.id} references missing SessionCommandEvent {event_id}."
                    )
                else:
                    if ev.event_type != "waived" or ev.actor_class != "owner":
                        violations.append(
                            f"Permanent zero-lease waiver claim {claim.id} references event {ev.id} with type={ev.event_type!r}, actor_class={ev.actor_class!r}."
                        )
                    if ev.command_id != claim_cmd_id:
                        violations.append(
                            f"Permanent zero-lease waiver claim {claim.id} command_id {claim_cmd_id} != event command_id {ev.command_id}."
                        )
                    ev_details = ev.details
                    if (
                        not isinstance(ev_details, dict)
                        or ev_details.get("zero_lease") is not True
                        or ev_details.get("idempotency_key") != claim.idempotency_key
                    ):
                        violations.append(
                            f"Permanent zero-lease waiver claim {claim.id} key/metadata mismatch with event {ev.id}."
                        )
            else:
                violations.append(
                    f"Permanent waiver claim {claim.id} has unknown path {claim_path!r}."
                )

    if violations:
        raise EntertainmentRecoveryIntegrityError("; ".join(violations))
