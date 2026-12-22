"""Entertainment policy startup initialization and read-only active lookup."""

import logging
from uuid import UUID

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import InternalError
from app.database.session import immediate_transaction
from app.models.policy import EntertainmentPolicy

logger = logging.getLogger(__name__)

DEFAULT_MAX_EXTENSION_SECONDS = 900
DEFAULT_MAX_OUTSTANDING_DEBT_SECONDS = 3_600
DEFAULT_MAX_LEASE_SECONDS = 30


class EntertainmentPolicyInitializationError(RuntimeError):
    """Raised when entertainment policy state prevents safe application startup."""


def _count_entertainment_policies(session: Session) -> int:
    count = session.execute(
        select(func.count()).select_from(EntertainmentPolicy)
    ).scalar_one()
    return int(count)


def _list_active_entertainment_policies(session: Session) -> list[EntertainmentPolicy]:
    stmt = select(EntertainmentPolicy).where(EntertainmentPolicy.is_active.is_(True))
    return list(session.execute(stmt).scalars().all())


def _create_entertainment_policy(
    session: Session, policy: EntertainmentPolicy
) -> EntertainmentPolicy:
    session.add(policy)
    session.flush()
    return policy


def initialize_default_entertainment_policy(engine: Engine) -> UUID:
    """Ensure the entertainment_policies table has an active policy on startup.

    Executes atomically inside BEGIN IMMEDIATE:
    - Empty table: seeds the approved default active policy (900 / 3600 / 30).
    - Existing history with exactly one active policy: preserves it unchanged.
    - Existing history with zero active policies: fails startup clearly.
    - Multiple active policies: fails startup clearly.
    """
    with immediate_transaction(engine) as session:
        total_policies = _count_entertainment_policies(session)
        active_policies = _list_active_entertainment_policies(session)

        if len(active_policies) > 1:
            raise EntertainmentPolicyInitializationError(
                f"Corrupted entertainment_policies state: found {len(active_policies)} "
                "active policies; expected exactly one."
            )

        if len(active_policies) == 1:
            return active_policies[0].id

        if total_policies > 0:
            raise EntertainmentPolicyInitializationError(
                f"Cannot initialize default entertainment policy: found {total_policies} "
                "historical entertainment_policies row(s) with no active policy."
            )

        default_policy = EntertainmentPolicy(
            max_extension_seconds=DEFAULT_MAX_EXTENSION_SECONDS,
            max_outstanding_debt_seconds=DEFAULT_MAX_OUTSTANDING_DEBT_SECONDS,
            max_lease_seconds=DEFAULT_MAX_LEASE_SECONDS,
            is_active=True,
        )
        created = _create_entertainment_policy(session, default_policy)
        return created.id


def get_active_entertainment_policy_or_error(session: Session) -> EntertainmentPolicy:
    """Return the single active EntertainmentPolicy or log and raise InternalError."""
    active_policies = _list_active_entertainment_policies(session)
    if len(active_policies) == 0:
        logger.error(
            "Entertainment policy integrity error: no active entertainment policy exists."
        )
        raise InternalError("Active entertainment policy is missing.")
    if len(active_policies) > 1:
        logger.error(
            "Entertainment policy integrity error: found %d active entertainment policies.",
            len(active_policies),
        )
        raise InternalError("Multiple active entertainment policies exist.")
    return active_policies[0]
