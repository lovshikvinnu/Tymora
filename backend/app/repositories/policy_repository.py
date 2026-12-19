"""Repository queries for RewardPolicy persistence."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.policy import RewardPolicy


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
