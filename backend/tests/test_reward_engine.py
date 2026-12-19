"""Pure unit tests for reward_service (zero SQLAlchemy or database dependencies)."""

import ast
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import ValidationError
from app.services import reward_service
from app.services.reward_service import (
    RewardCalculationResult,
    RewardPolicyRules,
    calculate_reward,
)

DEFAULT_RULES = RewardPolicyRules(
    earn_ratio_numerator=2,
    earn_ratio_denominator=1,
    min_earning_interval_seconds=60,
)


class TestRewardCalculationEngine:
    def test_reward_service_has_no_sqlalchemy_or_database_imports(self) -> None:
        source_path = Path(reward_service.__file__)
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        assert not any(
            mod.startswith(("sqlalchemy", "app.database", "app.models", "app.repositories"))
            for mod in imported
        )

    @pytest.mark.parametrize(
        ("active_seconds", "expected_reward", "expected_met"),
        [
            (0, 0, False),
            (1, 0, False),
            (59, 0, False),
            (60, 120, True),
            (90, 180, True),
            (1800, 3600, True),
            # Large durations must not be artificially capped inside the pure calculator
            (14_400, 28_800, True),
            (86_400, 172_800, True),
            # Arbitrary non-negative Python ints beyond int32 work mathematically in pure calculation
            (POSTGRES_INT32_MAX + 500, (POSTGRES_INT32_MAX + 500) * 2, True),
        ],
    )
    def test_default_policy_vectors_and_large_python_integers(
        self, active_seconds: int, expected_reward: int, expected_met: bool
    ) -> None:
        result = calculate_reward(active_seconds, DEFAULT_RULES)
        assert result == RewardCalculationResult(
            total_active_seconds=active_seconds,
            raw_reward_seconds=expected_reward,
            threshold_met=expected_met,
        )
        assert isinstance(result.raw_reward_seconds, int)

    @pytest.mark.parametrize(
        ("numerator", "denominator", "min_threshold", "active_seconds", "expected_reward", "expected_met"),
        [
            (1, 1, 60, 60, 60, True),
            (1, 3, 60, 100, 33, True),
            (1, 2, 60, 61, 30, True),
            (3, 2, 60, 65, 97, True),
            (5, 4, 1, 3, 3, True),
            (2, 1, 300, 299, 0, False),
            (2, 1, 300, 300, 600, True),
        ],
    )
    def test_non_default_ratios_thresholds_and_integer_floor(
        self,
        numerator: int,
        denominator: int,
        min_threshold: int,
        active_seconds: int,
        expected_reward: int,
        expected_met: bool,
    ) -> None:
        rules = RewardPolicyRules(
            earn_ratio_numerator=numerator,
            earn_ratio_denominator=denominator,
            min_earning_interval_seconds=min_threshold,
        )
        result = calculate_reward(active_seconds, rules)
        assert result.raw_reward_seconds == expected_reward
        assert result.threshold_met is expected_met

    def test_accepts_portable_int32_max_bounds_on_policy_rules(self) -> None:
        rules = RewardPolicyRules(
            earn_ratio_numerator=POSTGRES_INT32_MAX,
            earn_ratio_denominator=POSTGRES_INT32_MAX,
            min_earning_interval_seconds=POSTGRES_INT32_MAX,
        )
        below = calculate_reward(POSTGRES_INT32_MAX - 1, rules)
        assert below.threshold_met is False
        assert below.raw_reward_seconds == 0

        at_threshold = calculate_reward(POSTGRES_INT32_MAX, rules)
        assert at_threshold.threshold_met is True
        assert at_threshold.raw_reward_seconds == POSTGRES_INT32_MAX

    @pytest.mark.parametrize("bad_duration", [-1, -100, True, False, 60.0, "60", None])
    def test_rejects_invalid_total_active_seconds(self, bad_duration: object) -> None:
        with pytest.raises(ValidationError) as exc_info:
            calculate_reward(bad_duration, DEFAULT_RULES)  # type: ignore[arg-type]
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "VALIDATION_ERROR"

    @pytest.mark.parametrize(
        ("field", "bad_value"),
        [
            ("earn_ratio_numerator", 0),
            ("earn_ratio_numerator", -1),
            ("earn_ratio_numerator", True),
            ("earn_ratio_numerator", False),
            ("earn_ratio_numerator", 2.0),
            ("earn_ratio_numerator", "2"),
            ("earn_ratio_numerator", POSTGRES_INT32_MAX + 1),
            ("earn_ratio_denominator", 0),
            ("earn_ratio_denominator", True),
            ("earn_ratio_denominator", POSTGRES_INT32_MAX + 1),
            ("min_earning_interval_seconds", 0),
            ("min_earning_interval_seconds", False),
            ("min_earning_interval_seconds", POSTGRES_INT32_MAX + 1),
        ],
    )
    def test_rejects_invalid_or_out_of_bounds_policy_rules(
        self, field: str, bad_value: object
    ) -> None:
        kwargs: dict[str, object] = {
            "earn_ratio_numerator": 2,
            "earn_ratio_denominator": 1,
            "min_earning_interval_seconds": 60,
        }
        kwargs[field] = bad_value
        rules = RewardPolicyRules(**kwargs)  # type: ignore[arg-type]
        with pytest.raises(ValidationError) as exc_info:
            calculate_reward(120, rules)
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "VALIDATION_ERROR"

    def test_rejects_non_reward_policy_rules_object(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            calculate_reward(120, {"earn_ratio_numerator": 2})  # type: ignore[arg-type]
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "VALIDATION_ERROR"

    def test_dataclasses_are_frozen_and_immutable(self) -> None:
        result = calculate_reward(60, DEFAULT_RULES)
        with pytest.raises(FrozenInstanceError):
            DEFAULT_RULES.earn_ratio_numerator = 5  # type: ignore[misc]
        with pytest.raises(FrozenInstanceError):
            result.raw_reward_seconds = 999  # type: ignore[misc]
