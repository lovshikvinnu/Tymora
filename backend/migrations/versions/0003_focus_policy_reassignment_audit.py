"""focus_policy_reassignment_audit

Revision ID: 0003_focus_policy_reassignment_audit
Revises: 0002_wallet_tx_sign_invariant
Create Date: 2026-12-19 21:00:00.000000

"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0003_focus_policy_reassignment_audit"
down_revision: Union[str, Sequence[str], None] = "0002_wallet_tx_sign_invariant"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen signed 32-bit integer bound embedded directly so this historical migration
# remains self-contained and deterministic regardless of future runtime constant changes.
_FROZEN_INT32_MAX = 2147483647

_POLICY_UPPER_CONSTRAINTS: tuple[tuple[str, str], ...] = (
    ("ck_reward_policies_ratio_num_max", f"earn_ratio_numerator <= {_FROZEN_INT32_MAX}"),
    ("ck_reward_policies_ratio_den_max", f"earn_ratio_denominator <= {_FROZEN_INT32_MAX}"),
    ("ck_reward_policies_max_balance_max", f"max_balance_seconds <= {_FROZEN_INT32_MAX}"),
    ("ck_reward_policies_expiry_max", f"credit_expiry_seconds <= {_FROZEN_INT32_MAX}"),
    ("ck_reward_policies_min_interval_max", f"min_earning_interval_seconds <= {_FROZEN_INT32_MAX}"),
)


def upgrade() -> None:
    """Add portable 32-bit upper bounds on reward_policies and create focus_session_policy_audits."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Migration 0003_focus_policy_reassignment_audit requires online execution because it "
            "validates existing reward_policies rows before applying portable 32-bit upper-bound "
            "CHECK constraints. Offline SQL generation cannot perform this preflight validation. "
            "Run alembic upgrade head against the target SQLite database."
        )

    bind = op.get_bind()
    invalid_rows = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM reward_policies WHERE "
            "earn_ratio_numerator < 1 OR earn_ratio_numerator > :max_int "
            "OR earn_ratio_denominator < 1 OR earn_ratio_denominator > :max_int "
            "OR max_balance_seconds < 60 OR max_balance_seconds > :max_int "
            "OR credit_expiry_seconds < 60 OR credit_expiry_seconds > :max_int "
            "OR min_earning_interval_seconds < 1 OR min_earning_interval_seconds > :max_int"
        ),
        {"max_int": _FROZEN_INT32_MAX},
    ).scalar_one()
    if invalid_rows:
        raise RuntimeError(
            f"Cannot apply migration 0003_focus_policy_reassignment_audit: {invalid_rows} existing "
            f"reward_policies row(s) exceed portable 32-bit bounds (<= {_FROZEN_INT32_MAX}) or "
            "violate lower-bound policy constraints. No historical rows were modified."
        )

    with op.batch_alter_table("reward_policies", schema=None) as batch_op:
        for name, sql_expr in _POLICY_UPPER_CONSTRAINTS:
            batch_op.create_check_constraint(name, sql_expr)

    op.create_table(
        "focus_session_policy_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("focus_session_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("previous_policy_id", sa.Uuid(), nullable=False),
        sa.Column("new_policy_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("reassigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence_number >= 1", name="ck_focus_policy_audits_sequence"),
        sa.CheckConstraint(
            "previous_policy_id != new_policy_id",
            name="ck_focus_policy_audits_distinct_policies",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 1",
            name="ck_focus_policy_audits_reason_nonempty",
        ),
        sa.ForeignKeyConstraint(["focus_session_id"], ["focus_sessions.id"]),
        sa.ForeignKeyConstraint(["previous_policy_id"], ["reward_policies.id"]),
        sa.ForeignKeyConstraint(["new_policy_id"], ["reward_policies.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "focus_session_id",
            "sequence_number",
            name="uq_focus_policy_audit_session_seq",
        ),
    )


def downgrade() -> None:
    """Drop focus_session_policy_audits and remove reward_policies upper-bound constraints."""
    op.drop_table("focus_session_policy_audits")

    with op.batch_alter_table("reward_policies", schema=None) as batch_op:
        for name, _sql_expr in reversed(_POLICY_UPPER_CONSTRAINTS):
            batch_op.drop_constraint(name, type_="check")
