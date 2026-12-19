"""Reward policy startup initialization, read-only retrieval, and atomic versioning."""

from datetime import datetime
import logging
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import InternalError, ValidationError
from app.core.time import ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.focus import FocusSessionPolicyAudit
from app.models.policy import RewardPolicy
from app.repositories import policy_repository
from app.schemas.policy import PolicyResponse

logger = logging.getLogger(__name__)

DEFAULT_EARN_RATIO_NUMERATOR = 2
DEFAULT_EARN_RATIO_DENOMINATOR = 1
DEFAULT_MAX_BALANCE_SECONDS = 10_800
DEFAULT_CREDIT_EXPIRY_SECONDS = 172_800
DEFAULT_MIN_EARNING_INTERVAL_SECONDS = 60

POLICY_REASSIGNMENT_REASON = "policy_updated_immediate_application"


class PolicyInitializationError(RuntimeError):
    """Raised when reward policy state prevents safe application startup."""


def _validate_policy_int(
    value: object,
    *,
    field_name: str,
    minimum: int,
    maximum: int = POSTGRES_INT32_MAX,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field_name} must be an integer (booleans are not allowed)."
        )
    if value < minimum:
        raise ValidationError(f"{field_name} must be >= {minimum}.")
    if value > maximum:
        raise ValidationError(f"{field_name} must be <= {maximum}.")
    return value


def _validate_policy_values(
    *,
    earn_ratio_numerator: int,
    earn_ratio_denominator: int,
    max_balance_seconds: int,
    credit_expiry_seconds: int,
    min_earning_interval_seconds: int,
) -> None:
    _validate_policy_int(
        earn_ratio_numerator, field_name="earn_ratio_numerator", minimum=1
    )
    _validate_policy_int(
        earn_ratio_denominator, field_name="earn_ratio_denominator", minimum=1
    )
    _validate_policy_int(
        max_balance_seconds, field_name="max_balance_seconds", minimum=60
    )
    _validate_policy_int(
        credit_expiry_seconds, field_name="credit_expiry_seconds", minimum=60
    )
    _validate_policy_int(
        min_earning_interval_seconds,
        field_name="min_earning_interval_seconds",
        minimum=1,
    )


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


def get_active_policy_or_error(session: Session) -> RewardPolicy:
    """Return the single active RewardPolicy or log and raise InternalError."""
    active_policies = policy_repository.list_active_policies(session)
    if len(active_policies) == 0:
        logger.error("Reward policy integrity error: no active reward policy exists.")
        raise InternalError("Active reward policy is missing.")
    if len(active_policies) > 1:
        logger.error(
            "Reward policy integrity error: found %d active reward policies.",
            len(active_policies),
        )
        raise InternalError("Multiple active reward policies exist.")
    return active_policies[0]


def get_active_policy_summary(session: Session) -> PolicyResponse:
    """Return strictly read-only active reward policy response."""
    active_policy = get_active_policy_or_error(session)
    return PolicyResponse.model_validate(active_policy)


def update_active_policy(
    engine: Engine,
    *,
    earn_ratio_numerator: int,
    earn_ratio_denominator: int,
    max_balance_seconds: int,
    credit_expiry_seconds: int,
    min_earning_interval_seconds: int,
    now_utc: datetime | None = None,
) -> PolicyResponse:
    """Atomically replace the active reward policy and reassign non-terminal focus sessions.

    Pre-validates all inputs prior to opening BEGIN IMMEDIATE. Identical policy
    submissions return the existing active policy with zero database writes.
    """
    _validate_policy_values(
        earn_ratio_numerator=earn_ratio_numerator,
        earn_ratio_denominator=earn_ratio_denominator,
        max_balance_seconds=max_balance_seconds,
        credit_expiry_seconds=credit_expiry_seconds,
        min_earning_interval_seconds=min_earning_interval_seconds,
    )
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    with immediate_transaction(engine) as session:
        current_policy = get_active_policy_or_error(session)

        if (
            current_policy.earn_ratio_numerator == earn_ratio_numerator
            and current_policy.earn_ratio_denominator == earn_ratio_denominator
            and current_policy.max_balance_seconds == max_balance_seconds
            and current_policy.credit_expiry_seconds == credit_expiry_seconds
            and current_policy.min_earning_interval_seconds == min_earning_interval_seconds
        ):
            return PolicyResponse.model_validate(current_policy)

        policy_repository.deactivate_policy(session, current_policy)

        new_policy = RewardPolicy(
            earn_ratio_numerator=earn_ratio_numerator,
            earn_ratio_denominator=earn_ratio_denominator,
            max_balance_seconds=max_balance_seconds,
            credit_expiry_seconds=credit_expiry_seconds,
            min_earning_interval_seconds=min_earning_interval_seconds,
            is_active=True,
            created_at=resolved_now,
        )
        policy_repository.create_policy(session, new_policy)

        non_terminal_sessions = policy_repository.list_non_terminal_focus_sessions(session)
        for focus_session in non_terminal_sessions:
            previous_policy_id = focus_session.policy_id
            if previous_policy_id == new_policy.id:
                continue

            next_seq = (
                policy_repository.get_latest_policy_audit_sequence(session, focus_session.id) + 1
            )
            focus_session.policy_id = new_policy.id
            focus_session.updated_at = resolved_now

            audit = FocusSessionPolicyAudit(
                focus_session_id=focus_session.id,
                sequence_number=next_seq,
                previous_policy_id=previous_policy_id,
                new_policy_id=new_policy.id,
                reason=POLICY_REASSIGNMENT_REASON,
                reassigned_at=resolved_now,
                created_at=resolved_now,
            )
            policy_repository.create_policy_reassignment_audit(session, audit)

        return PolicyResponse.model_validate(new_policy)
