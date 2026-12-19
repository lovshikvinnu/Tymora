"""Reward policy startup initialization and domain rules."""

from uuid import UUID

from sqlalchemy import Engine

from app.database.session import immediate_transaction
from app.models.policy import RewardPolicy
from app.repositories import policy_repository

DEFAULT_EARN_RATIO_NUMERATOR = 2
DEFAULT_EARN_RATIO_DENOMINATOR = 1
DEFAULT_MAX_BALANCE_SECONDS = 10_800
DEFAULT_CREDIT_EXPIRY_SECONDS = 172_800
DEFAULT_MIN_EARNING_INTERVAL_SECONDS = 60


class PolicyInitializationError(RuntimeError):
    """Raised when reward policy state prevents safe application startup."""


def initialize_default_policy(engine: Engine) -> UUID:
    """Ensure the reward_policies table has an active policy on startup.

    Executes atomically inside BEGIN IMMEDIATE:
    - Empty table: seeds the approved v0.1 default active policy.
    - Existing history with exactly one active policy: preserves it unchanged.
    - Existing history with zero active policies: fails startup clearly.
    - Multiple active policies: fails startup clearly.
    """
    with immediate_transaction(engine) as session:
        total_policies = policy_repository.count_policies(session)
        active_policies = policy_repository.list_active_policies(session)

        if len(active_policies) > 1:
            raise PolicyInitializationError(
                f"Corrupted reward_policies state: found {len(active_policies)} active policies; "
                "expected exactly one."
            )

        if len(active_policies) == 1:
            return active_policies[0].id

        if total_policies > 0:
            raise PolicyInitializationError(
                f"Cannot initialize default reward policy: found {total_policies} historical "
                "reward_policies row(s) with no active policy."
            )

        default_policy = RewardPolicy(
            earn_ratio_numerator=DEFAULT_EARN_RATIO_NUMERATOR,
            earn_ratio_denominator=DEFAULT_EARN_RATIO_DENOMINATOR,
            max_balance_seconds=DEFAULT_MAX_BALANCE_SECONDS,
            credit_expiry_seconds=DEFAULT_CREDIT_EXPIRY_SECONDS,
            min_earning_interval_seconds=DEFAULT_MIN_EARNING_INTERVAL_SECONDS,
            is_active=True,
        )
        created = policy_repository.create_policy(session, default_policy)
        return created.id
