"""Repository operations for entertainment sessions, segments, leases, and command summaries.

All functions flush only; services own BEGIN IMMEDIATE transaction boundaries.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.enforcement import SessionCommand, SessionCommandEvent
from app.models.entertainment import (
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
)

OPEN_ENTERTAINMENT_STATUSES = ("active", "paused")
UNRESOLVED_COMMAND_STATUSES = ("pending", "acknowledged", "recovery_required")


def get_session_by_id(
    session: Session, entertainment_session_id: UUID
) -> EntertainmentSession | None:
    return session.get(EntertainmentSession, entertainment_session_id)


def get_session_detail_by_id(
    session: Session, entertainment_session_id: UUID
) -> EntertainmentSession | None:
    stmt = (
        select(EntertainmentSession)
        .where(EntertainmentSession.id == entertainment_session_id)
        .options(
            selectinload(EntertainmentSession.segments),
            selectinload(EntertainmentSession.leases),
        )
        .execution_options(populate_existing=True)
    )
    return session.execute(stmt).scalars().one_or_none()


def get_current_open_session(session: Session) -> EntertainmentSession | None:
    stmt = (
        select(EntertainmentSession)
        .where(EntertainmentSession.status.in_(OPEN_ENTERTAINMENT_STATUSES))
        .options(
            selectinload(EntertainmentSession.segments),
            selectinload(EntertainmentSession.leases),
        )
        .order_by(EntertainmentSession.started_at.desc(), EntertainmentSession.id.desc())
        .limit(1)
    )
    return session.execute(stmt).scalars().one_or_none()


def list_sessions(
    session: Session,
    *,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[EntertainmentSession]:
    """List entertainment sessions ordered newest first with deterministic ID tie-break."""
    stmt = select(EntertainmentSession)
    if status is not None:
        stmt = stmt.where(EntertainmentSession.status == status)
    stmt = (
        stmt.order_by(EntertainmentSession.started_at.desc(), EntertainmentSession.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.execute(stmt).scalars().all())


def count_sessions(
    session: Session,
    *,
    status: str | None = None,
) -> int:
    stmt = select(func.count(EntertainmentSession.id))
    if status is not None:
        stmt = stmt.where(EntertainmentSession.status == status)
    return int(session.execute(stmt).scalar_one())


def create_session(
    session: Session, entertainment_session: EntertainmentSession
) -> EntertainmentSession:
    session.add(entertainment_session)
    session.flush()
    return entertainment_session


def create_segment(
    session: Session, segment: EntertainmentSessionSegment
) -> EntertainmentSessionSegment:
    session.add(segment)
    session.flush()
    return segment


def list_open_segments(
    session: Session, entertainment_session_id: UUID
) -> list[EntertainmentSessionSegment]:
    stmt = (
        select(EntertainmentSessionSegment)
        .where(
            EntertainmentSessionSegment.entertainment_session_id == entertainment_session_id,
            EntertainmentSessionSegment.ended_at.is_(None),
        )
        .order_by(EntertainmentSessionSegment.segment_index.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_max_segment_index(session: Session, entertainment_session_id: UUID) -> int:
    stmt = select(func.max(EntertainmentSessionSegment.segment_index)).where(
        EntertainmentSessionSegment.entertainment_session_id == entertainment_session_id
    )
    val = session.execute(stmt).scalar_one_or_none()
    return int(val) if val is not None else 0


def get_unresolved_command_for_session(
    session: Session, entertainment_session_id: UUID
) -> SessionCommand | None:
    stmt = (
        select(SessionCommand)
        .where(
            SessionCommand.entertainment_session_id == entertainment_session_id,
            SessionCommand.status.in_(UNRESOLVED_COMMAND_STATUSES),
        )
        .order_by(SessionCommand.sequence_number.desc())
        .limit(1)
    )
    return session.execute(stmt).scalars().one_or_none()


def list_commands_for_session(
    session: Session, entertainment_session_id: UUID
) -> list[SessionCommand]:
    stmt = (
        select(SessionCommand)
        .where(SessionCommand.entertainment_session_id == entertainment_session_id)
        .order_by(SessionCommand.sequence_number.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_leases_for_session(
    session: Session, entertainment_session_id: UUID
) -> list[EntertainmentSessionLease]:
    stmt = (
        select(EntertainmentSessionLease)
        .where(EntertainmentSessionLease.entertainment_session_id == entertainment_session_id)
        .order_by(EntertainmentSessionLease.sequence_number.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_max_lease_sequence_number(
    session: Session, entertainment_session_id: UUID
) -> int:
    stmt = select(func.max(EntertainmentSessionLease.sequence_number)).where(
        EntertainmentSessionLease.entertainment_session_id == entertainment_session_id
    )
    val = session.execute(stmt).scalar_one_or_none()
    return int(val) if val is not None else 0


def get_unresolved_command_for_lease(
    session: Session, lease_id: UUID
) -> SessionCommand | None:
    stmt = (
        select(SessionCommand)
        .where(
            SessionCommand.lease_id == lease_id,
            SessionCommand.status.in_(UNRESOLVED_COMMAND_STATUSES),
        )
        .order_by(SessionCommand.sequence_number.desc())
        .limit(1)
    )
    return session.execute(stmt).scalars().one_or_none()


def create_command(session: Session, command: SessionCommand) -> SessionCommand:
    session.add(command)
    session.flush()
    return command


def get_command_by_id(session: Session, command_id: UUID) -> SessionCommand | None:
    return session.get(SessionCommand, command_id)


def get_command_by_session_and_idempotency_key(
    session: Session, entertainment_session_id: UUID, idempotency_key: str
) -> SessionCommand | None:
    stmt = select(SessionCommand).where(
        SessionCommand.entertainment_session_id == entertainment_session_id,
        SessionCommand.idempotency_key == idempotency_key,
    )
    return session.execute(stmt).scalars().one_or_none()


def get_max_command_sequence_number(
    session: Session, entertainment_session_id: UUID
) -> int:
    stmt = select(func.max(SessionCommand.sequence_number)).where(
        SessionCommand.entertainment_session_id == entertainment_session_id
    )
    val = session.execute(stmt).scalar_one_or_none()
    return int(val) if val is not None else 0


def get_next_unresolved_command_for_device(
    session: Session, device_id: UUID
) -> SessionCommand | None:
    """Return the oldest eligible unresolved command bound to device_id (read-only)."""
    stmt = (
        select(SessionCommand)
        .where(
            SessionCommand.device_id == device_id,
            SessionCommand.status.in_(UNRESOLVED_COMMAND_STATUSES),
        )
        .order_by(
            SessionCommand.created_at.asc(),
            SessionCommand.sequence_number.asc(),
            SessionCommand.id.asc(),
        )
        .limit(1)
    )
    return session.execute(stmt).scalars().one_or_none()


def create_command_event(
    session: Session, event: SessionCommandEvent
) -> SessionCommandEvent:
    session.add(event)
    session.flush()
    return event


def get_max_command_event_sequence(session: Session, command_id: UUID) -> int:
    stmt = select(func.max(SessionCommandEvent.event_sequence)).where(
        SessionCommandEvent.command_id == command_id
    )
    val = session.execute(stmt).scalar_one_or_none()
    return int(val) if val is not None else 0


def list_command_events(
    session: Session, command_id: UUID
) -> list[SessionCommandEvent]:
    stmt = (
        select(SessionCommandEvent)
        .where(SessionCommandEvent.command_id == command_id)
        .order_by(SessionCommandEvent.event_sequence.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_closed_segments(
    session: Session, entertainment_session_id: UUID
) -> list[EntertainmentSessionSegment]:
    stmt = (
        select(EntertainmentSessionSegment)
        .where(
            EntertainmentSessionSegment.entertainment_session_id == entertainment_session_id,
            EntertainmentSessionSegment.ended_at.is_not(None),
        )
        .order_by(EntertainmentSessionSegment.segment_index.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_overdue_pending_command_ids(
    session: Session, *, created_cutoff: datetime, limit: int = 50
) -> list[UUID]:
    stmt = (
        select(SessionCommand.id)
        .where(
            SessionCommand.status == "pending",
            SessionCommand.created_at <= created_cutoff,
        )
        .order_by(SessionCommand.created_at.asc(), SessionCommand.id.asc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars().all())


def list_overdue_acknowledged_command_ids(
    session: Session, *, acknowledged_cutoff: datetime, limit: int = 50
) -> list[UUID]:
    stmt = (
        select(SessionCommand.id)
        .where(
            SessionCommand.status == "acknowledged",
            SessionCommand.acknowledged_at.is_not(None),
            SessionCommand.acknowledged_at <= acknowledged_cutoff,
        )
        .order_by(SessionCommand.acknowledged_at.asc(), SessionCommand.id.asc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars().all())


def list_overdue_active_lease_ids(
    session: Session, *, expires_cutoff: datetime, limit: int = 50
) -> list[UUID]:
    stmt = (
        select(EntertainmentSessionLease.id)
        .where(
            EntertainmentSessionLease.status == "active",
            EntertainmentSessionLease.expires_at <= expires_cutoff,
        )
        .order_by(EntertainmentSessionLease.expires_at.asc(), EntertainmentSessionLease.id.asc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars().all())


def find_waived_event_by_idempotency_key(
    session: Session, idempotency_key: str
) -> SessionCommandEvent | None:
    """Locate a zero-lease owner waiver event by its recorded idempotency_key."""
    stmt = (
        select(SessionCommandEvent)
        .where(
            SessionCommandEvent.event_type == "waived",
            SessionCommandEvent.actor_class == "owner",
        )
        .order_by(SessionCommandEvent.occurred_at.desc(), SessionCommandEvent.id.desc())
    )
    for event in session.execute(stmt).scalars().all():
        details = event.details
        if isinstance(details, dict) and details.get("idempotency_key") == idempotency_key:
            return event
    return None
