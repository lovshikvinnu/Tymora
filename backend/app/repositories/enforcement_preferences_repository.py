"""SQLAlchemy repository for singleton enforcement preferences (Stage 3.4 PR D)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enforcement import EnforcementPreferences

SINGLETON_PREFERENCES_ID = 1


def get_preferences(session: Session) -> EnforcementPreferences | None:
    """Return the singleton enforcement_preferences row (id=1) or None."""
    stmt = select(EnforcementPreferences).where(
        EnforcementPreferences.id == SINGLETON_PREFERENCES_ID
    )
    return session.execute(stmt).scalar_one_or_none()
