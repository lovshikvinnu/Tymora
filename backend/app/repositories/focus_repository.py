"""Repository operations for manual focus sessions, segments, and review audits."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.entertainment import EntertainmentSession
from app.models.focus import FocusSession, FocusSessionReviewAudit, FocusSessionSegment

NON_TERMINAL_FOCUS_STATUSES = ("active", "paused", "needs_review")


def get_session_by_id(session: Session, focus_session_id: UUID) -> FocusSession | None:
    """Return a FocusSession row by primary key if it exists."""
    return session.get(FocusSession, focus_session_id)


def get_session_detail_by_id(
    session: Session, focus_session_id: UUID
) -> FocusSession | None:
    """Return a FocusSession with segments, review audits, and policy audits loaded."""
    stmt = (
        select(FocusSession)
        .where(FocusSession.id == focus_session_id)
        .options(
            selectinload(FocusSession.segments),
            selectinload(FocusSession.review_audits),
            selectinload(FocusSession.policy_audits),
        )
        .execution_options(populate_existing=True)
    )
    return session.execute(stmt).scalars().one_or_none()


def list_open_sessions(session: Session) -> list[FocusSession]:
    """List all non-terminal focus sessions ordered deterministically."""
    stmt = (
        select(FocusSession)
        .where(FocusSession.status.in_(NON_TERMINAL_FOCUS_STATUSES))
        .order_by(FocusSession.created_at.asc(), FocusSession.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_active_sessions(session: Session) -> list[FocusSession]:
    """List all active focus sessions ordered deterministically."""
    stmt = (
        select(FocusSession)
        .where(FocusSession.status == "active")
        .order_by(FocusSession.created_at.asc(), FocusSession.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def list_open_segments_for_non_active_sessions(
    session: Session,
) -> list[tuple[FocusSessionSegment, FocusSession]]:
    """Return open segments belonging to sessions whose status is not 'active'."""
    stmt = (
        select(FocusSessionSegment, FocusSession)
        .join(FocusSession, FocusSessionSegment.focus_session_id == FocusSession.id)
        .where(
            FocusSessionSegment.ended_at.is_(None),
            FocusSession.status != "active",
        )
        .order_by(FocusSession.created_at.asc(), FocusSessionSegment.segment_index.asc())
    )
    return list(session.execute(stmt).all())


def list_sessions(
    session: Session,
    *,
    status: str | None = None,
    category: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[FocusSession]:
    """List focus sessions ordered newest first with deterministic ID tie-break."""
    stmt = select(FocusSession)
    if status is not None:
        stmt = stmt.where(FocusSession.status == status)
    if category is not None:
        stmt = stmt.where(FocusSession.category == category)
    stmt = (
        stmt.order_by(FocusSession.started_at.desc(), FocusSession.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(session.execute(stmt).scalars().all())


def count_sessions(
    session: Session,
    *,
    status: str | None = None,
    category: str | None = None,
) -> int:
    """Count focus sessions matching optional filters."""
    stmt = select(func.count(FocusSession.id))
    if status is not None:
        stmt = stmt.where(FocusSession.status == status)
    if category is not None:
        stmt = stmt.where(FocusSession.category == category)
    return int(session.execute(stmt).scalar_one())


def create_session(session: Session, focus_session: FocusSession) -> FocusSession:
    """Insert and flush a FocusSession inside the caller's write transaction."""
    session.add(focus_session)
    session.flush()
    return focus_session


def list_open_segments(
    session: Session, focus_session_id: UUID
) -> list[FocusSessionSegment]:
    """List all open segments for a focus session ordered deterministically."""
    stmt = (
        select(FocusSessionSegment)
        .where(
            FocusSessionSegment.focus_session_id == focus_session_id,
            FocusSessionSegment.ended_at.is_(None),
        )
        .order_by(FocusSessionSegment.segment_index.asc(), FocusSessionSegment.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_max_segment_index(session: Session, focus_session_id: UUID) -> int:
    """Return the highest segment_index for a focus session, or 0 if none exist."""
    stmt = select(func.coalesce(func.max(FocusSessionSegment.segment_index), 0)).where(
        FocusSessionSegment.focus_session_id == focus_session_id
    )
    return int(session.execute(stmt).scalar_one())


def create_segment(
    session: Session, segment: FocusSessionSegment
) -> FocusSessionSegment:
    """Insert and flush a FocusSessionSegment inside the caller's write transaction."""
    session.add(segment)
    session.flush()
    return segment


def create_review_audit(
    session: Session, audit: FocusSessionReviewAudit
) -> FocusSessionReviewAudit:
    """Insert and flush an immutable FocusSessionReviewAudit inside the caller's transaction."""
    session.add(audit)
    session.flush()
    return audit


def get_active_entertainment_session(session: Session) -> EntertainmentSession | None:
    """Return the currently running entertainment session if one exists."""
    stmt = (
        select(EntertainmentSession)
        .where(EntertainmentSession.status == "active")
        .order_by(EntertainmentSession.started_at.asc(), EntertainmentSession.id.asc())
    )
    return session.execute(stmt).scalars().first()
