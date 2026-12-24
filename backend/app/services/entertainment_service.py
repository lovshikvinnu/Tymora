"""Stage 3.3 PR D (T4) entertainment session creation, read-only queries, and resume service.

Scope strictly bounded to T4:
- POST /api/v1/entertainment-sessions (no lease issuance; PR E owns leases).
- GET /api/v1/entertainment-sessions, /current, /{session_id} (strictly read-only).
- POST /api/v1/entertainment-sessions/{session_id}/resume (D1 atomic binding + ADR-010).

Pause/Stop commands (PR F), lease engine (PR E), and recovery/reconciler (PR G) are
NOT implemented here.
"""

from __future__ import annotations

from datetime import datetime
import json
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    ConflictError,
    InternalError,
    NotFoundError,
    ValidationError,
)
from app.core.ids import new_uuid, parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, to_utc_iso, utc_now
from app.database.session import immediate_transaction
from app.models.entertainment import EntertainmentSession, EntertainmentSessionSegment
from app.repositories import (
    debt_repository,
    enforcement_repository,
    entertainment_repository,
    focus_repository,
    wallet_repository,
)
from app.schemas.entertainment import (
    CurrentEntertainmentSessionResponse,
    EntertainmentLeaseSummaryResponse,
    EntertainmentSegmentResponse,
    EntertainmentSessionDetailResponse,
    EntertainmentSessionListResponse,
    EntertainmentSessionSummaryResponse,
    SessionCommandSummaryResponse,
)
from app.services import idempotency_service

_VALID_SESSION_STATUSES = frozenset({"active", "paused", "completed"})
_START_OPERATION = "entertainment_start"


def _parse_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _assert_no_active_focus(session: Session) -> None:
    """Enforce ADR-010: active focus prevents starting or resuming entertainment."""
    if focus_repository.list_active_sessions(session):
        raise ConflictError(
            code="CONFLICTING_ACTIVE_SESSION",
            message="Cannot start or resume entertainment while a focus session is active.",
        )


def _to_summary(ent: EntertainmentSession) -> EntertainmentSessionSummaryResponse:
    return EntertainmentSessionSummaryResponse(
        id=ent.id,
        device_id=ent.device_id,
        activity_label=ent.activity_label,
        notes=ent.notes,
        status=ent.status,  # type: ignore[arg-type]
        started_at=coerce_utc(ent.started_at),
        paused_at=coerce_utc(ent.paused_at) if ent.paused_at is not None else None,
        ended_at=coerce_utc(ent.ended_at) if ent.ended_at is not None else None,
        total_active_seconds=ent.total_active_seconds,
        credits_deducted_seconds=ent.credits_deducted_seconds,
        overdraft_seconds=ent.overdraft_seconds,
        created_at=coerce_utc(ent.created_at),
        updated_at=coerce_utc(ent.updated_at),
    )


def _build_detail_response(
    session: Session, ent: EntertainmentSession
) -> EntertainmentSessionDetailResponse:
    commands = entertainment_repository.list_commands_for_session(session, ent.id)
    unresolved = [
        cmd
        for cmd in commands
        if cmd.status in entertainment_repository.UNRESOLVED_COMMAND_STATUSES
    ]
    active_cmd = (
        SessionCommandSummaryResponse(
            id=unresolved[-1].id,
            device_id=unresolved[-1].device_id,
            lease_id=unresolved[-1].lease_id,
            sequence_number=unresolved[-1].sequence_number,
            command_type=unresolved[-1].command_type,  # type: ignore[arg-type]
            status=unresolved[-1].status,  # type: ignore[arg-type]
            created_at=coerce_utc(unresolved[-1].created_at),
            acknowledged_at=(
                coerce_utc(unresolved[-1].acknowledged_at)
                if unresolved[-1].acknowledged_at is not None
                else None
            ),
            completed_at=(
                coerce_utc(unresolved[-1].completed_at)
                if unresolved[-1].completed_at is not None
                else None
            ),
            resolved_at=(
                coerce_utc(unresolved[-1].resolved_at)
                if unresolved[-1].resolved_at is not None
                else None
            ),
            failure_code=unresolved[-1].failure_code,
        )
        if unresolved
        else None
    )
    command_summaries = [
        SessionCommandSummaryResponse(
            id=cmd.id,
            device_id=cmd.device_id,
            lease_id=cmd.lease_id,
            sequence_number=cmd.sequence_number,
            command_type=cmd.command_type,  # type: ignore[arg-type]
            status=cmd.status,  # type: ignore[arg-type]
            created_at=coerce_utc(cmd.created_at),
            acknowledged_at=(
                coerce_utc(cmd.acknowledged_at) if cmd.acknowledged_at is not None else None
            ),
            completed_at=coerce_utc(cmd.completed_at) if cmd.completed_at is not None else None,
            resolved_at=coerce_utc(cmd.resolved_at) if cmd.resolved_at is not None else None,
            failure_code=cmd.failure_code,
        )
        for cmd in commands
    ]
    segments = [
        EntertainmentSegmentResponse(
            id=seg.id,
            segment_index=seg.segment_index,
            started_at=coerce_utc(seg.started_at),
            ended_at=coerce_utc(seg.ended_at) if seg.ended_at is not None else None,
            duration_seconds=seg.duration_seconds,
        )
        for seg in sorted(ent.segments, key=lambda s: s.segment_index)
    ]
    leases = [
        EntertainmentLeaseSummaryResponse(
            id=lease.id,
            device_id=lease.device_id,
            sequence_number=lease.sequence_number,
            entitlement_type=lease.entitlement_type,  # type: ignore[arg-type]
            authorized_seconds=lease.authorized_seconds,
            status=lease.status,  # type: ignore[arg-type]
            issued_at=coerce_utc(lease.issued_at),
            expires_at=coerce_utc(lease.expires_at),
        )
        for lease in sorted(ent.leases, key=lambda l: l.sequence_number)
    ]
    return EntertainmentSessionDetailResponse(
        id=ent.id,
        device_id=ent.device_id,
        activity_label=ent.activity_label,
        notes=ent.notes,
        status=ent.status,  # type: ignore[arg-type]
        started_at=coerce_utc(ent.started_at),
        paused_at=coerce_utc(ent.paused_at) if ent.paused_at is not None else None,
        ended_at=coerce_utc(ent.ended_at) if ent.ended_at is not None else None,
        total_active_seconds=ent.total_active_seconds,
        credits_deducted_seconds=ent.credits_deducted_seconds,
        overdraft_seconds=ent.overdraft_seconds,
        created_at=coerce_utc(ent.created_at),
        updated_at=coerce_utc(ent.updated_at),
        segments=segments,
        leases=leases,
        active_command=active_cmd,
        commands=command_summaries,
        transition_pending=active_cmd is not None,
    )


def start_entertainment_session(
    engine: Engine,
    *,
    device_id: UUID | str,
    activity_label: str,
    notes: str | None = None,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[EntertainmentSessionDetailResponse, bool]:
    """Start a new entertainment session bound to one active enrolled device.

    Checks ADR-010 mutual exclusion, device active status, single open entertainment
    session, and positive spendable wallet balance atomically inside BEGIN IMMEDIATE.
    Does NOT issue a lease (PR E owns initial lease issuance).
    """
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    if not isinstance(activity_label, str):
        raise ValidationError("activity_label must be a string.")
    trimmed_label = activity_label.strip()
    if not (1 <= len(trimmed_label) <= 80):
        raise ValidationError("activity_label must be 1 to 80 characters after trimming.")
    normalized_notes: str | None = None
    if notes is not None:
        trimmed_notes = notes.strip()
        if len(trimmed_notes) > 2000:
            raise ValidationError("notes must not exceed 2000 characters.")
        normalized_notes = trimmed_notes or None

    normalized_key = (
        idempotency_service.validate_idempotency_key(idempotency_key)
        if idempotency_key is not None and idempotency_key.strip()
        else None
    )
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    request_hash = (
        idempotency_service.compute_request_hash(
            operation=_START_OPERATION,
            payload={
                "device_id": str(parsed_device_id),
                "activity_label": trimmed_label,
                "notes": normalized_notes,
            },
        )
        if normalized_key is not None
        else None
    )

    try:
        with immediate_transaction(engine) as session:
            if normalized_key is not None and request_hash is not None:
                cached = idempotency_service.lookup_cached_response(
                    session,
                    operation=_START_OPERATION,
                    idempotency_key=normalized_key,
                    request_hash=request_hash,
                    now_utc=resolved_now,
                )
                if cached is not None:
                    return (
                        EntertainmentSessionDetailResponse.model_validate_json(cached.body),
                        True,
                    )

            device = enforcement_repository.get_device_by_id(session, parsed_device_id)
            if device is None:
                raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
            if device.status != "active":
                raise ConflictError(
                    code="DEVICE_REVOKED",
                    message="Cannot start an entertainment session on a revoked device.",
                )

            _assert_no_active_focus(session)

            existing_open = entertainment_repository.get_current_open_session(session)
            if existing_open is not None:
                raise ConflictError(
                    code="ACTIVE_ENTERTAINMENT_SESSION_EXISTS",
                    message="An open entertainment session already exists.",
                )

            available_seconds = wallet_repository.sum_available_balance(
                session, now_utc=resolved_now
            )
            if available_seconds <= 0:
                raise ConflictError(
                    code="INSUFFICIENT_CREDITS",
                    message="Available unexpired wallet balance is 0s; cannot start entertainment session.",
                    details={"available_seconds": available_seconds},
                )

            ent_id = new_uuid()
            ent = EntertainmentSession(
                id=ent_id,
                device_id=device.id,
                activity_label=trimmed_label,
                notes=normalized_notes,
                status="active",
                started_at=resolved_now,
                paused_at=None,
                ended_at=None,
                total_active_seconds=0,
                credits_deducted_seconds=0,
                overdraft_seconds=0,
                created_at=resolved_now,
                updated_at=resolved_now,
            )
            entertainment_repository.create_session(session, ent)
            entertainment_repository.create_segment(
                session,
                EntertainmentSessionSegment(
                    id=new_uuid(),
                    entertainment_session_id=ent_id,
                    segment_index=1,
                    started_at=resolved_now,
                    ended_at=None,
                    duration_seconds=None,
                    created_at=resolved_now,
                ),
            )
            loaded = entertainment_repository.get_session_detail_by_id(session, ent_id)
            assert loaded is not None
            detail = _build_detail_response(session, loaded)

            if normalized_key is not None and request_hash is not None:
                idempotency_service.store_cached_response(
                    session,
                    operation=_START_OPERATION,
                    idempotency_key=normalized_key,
                    request_hash=request_hash,
                    response_status=201,
                    response_body=detail.model_dump_json(),
                    now_utc=resolved_now,
                )
            return detail, False
    except IntegrityError as exc:
        if "uq_entertainment_sessions_single_open" in str(exc):
            raise ConflictError(
                code="ACTIVE_ENTERTAINMENT_SESSION_EXISTS",
                message="An open entertainment session already exists.",
            ) from exc
        raise


def list_entertainment_sessions(
    session_factory: sessionmaker[Session],
    *,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> EntertainmentSessionListResponse:
    """Strictly read-only paginated listing ordered started_at DESC, id DESC."""
    if status is not None and status not in _VALID_SESSION_STATUSES:
        raise ValidationError(
            f"status must be one of {sorted(_VALID_SESSION_STATUSES)}."
        )
    if limit < 1 or limit > 100 or offset < 0:
        raise ValidationError("limit must be 1..100 and offset must be >= 0.")
    with session_factory() as session:
        rows = entertainment_repository.list_sessions(
            session, status=status, limit=limit, offset=offset
        )
        total = entertainment_repository.count_sessions(session, status=status)
        return EntertainmentSessionListResponse(
            items=[_to_summary(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )


def get_current_entertainment_session(
    session_factory: sessionmaker[Session],
    *,
    now_utc: datetime | None = None,
) -> CurrentEntertainmentSessionResponse:
    """Strictly read-only fetch of the current non-terminal entertainment session."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    with session_factory() as session:
        ent = entertainment_repository.get_current_open_session(session)
        return CurrentEntertainmentSessionResponse(
            session=_build_detail_response(session, ent) if ent is not None else None,
            as_of=resolved_now,
        )


def get_entertainment_session_detail(
    session_factory: sessionmaker[Session],
    *,
    session_id: UUID | str,
) -> EntertainmentSessionDetailResponse:
    """Strictly read-only detail fetch for a single entertainment session."""
    parsed_id = _parse_uuid(session_id, field_name="session_id")
    with session_factory() as session:
        ent = entertainment_repository.get_session_detail_by_id(session, parsed_id)
        if ent is None:
            raise NotFoundError(
                code="ENTERTAINMENT_SESSION_NOT_FOUND",
                message="Entertainment session was not found.",
            )
        return _build_detail_response(session, ent)


def resume_entertainment_session(
    engine: Engine,
    *,
    session_id: UUID | str,
    device_id: UUID | str | None = None,
    now_utc: datetime | None = None,
) -> EntertainmentSessionDetailResponse:
    """Resume a paused entertainment session atomically inside BEGIN IMMEDIATE (D1).

    - Session must be paused with no unresolved lease or command and no active focus (ADR-010).
    - Historical paused sessions with device_id IS NULL REQUIRE an explicit active device_id.
    - Already-bound sessions allow omitting device_id or supplying the exact matching device_id.
    - Supplying a different device_id for an already-bound session returns
      409 INVALID_STATE_TRANSITION.
    - Positive available entitlement (unexpired unreserved wallet credit OR unused active
      extension authorization on this session) is required.
    - Does NOT issue a lease (PR E owns lease issuance).
    """
    parsed_session_id = _parse_uuid(session_id, field_name="session_id")
    parsed_device_id = (
        _parse_uuid(device_id, field_name="device_id") if device_id is not None else None
    )
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    with immediate_transaction(engine) as session:
        ent = entertainment_repository.get_session_detail_by_id(session, parsed_session_id)
        if ent is None:
            raise NotFoundError(
                code="ENTERTAINMENT_SESSION_NOT_FOUND",
                message="Entertainment session was not found.",
            )
        if ent.status != "paused":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot resume entertainment session in status {ent.status!r}.",
            )

        unsettled_lease = wallet_repository.get_unsettled_lease_for_session(session, ent.id)
        if unsettled_lease is not None:
            raise ConflictError(
                code="LEASE_UNRECONCILED",
                message="Cannot resume while an entertainment lease remains unresolved.",
                details={"lease_id": str(unsettled_lease.id)},
            )

        unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
            session, ent.id
        )
        if unresolved_cmd is not None:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Cannot resume while a transition command remains unresolved.",
                details={"command_id": str(unresolved_cmd.id)},
            )

        _assert_no_active_focus(session)

        # D1: legacy NULL-device binding vs exact-match bound session.
        if ent.device_id is None:
            if parsed_device_id is None:
                raise ValidationError(
                    "device_id is required when resuming a historical paused session without a device binding."
                )
            device = enforcement_repository.get_device_by_id(session, parsed_device_id)
            if device is None:
                raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
            if device.status != "active":
                raise ConflictError(
                    code="DEVICE_REVOKED",
                    message="Cannot bind and resume a session using a revoked device.",
                )
            ent.device_id = device.id
        else:
            if parsed_device_id is not None and parsed_device_id != ent.device_id:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message="Cannot resume an already-bound entertainment session on a different device.",
                )
            device = enforcement_repository.get_device_by_id(session, ent.device_id)
            if device is None:
                raise NotFoundError(code="DEVICE_NOT_FOUND", message="Bound device was not found.")
            if device.status != "active":
                raise ConflictError(
                    code="DEVICE_REVOKED",
                    message="Cannot resume an entertainment session whose bound device is revoked.",
                )

        # Positive available entitlement (spendable wallet OR unused active extension auth).
        available_wallet = wallet_repository.sum_available_balance(
            session, now_utc=resolved_now
        )
        ext_auth = debt_repository.get_active_extension_authorization_for_session(
            session, ent.id
        )
        ext_remaining = (
            ext_auth.approved_seconds - ext_auth.consumed_seconds
            if ext_auth is not None
            else 0
        )
        if available_wallet <= 0 and ext_remaining <= 0:
            raise ConflictError(
                code="INSUFFICIENT_CREDITS",
                message="No positive spendable wallet credit or active extension entitlement is available.",
                details={"available_seconds": available_wallet, "extension_remaining_seconds": ext_remaining},
            )

        open_segments = entertainment_repository.list_open_segments(session, ent.id)
        if open_segments:
            raise InternalError(
                "Corrupted entertainment session state: paused session has open segment.",
                details={"session_id": str(ent.id)},
            )

        next_index = entertainment_repository.get_max_segment_index(session, ent.id) + 1
        ent.status = "active"
        ent.paused_at = None
        ent.updated_at = resolved_now
        entertainment_repository.create_segment(
            session,
            EntertainmentSessionSegment(
                id=new_uuid(),
                entertainment_session_id=ent.id,
                segment_index=next_index,
                started_at=resolved_now,
                ended_at=None,
                duration_seconds=None,
                created_at=resolved_now,
            ),
        )
        session.flush()
        loaded = entertainment_repository.get_session_detail_by_id(session, ent.id)
        assert loaded is not None
        return _build_detail_response(session, loaded)
