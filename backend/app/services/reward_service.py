"""Pure, deterministic, ORM-independent focus-to-credit reward calculation engine."""

from dataclasses import dataclass

from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import ValidationError


@dataclass(frozen=True, slots=True)
class RewardPolicyRules:
    """Pure, ORM-independent reward calculation rules."""

    earn_ratio_numerator: int
    earn_ratio_denominator: int
    min_earning_interval_seconds: int  # Minimum cumulative active focus threshold


@dataclass(frozen=True, slots=True)
class RewardCalculationResult:
    """Deterministic output of pure focus-to-credit reward calculation."""

    total_active_seconds: int
    raw_reward_seconds: int
    threshold_met: bool


def _validate_strict_int(
    value: object,
    *,
    field_name: str,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field_name} must be an integer (booleans are not allowed)."
        )
    if value < minimum:
        raise ValidationError(f"{field_name} must be >= {minimum}.")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field_name} must be <= {maximum}.")
    return value


def calculate_reward(
    total_active_seconds: int,
    policy_rules: RewardPolicyRules,
) -> RewardCalculationResult:
    """Compute raw integer reward seconds from active focus duration and policy rules.

    Performs pure integer arithmetic with zero database, SQLAlchemy, or wallet side effects.
    """
    validated_duration = _validate_strict_int(
        total_active_seconds,
        field_name="total_active_seconds",
        minimum=0,
        maximum=None,
    )
    if not isinstance(policy_rules, RewardPolicyRules):
        raise ValidationError("policy_rules must be a RewardPolicyRules instance.")

    numerator = _validate_strict_int(
        policy_rules.earn_ratio_numerator,
        field_name="earn_ratio_numerator",
        minimum=1,
        maximum=POSTGRES_INT32_MAX,
    )
    denominator = _validate_strict_int(
        policy_rules.earn_ratio_denominator,
        field_name="earn_ratio_denominator",
        minimum=1,
        maximum=POSTGRES_INT32_MAX,
    )
    min_threshold = _validate_strict_int(
        policy_rules.min_earning_interval_seconds,
        field_name="min_earning_interval_seconds",
        minimum=1,
        maximum=POSTGRES_INT32_MAX,
    )

    if validated_duration < min_threshold:
        return RewardCalculationResult(
            total_active_seconds=validated_duration,
            raw_reward_seconds=0,
            threshold_met=False,
        )

    raw_reward = (validated_duration * numerator) // denominator
    return RewardCalculationResult(
        total_active_seconds=validated_duration,
        raw_reward_seconds=raw_reward,
        threshold_met=True,
    )
