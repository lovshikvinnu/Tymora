"""Repository queries for RewardPolicy and policy reassignment audit persistence."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.focus import FocusSession, FocusSessionPolicyAudit
from app.models.policy import RewardPolicy


def get_policy_by_id(session: Session, policy_id: UUID) -> RewardPolicy | None:
    """Return a RewardPolicy row by primary key if it exists."""
    return session.get(RewardPolicy, policy_id)


def count_policies(session: Session) -> int:
    """Return the total number of rows in reward_policies."""
    count = session.execute(select(func.count()).select_from(RewardPolicy)).scalar_one()
    return int(count)


def list_active_policies(session: Session) -> list[RewardPolicy]:
    """Return all currently active reward policy rows."""
    stmt = select(RewardPolicy).where(RewardPolicy.is_active.is_(True))
    return list(session.execute(stmt).scalars().all())


def get_active_policy(session: Session) -> RewardPolicy | None:
    """Return the single active reward policy if one exists."""
    stmt = select(RewardPolicy).where(RewardPolicy.is_active.is_(True))
    return session.execute(stmt).scalars().one_or_none()


def create_policy(session: Session, policy: RewardPolicy) -> RewardPolicy:
    """Persist a new RewardPolicy row inside the caller's active transaction."""
    session.add(policy)
    session.flush()
    return policy


def deactivate_policy(session: Session, policy: RewardPolicy) -> RewardPolicy:
    """Mark an existing RewardPolicy row inactive and flush without committing."""
    policy.is_active = False
    session.flush()
    return policy


def list_non_terminal_focus_sessions(session: Session) -> list[FocusSession]:
    """Return all non-terminal focus sessions ordered deterministically."""
    stmt = (
        select(FocusSession)
        .where(FocusSession.status.in_(("active", "paused", "needs_review")))
        .order_by(FocusSession.created_at.asc(), FocusSession.id.asc())
    )
    return list(session.execute(stmt).scalars().all())


def get_latest_policy_audit_sequence(session: Session, focus_session_id: UUID) -> int:
    """Return the highest assigned policy-audit sequence_number for a focus session (0 if none)."""
    stmt = select(
        func.coalesce(func.max(FocusSessionPolicyAudit.sequence_number), 0)
    ).where(FocusSessionPolicyAudit.focus_session_id == focus_session_id)
    return int(session.execute(stmt).scalar_one())


def create_policy_reassignment_audit(
    session: Session, audit: FocusSessionPolicyAudit
) -> FocusSessionPolicyAudit:
    """Insert and flush a FocusSessionPolicyAudit row inside the caller's transaction."""
    session.add(audit)
    session.flush()
    return audit


def list_policy_reassignment_audits(
    session: Session, focus_session_id: UUID
) -> list[FocusSessionPolicyAudit]:
    """Return policy reassignment audits for a focus session in guaranteed chronological order."""
    stmt = (
        select(FocusSessionPolicyAudit)
        .where(FocusSessionPolicyAudit.focus_session_id == focus_session_id)
        .order_by(FocusSessionPolicyAudit.sequence_number.asc())
    )
    return list(session.execute(stmt).scalars().all())
