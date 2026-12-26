"""Stage 3.3 PR F (T6) durable Pause/Stop commands service.

Scope strictly bounded to T6:
- Owner Pause/Stop command creation with permanent per-session idempotency,
  Pause-to-Stop supersession, and synchronous clean already-paused Stop (HTTP 200).
- Strictly read-only at-least-once agent command polling (GET /api/v1/agent/commands/next).
- Idempotent agent command acknowledgement (POST /api/v1/agent/commands/{command_id}/ack).
- Single-transaction atomic agent completion (POST /api/v1/agent/commands/{command_id}/complete)
  settling the exact bound lease (if any), closing the open segment using accepted usage only,
  releasing unused extension authorization on Stop, preserving it on Pause, and finalizing
  command + session together in ONE BEGIN IMMEDIATE transaction.

PR G (owner recovery waiver & periodic background deadline reconciler) is NOT implemented here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    InternalError,
    NotFoundError,
    ValidationError,
)
from app.core.ids import new_uuid, parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.enforcement import EnforcementDevice, SessionCommand, SessionCommandEvent
from app.models.entertainment import EntertainmentSession, EntertainmentSessionLease
from app.repositories import (
    debt_repository,
    enforcement_repository,
    entertainment_repository,
    wallet_repository,
)
from app.schemas.agent_leases import LeaseSettlementResponse
from app.schemas.commands import (
    AgentCommandAckResponse,
    AgentCommandCompleteRequest,
    AgentCommandCompleteResponse,
    AgentCommandPayload,
    AgentNextCommandResponse,
    OwnerCommandResponse,
)
from app.services import debt_service, idempotency_service, wallet_service

COMMAND_ACK_DEADLINE_SECONDS = 10
COMMAND_COMPLETION_DEADLINE_SECONDS = 30
COMMAND_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 5.0)

OP_SESSION_COMMAND_REQUEST = "session_command_request"
OP_AGENT_COMMAND_COMPLETE = "agent_command_complete"

CommandType = Literal["pause", "stop"]


def _resolve_now(now_utc: datetime | None = None) -> datetime:
    return ensure_utc(now_utc) if now_utc is not None else ensure_utc(utc_now())


def _parse_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def compute_command_request_hash(
    *, session_id: UUID, command_type: CommandType
) -> str:
    """Compute canonical SHA-256 request hash over session ID and intent only."""
    return idempotency_service.compute_request_hash(
        operation="session_command",
        target_resource_id=session_id,
        payload={
            "command_type": command_type,
            "entertainment_session_id": str(session_id),
        },
    )


def _append_event(
    session: Session,
    *,
    command_id: UUID,
    event_type: str,
    actor_class: str,
    occurred_at: datetime,
    details: dict | None = None,
) -> SessionCommandEvent:
    next_seq = entertainment_repository.get_max_command_event_sequence(session, command_id) + 1
    event = SessionCommandEvent(
        id=new_uuid(),
        command_id=command_id,
        event_sequence=next_seq,
        event_type=event_type,
        occurred_at=occurred_at,
        actor_class=actor_class,
        details=details,
    )
    return entertainment_repository.create_command_event(session, event)


def _close_open_segments_with_accepted_usage(
    session: Session,
    *,
    ent_session: EntertainmentSession,
    resolved_now: datetime,
) -> tuple[UUID | None, int | None]:
    """Close any open segment using accepted usage accumulated in that segment only.

    Never estimates duration from wall-clock elapsed time.
    """
    open_segments = entertainment_repository.list_open_segments(session, ent_session.id)
    if not open_segments:
        return None, None
    if len(open_segments) > 1:
        raise InternalError(
            "Corrupted entertainment session state: multiple open segments exist.",
            details={"session_id": str(ent_session.id)},
        )

    closed_segments = entertainment_repository.list_closed_segments(session, ent_session.id)
    closed_sum = sum(seg.duration_seconds or 0 for seg in closed_segments)
    accepted_in_segment = ent_session.total_active_seconds - closed_sum
    if accepted_in_segment < 0:
        raise InternalError(
            "Accepted segment usage invariant violated: closed segments exceed session total.",
            details={
                "session_id": str(ent_session.id),
                "total_active_seconds": ent_session.total_active_seconds,
                "closed_segments_sum": closed_sum,
            },
        )

    seg = open_segments[0]
    seg.ended_at = resolved_now
    seg.duration_seconds = accepted_in_segment
    session.flush()
    return seg.id, accepted_in_segment


def _release_unused_extension_if_active(
    session: Session, *, entertainment_session_id: UUID
) -> tuple[UUID | None, int | None]:
    """Release unused active extension authorization on Stop inside the caller's tx."""
    ext_auth = debt_repository.get_active_extension_authorization_for_session(
        session, entertainment_session_id
    )
    if ext_auth is None:
        return None, None
    released = debt_service.release_extension_authorization_in_tx(
        session, authorization_id=ext_auth.id
    )
    return released.authorization_id, released.released_seconds


def _build_owner_command_response(
    cmd: SessionCommand,
    *,
    session_status: str,
    replayed: bool,
) -> OwnerCommandResponse:
    created_at = coerce_utc(cmd.created_at)
    return OwnerCommandResponse(
        command_id=cmd.id,
        command_type=cmd.command_type,  # type: ignore[arg-type]
        command_status=cmd.status,  # type: ignore[arg-type]
        session_id=cmd.entertainment_session_id,
        session_status=session_status,  # type: ignore[arg-type]
        device_id=cmd.device_id,
        lease_id=cmd.lease_id,
        sequence_number=cmd.sequence_number,
        ack_deadline_at=created_at + timedelta(seconds=COMMAND_ACK_DEADLINE_SECONDS),
        transition_pending=cmd.status in entertainment_repository.UNRESOLVED_COMMAND_STATUSES,
        replayed=replayed,
    )


def _assert_command_cross_row_binding(
    *,
    ent_session: EntertainmentSession,
    command: SessionCommand,
    lease: EntertainmentSessionLease | None,
) -> None:
    """Enforce cross-row binding inside BEGIN IMMEDIATE (T1 has entity-existence FKs only)."""
    if ent_session.device_id != command.device_id:
        raise InternalError(
            "Session/command device binding mismatch.",
            details={
                "session_id": str(ent_session.id),
                "command_id": str(command.id),
            },
        )
    if lease is not None:
        if lease.entertainment_session_id != command.entertainment_session_id:
            raise InternalError(
                "Command/lease session binding mismatch.",
                details={
                    "command_id": str(command.id),
                    "lease_id": str(lease.id),
                },
            )
        if lease.device_id != command.device_id:
            raise InternalError(
                "Command/lease device binding mismatch.",
                details={
                    "command_id": str(command.id),
                    "lease_id": str(lease.id),
                },
            )


# ---------------------------------------------------------------------------
# Owner Pause / Stop command creation & synchronous clean paused Stop
# ---------------------------------------------------------------------------

def request_session_command(
    engine: Engine,
    *,
    session_id: UUID | str,
    command_type: CommandType,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> tuple[OwnerCommandResponse, int]:
    """Create a durable Pause/Stop command (HTTP 202) or finalize a paused Stop (HTTP 200)."""
    parsed_session_id = _parse_uuid(session_id, field_name="session_id")
    if command_type not in ("pause", "stop"):
        raise ValidationError("command_type must be 'pause' or 'stop'.")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)
    request_hash = compute_command_request_hash(
        session_id=parsed_session_id, command_type=command_type
    )

    with immediate_transaction(engine) as tx:
        ent_session = entertainment_repository.get_session_by_id(tx, parsed_session_id)
        if ent_session is None:
            raise NotFoundError(
                code="ENTERTAINMENT_SESSION_NOT_FOUND",
                message="Entertainment session was not found.",
            )

        # 1. Permanent per-session replay from session_commands (survives 7d cache pruning).
        existing_cmd = entertainment_repository.get_command_by_session_and_idempotency_key(
            tx, parsed_session_id, normalized_key
        )
        if existing_cmd is not None:
            if existing_cmd.request_hash != request_hash:
                raise ConflictError(
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    message="Idempotency-Key was already used for a different command intent.",
                    details={
                        "session_id": str(parsed_session_id),
                        "idempotency_key": normalized_key,
                    },
                )
            # Replaying an original Pause key after supersession returns status='superseded'
            # and never recreates the command.
            return (
                _build_owner_command_response(
                    existing_cmd,
                    session_status=ent_session.status,
                    replayed=True,
                ),
                202,
            )

        # 2. Check idempotency_records cache for cross-session key conflicts and clean paused Stop replay.
        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_SESSION_COMMAND_REQUEST,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            replayed_resp = OwnerCommandResponse.model_validate_json(cached.body).model_copy(
                update={"replayed": True}
            )
            return replayed_resp, cached.status_code

        # 3. Validate session state.
        if ent_session.status == "completed":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Entertainment session is already completed.",
                details={"session_id": str(ent_session.id)},
            )

        if ent_session.status == "paused":
            if command_type == "pause":
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Entertainment session is already paused.",
                    details={"session_id": str(ent_session.id)},
                )

            # Clean already-paused Stop: refuse if unresolved command or lease exists.
            unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
                tx, ent_session.id
            )
            if unresolved_cmd is not None:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Cannot stop paused session while a command remains unresolved.",
                    details={
                        "existing_command_id": str(unresolved_cmd.id),
                        "existing_command_type": unresolved_cmd.command_type,
                        "existing_command_status": unresolved_cmd.status,
                    },
                )
            unsettled_lease = wallet_repository.get_unsettled_lease_for_session(
                tx, ent_session.id
            )
            if unsettled_lease is not None:
                raise ConflictError(
                    code="LEASE_UNRECONCILED",
                    message="Cannot stop paused session while an entertainment lease remains unresolved.",
                    details={"existing_lease_id": str(unsettled_lease.id)},
                )

            _close_open_segments_with_accepted_usage(
                tx, ent_session=ent_session, resolved_now=resolved_now
            )
            _release_unused_extension_if_active(
                tx, entertainment_session_id=ent_session.id
            )
            ent_session.status = "completed"
            ent_session.ended_at = resolved_now
            ent_session.updated_at = resolved_now
            tx.flush()

            sync_resp = OwnerCommandResponse(
                command_id=None,
                command_type="stop",
                command_status=None,
                session_id=ent_session.id,
                session_status="completed",
                device_id=ent_session.device_id,
                lease_id=None,
                sequence_number=None,
                ack_deadline_at=None,
                transition_pending=False,
                replayed=False,
            )
            idempotency_service.store_cached_response(
                tx,
                operation=OP_SESSION_COMMAND_REQUEST,
                idempotency_key=normalized_key,
                request_hash=request_hash,
                response_status=200,
                response_body=sync_resp.model_dump_json(),
                now_utc=resolved_now,
            )
            return sync_resp, 200

        # 4. Active session: require bound device and validate optional unsettled lease binding.
        if ent_session.device_id is None:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Active entertainment session has no bound device; owner recovery required.",
                details={"session_id": str(ent_session.id)},
            )
        device = enforcement_repository.get_device_by_id(tx, ent_session.device_id)
        if device is None:
            raise NotFoundError(
                code="DEVICE_NOT_FOUND",
                message="Bound enforcement device was not found.",
            )
        if device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Cannot create a new Pause or Stop command for a revoked device.",
                details={
                    "device_id": str(device.id),
                    "revoke_reason": device.revoke_reason,
                },
            )

        unsettled_lease = wallet_repository.get_unsettled_lease_for_session(
            tx, ent_session.id
        )
        if unsettled_lease is not None:
            if unsettled_lease.device_id != ent_session.device_id:
                raise InternalError(
                    "Active session/lease device binding mismatch.",
                    details={
                        "session_id": str(ent_session.id),
                        "lease_id": str(unsettled_lease.id),
                    },
                )
        bound_lease_id: UUID | None = unsettled_lease.id if unsettled_lease is not None else None

        # 5. Enforce single-unresolved-command invariant + Pause-to-Stop supersession.
        unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
            tx, ent_session.id
        )
        superseded_command_id: UUID | None = None
        if unresolved_cmd is not None:
            if command_type == "stop" and unresolved_cmd.command_type == "pause":
                if (
                    unresolved_cmd.lease_id is not None
                    and bound_lease_id is not None
                    and unresolved_cmd.lease_id != bound_lease_id
                ):
                    raise InternalError(
                        "Unresolved Pause command lease_id does not match current unsettled lease.",
                        details={
                            "command_id": str(unresolved_cmd.id),
                            "command_lease_id": str(unresolved_cmd.lease_id),
                            "unsettled_lease_id": str(bound_lease_id),
                        },
                    )
                if bound_lease_id is None and unresolved_cmd.lease_id is not None:
                    bound_lease_id = unresolved_cmd.lease_id

                # Transition old Pause -> superseded and flush BEFORE inserting new Stop
                # so partial unique index uq_session_commands_single_unresolved holds.
                unresolved_cmd.status = "superseded"
                unresolved_cmd.resolved_at = resolved_now
                superseded_command_id = unresolved_cmd.id
                tx.flush()
            else:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message=(
                        f"Entertainment session already has an unresolved {unresolved_cmd.command_type!r} command."
                    ),
                    details={
                        "existing_command_id": str(unresolved_cmd.id),
                        "existing_command_type": unresolved_cmd.command_type,
                        "existing_command_status": unresolved_cmd.status,
                    },
                )

        # 6. Allocate next sequence number and persist durable pending command.
        next_seq = entertainment_repository.get_max_command_sequence_number(tx, ent_session.id) + 1
        cmd = SessionCommand(
            id=new_uuid(),
            entertainment_session_id=ent_session.id,
            device_id=ent_session.device_id,
            lease_id=bound_lease_id,
            sequence_number=next_seq,
            command_type=command_type,
            status="pending",
            idempotency_key=normalized_key,
            request_hash=request_hash,
            created_at=resolved_now,
            acknowledged_at=None,
            completed_at=None,
            resolved_at=None,
            failure_code=None,
        )
        entertainment_repository.create_command(tx, cmd)

        if superseded_command_id is not None:
            _append_event(
                tx,
                command_id=superseded_command_id,
                event_type="superseded",
                actor_class="owner",
                occurred_at=resolved_now,
                details={"superseded_by_command_id": str(cmd.id)},
            )

        _append_event(
            tx,
            command_id=cmd.id,
            event_type="created",
            actor_class="owner",
            occurred_at=resolved_now,
            details={
                "command_type": command_type,
                "lease_id": str(bound_lease_id) if bound_lease_id is not None else None,
                "supersedes_command_id": (
                    str(superseded_command_id) if superseded_command_id is not None else None
                ),
            },
        )

        # Keep EntertainmentSession.status == 'active' while command is unresolved (ADR-010!).
        resp = _build_owner_command_response(
            cmd, session_status=ent_session.status, replayed=False
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_SESSION_COMMAND_REQUEST,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=202,
            response_body=resp.model_dump_json(),
            now_utc=resolved_now,
        )
        return resp, 202


# ---------------------------------------------------------------------------
# Agent command polling (strictly read-only, at-least-once)
# ---------------------------------------------------------------------------

def get_next_command_for_device(
    session_factory: sessionmaker[Session],
    *,
    device_id: UUID | str,
    now_utc: datetime | None = None,
) -> AgentNextCommandResponse:
    """Strictly read-only at-least-once poll for the device's current unresolved command."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    resolved_now = _resolve_now(now_utc)

    with session_factory() as session:
        device = enforcement_repository.get_device_by_id(session, parsed_device_id)
        if device is None or device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Device credential has been revoked.",
            )
        cmd = entertainment_repository.get_next_unresolved_command_for_device(
            session, parsed_device_id
        )
        if cmd is None:
            return AgentNextCommandResponse(command=None, server_time=resolved_now)

        lease_authorized_seconds: int | None = None
        lease_entitlement_type: Literal["wallet", "extension"] | None = None
        if cmd.lease_id is not None:
            lease = wallet_repository.get_lease_by_id(session, cmd.lease_id)
            if lease is not None:
                lease_authorized_seconds = lease.authorized_seconds
                lease_entitlement_type = lease.entitlement_type  # type: ignore[assignment]

        created_at = coerce_utc(cmd.created_at)
        ack_at = coerce_utc(cmd.acknowledged_at) if cmd.acknowledged_at is not None else None
        return AgentNextCommandResponse(
            command=AgentCommandPayload(
                command_id=cmd.id,
                entertainment_session_id=cmd.entertainment_session_id,
                device_id=cmd.device_id,
                lease_id=cmd.lease_id,
                sequence_number=cmd.sequence_number,
                command_type=cmd.command_type,  # type: ignore[arg-type]
                status=cmd.status,  # type: ignore[arg-type]
                created_at=created_at,
                acknowledged_at=ack_at,
                ack_deadline_at=created_at + timedelta(seconds=COMMAND_ACK_DEADLINE_SECONDS),
                completion_deadline_at=(
                    ack_at + timedelta(seconds=COMMAND_COMPLETION_DEADLINE_SECONDS)
                    if ack_at is not None
                    else None
                ),
                retry_backoff_seconds=list(COMMAND_RETRY_BACKOFF_SECONDS),
                lease_authorized_seconds=lease_authorized_seconds,
                lease_entitlement_type=lease_entitlement_type,
            ),
            server_time=resolved_now,
        )


# ---------------------------------------------------------------------------
# Agent command acknowledgement (idempotent)
# ---------------------------------------------------------------------------

def acknowledge_command(
    engine: Engine,
    *,
    device_id: UUID | str,
    command_id: UUID | str,
    body_device_id: UUID | None = None,
    now_utc: datetime | None = None,
) -> AgentCommandAckResponse:
    """Idempotently acknowledge an exact pending command bound to the authenticated device."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    parsed_command_id = _parse_uuid(command_id, field_name="command_id")
    if body_device_id is not None and body_device_id != parsed_device_id:
        raise ForbiddenError(
            code="DEVICE_MISMATCH",
            message="Request body device_id does not match authenticated device.",
        )
    resolved_now = _resolve_now(now_utc)

    with immediate_transaction(engine) as tx:
        device = enforcement_repository.get_device_by_id(tx, parsed_device_id)
        if device is None or device.status != "active":
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Device credential has been revoked.",
            )
        cmd = entertainment_repository.get_command_by_id(tx, parsed_command_id)
        if cmd is None:
            raise NotFoundError(
                code="COMMAND_NOT_FOUND",
                message="Session command was not found.",
            )
        if cmd.device_id != parsed_device_id:
            raise ForbiddenError(
                code="DEVICE_MISMATCH",
                message="Command is not bound to the authenticated device.",
            )
        ent_session = entertainment_repository.get_session_by_id(tx, cmd.entertainment_session_id)
        if ent_session is None:
            raise InternalError("Command references missing entertainment session.")
        _assert_command_cross_row_binding(ent_session=ent_session, command=cmd, lease=None)

        if cmd.status == "acknowledged":
            ack_at = coerce_utc(cmd.acknowledged_at)  # type: ignore[arg-type]
            return AgentCommandAckResponse(
                command_id=cmd.id,
                entertainment_session_id=cmd.entertainment_session_id,
                device_id=cmd.device_id,
                command_type=cmd.command_type,  # type: ignore[arg-type]
                command_status="acknowledged",
                acknowledged_at=ack_at,
                completion_deadline_at=ack_at + timedelta(seconds=COMMAND_COMPLETION_DEADLINE_SECONDS),
                replayed=True,
            )

        if cmd.status != "pending":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot acknowledge command in status {cmd.status!r}.",
                details={"command_id": str(cmd.id), "status": cmd.status},
            )

        cmd.status = "acknowledged"
        cmd.acknowledged_at = resolved_now
        tx.flush()
        _append_event(
            tx,
            command_id=cmd.id,
            event_type="acknowledged",
            actor_class="agent",
            occurred_at=resolved_now,
        )
        return AgentCommandAckResponse(
            command_id=cmd.id,
            entertainment_session_id=cmd.entertainment_session_id,
            device_id=cmd.device_id,
            command_type=cmd.command_type,  # type: ignore[arg-type]
            command_status="acknowledged",
            acknowledged_at=resolved_now,
            completion_deadline_at=resolved_now + timedelta(seconds=COMMAND_COMPLETION_DEADLINE_SECONDS),
            replayed=False,
        )


# ---------------------------------------------------------------------------
# Agent atomic command completion (single BEGIN IMMEDIATE transaction)
# ---------------------------------------------------------------------------

def _assert_revocation_policy_for_completion(
    *,
    device: EnforcementDevice,
    command: SessionCommand,
    lease: EntertainmentSessionLease | None,
) -> None:
    """Enforce frozen decommission vs compromise revocation rules."""
    if device.status == "active":
        return
    if device.revoke_reason != "decommission" or device.revoked_at is None:
        raise ForbiddenError(
            code="DEVICE_REVOKED",
            message="Device credential has been revoked.",
        )
    revoked_at = coerce_utc(device.revoked_at)
    if coerce_utc(command.created_at) > revoked_at:
        raise ForbiddenError(
            code="DEVICE_REVOKED",
            message="Post-revocation commands cannot be completed by a decommissioned device.",
        )
    if lease is not None and coerce_utc(lease.issued_at) > revoked_at:
        raise ForbiddenError(
            code="DEVICE_REVOKED",
            message="Post-revocation leases cannot be settled by a decommissioned device.",
        )


def complete_command(
    engine: Engine,
    *,
    device_id: UUID | str,
    command_id: UUID | str,
    request: AgentCommandCompleteRequest,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> AgentCommandCompleteResponse:
    """Atomically settle bound lease (if any), close segment, release auth on Stop, and finalize."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    parsed_command_id = _parse_uuid(command_id, field_name="command_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)

    if request.command_id != parsed_command_id:
        raise ValidationError("Request body command_id must match URL command_id.")
    if request.device_id != parsed_device_id:
        raise ForbiddenError(
            code="DEVICE_MISMATCH",
            message="Request body device_id does not match authenticated device.",
        )

    request_hash = idempotency_service.compute_request_hash(
        operation=OP_AGENT_COMMAND_COMPLETE,
        target_resource_id=parsed_command_id,
        payload=request.model_dump(mode="json"),
    )

    with immediate_transaction(engine) as tx:
        device = enforcement_repository.get_device_by_id(tx, parsed_device_id)
        if device is None:
            raise ForbiddenError(
                code="DEVICE_REVOKED",
                message="Device is not recognized.",
            )
        cmd = entertainment_repository.get_command_by_id(tx, parsed_command_id)
        if cmd is None:
            raise NotFoundError(
                code="COMMAND_NOT_FOUND",
                message="Session command was not found.",
            )
        if cmd.device_id != parsed_device_id:
            raise ForbiddenError(
                code="DEVICE_MISMATCH",
                message="Command is not bound to the authenticated device.",
            )
        ent_session = entertainment_repository.get_session_by_id(tx, cmd.entertainment_session_id)
        if ent_session is None:
            raise InternalError("Command references missing entertainment session.")

        lease: EntertainmentSessionLease | None = None
        if cmd.lease_id is not None:
            lease = wallet_repository.get_lease_by_id(tx, cmd.lease_id)
            if lease is None:
                raise InternalError("Command references missing entertainment lease.")

        _assert_command_cross_row_binding(ent_session=ent_session, command=cmd, lease=lease)
        _assert_revocation_policy_for_completion(device=device, command=cmd, lease=lease)

        # Idempotent replay for identical completion retries (including decommission retries).
        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_AGENT_COMMAND_COMPLETE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            replayed_resp = AgentCommandCompleteResponse.model_validate_json(cached.body)
            updated_settlement = (
                replayed_resp.settlement.model_copy(update={"replayed": True})
                if replayed_resp.settlement is not None
                else None
            )
            return replayed_resp.model_copy(
                update={"replayed": True, "settlement": updated_settlement}
            )

        if cmd.status == "completed":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Command has already been completed with a different request.",
                details={"command_id": str(cmd.id)},
            )
        if cmd.status == "waived":
            raise ConflictError(
                code="LEASE_ALREADY_RESOLVED",
                message="Command has already been resolved by owner waiver.",
                details={"command_id": str(cmd.id)},
            )
        if cmd.status not in entertainment_repository.UNRESOLVED_COMMAND_STATUSES:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot complete command in status {cmd.status!r}.",
                details={"command_id": str(cmd.id), "status": cmd.status},
            )

        # Validate exact final_report <-> command.lease_id binding.
        final_report = request.final_report
        if cmd.lease_id is None:
            if final_report is not None:
                raise ValidationError(
                    "final_report must be null when command has no bound lease."
                )
        else:
            assert lease is not None
            if final_report is None:
                raise ValidationError(
                    "final_report is required when command has a bound lease."
                )
            if final_report.lease_id != cmd.lease_id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="final_report.lease_id does not match command's bound lease_id.",
                    details={
                        "expected_lease_id": str(cmd.lease_id),
                        "provided_lease_id": str(final_report.lease_id),
                    },
                )
            if final_report.entertainment_session_id != cmd.entertainment_session_id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="final_report.entertainment_session_id does not match command session.",
                )
            if final_report.sequence_number != lease.sequence_number:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="final_report.sequence_number does not match bound lease sequence.",
                )
            if final_report.entitlement_type != lease.entitlement_type:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="final_report.entitlement_type does not match bound lease entitlement.",
                )
            if lease.status not in ("active", "unsettled_missing"):
                raise ConflictError(
                    code="LEASE_ALREADY_RESOLVED",
                    message=f"Bound lease is already resolved (status={lease.status!r}).",
                    details={"lease_id": str(lease.id)},
                )
            if resolved_now < coerce_utc(lease.issued_at):
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Cannot settle a lease before its server issuance timestamp.",
                )
            if final_report.reported_active_seconds > lease.authorized_seconds:
                raise ValidationError(
                    "reported_active_seconds cannot exceed bound lease authorized_seconds.",
                    details={
                        "reported_active_seconds": final_report.reported_active_seconds,
                        "authorized_seconds": lease.authorized_seconds,
                    },
                )

        # Implicit acknowledgement if valid completion arrived before a separate ack.
        if cmd.acknowledged_at is None:
            cmd.acknowledged_at = resolved_now

        _append_event(
            tx,
            command_id=cmd.id,
            event_type="completion_received",
            actor_class="agent",
            occurred_at=resolved_now,
            details={
                "lease_id": str(cmd.lease_id) if cmd.lease_id is not None else None,
                "reported_active_seconds": (
                    final_report.reported_active_seconds if final_report is not None else None
                ),
            },
        )

        # Settle exact bound lease (if any) using authoritative wallet/debt primitives.
        settlement_resp: LeaseSettlementResponse | None = None
        if lease is not None and final_report is not None:
            if final_report.entitlement_type == "wallet":
                w_res = wallet_service.settle_lease_reservation_in_tx(
                    tx,
                    lease_id=lease.id,
                    reported_active_seconds=final_report.reported_active_seconds,
                    idempotency_key=normalized_key,
                    now_utc=resolved_now,
                )
                if not w_res.replayed:
                    ent_session.total_active_seconds += w_res.reported_active_seconds
                    if w_res.reported_active_seconds > 0:
                        ent_session.credits_deducted_seconds = (
                            ent_session.credits_deducted_seconds or 0
                        ) + w_res.reported_active_seconds
                    tx.flush()
                settlement_resp = LeaseSettlementResponse(
                    lease_id=w_res.lease_id,
                    report_id=w_res.report_id,
                    entertainment_session_id=w_res.entertainment_session_id,
                    entitlement_type="wallet",
                    reported_active_seconds=w_res.reported_active_seconds,
                    released_seconds=w_res.released_seconds,
                    settlement_outcome=w_res.settlement_outcome,
                    wallet_transaction_id=w_res.transaction_id,
                    debt_lot_id=None,
                    authorization_status=None,
                    authorization_consumed_seconds=None,
                    remaining_exposure_seconds=None,
                    outstanding_debt_seconds=None,
                    available_balance_seconds=w_res.available_balance_seconds,
                    reserved_balance_seconds=w_res.reserved_balance_seconds,
                    session_total_active_seconds=ent_session.total_active_seconds,
                    session_credits_deducted_seconds=ent_session.credits_deducted_seconds,
                    replayed=w_res.replayed,
                )
            else:
                d_res = debt_service.settle_extension_lease_report_in_tx(
                    tx,
                    lease_id=lease.id,
                    reported_active_seconds=final_report.reported_active_seconds,
                    idempotency_key=normalized_key,
                )
                if not d_res.replayed:
                    ent_session.total_active_seconds += d_res.reported_active_seconds
                    tx.flush()
                settlement_resp = LeaseSettlementResponse(
                    lease_id=d_res.lease_id,
                    report_id=d_res.report_id,
                    entertainment_session_id=d_res.entertainment_session_id,
                    entitlement_type="extension",
                    reported_active_seconds=d_res.reported_active_seconds,
                    released_seconds=0,
                    settlement_outcome=d_res.settlement_outcome,
                    wallet_transaction_id=None,
                    debt_lot_id=d_res.debt_lot_id,
                    authorization_status=d_res.authorization_status,
                    authorization_consumed_seconds=d_res.authorization_consumed_seconds,
                    remaining_exposure_seconds=d_res.remaining_exposure_seconds,
                    outstanding_debt_seconds=d_res.outstanding_debt_seconds,
                    available_balance_seconds=wallet_repository.sum_available_balance(
                        tx, now_utc=resolved_now
                    ),
                    reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
                        tx
                    ),
                    session_total_active_seconds=ent_session.total_active_seconds,
                    session_credits_deducted_seconds=ent_session.credits_deducted_seconds,
                    replayed=d_res.replayed,
                )

        # Close open segment using accepted usage ONLY.
        closed_seg_id, closed_seg_duration = _close_open_segments_with_accepted_usage(
            tx, ent_session=ent_session, resolved_now=resolved_now
        )

        # Finalize session state: Pause preserves extension auth; Stop releases it.
        released_auth_id: UUID | None = None
        released_ext_seconds: int | None = None
        if cmd.command_type == "pause":
            ent_session.status = "paused"
            ent_session.paused_at = resolved_now
            ent_session.updated_at = resolved_now
        else:
            released_auth_id, released_ext_seconds = _release_unused_extension_if_active(
                tx, entertainment_session_id=ent_session.id
            )
            ent_session.status = "completed"
            ent_session.ended_at = resolved_now
            ent_session.updated_at = resolved_now

        # Finalize command row atomically in the same transaction.
        cmd.status = "completed"
        cmd.completed_at = resolved_now
        cmd.resolved_at = resolved_now
        tx.flush()

        # Reconcile pending/expired temporary exclusions at this safe boundary (active devices only).
        if device.status == "active":
            from app.services import target_exclusion_service

            target_exclusion_service.reconcile_device_exclusions_in_tx(
                tx,
                device=device,
                now_utc=resolved_now,
            )

        resp = AgentCommandCompleteResponse(
            command_id=cmd.id,
            command_type=cmd.command_type,  # type: ignore[arg-type]
            command_status="completed",
            entertainment_session_id=ent_session.id,
            session_status=ent_session.status,  # type: ignore[arg-type]
            device_id=cmd.device_id,
            lease_id=cmd.lease_id,
            acknowledged_at=coerce_utc(cmd.acknowledged_at),
            completed_at=resolved_now,
            resolved_at=resolved_now,
            closed_segment_id=closed_seg_id,
            closed_segment_duration_seconds=closed_seg_duration,
            session_total_active_seconds=ent_session.total_active_seconds,
            session_credits_deducted_seconds=ent_session.credits_deducted_seconds,
            released_extension_authorization_id=released_auth_id,
            released_extension_seconds=released_ext_seconds,
            settlement=settlement_resp,
            replayed=False,
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_AGENT_COMMAND_COMPLETE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=resp.model_dump_json(),
            now_utc=resolved_now,
        )
        return resp
