"""wallet_tx_sign_invariant

Revision ID: 0002_wallet_tx_sign_invariant
Revises: 89e152c6d99e
Create Date: 2026-12-19 16:10:00.000000

"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0002_wallet_tx_sign_invariant"
down_revision: Union[str, Sequence[str], None] = "89e152c6d99e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SIGN_CONSTRAINT_NAME = "ck_wallet_transactions_sign"
_SIGN_CONSTRAINT_SQL = (
    "(transaction_type = 'earn' AND amount_seconds > 0) "
    "OR (transaction_type IN ('spend', 'expire') AND amount_seconds < 0)"
)


def upgrade() -> None:
    """Enforce wallet_transactions sign invariant without altering historical rows."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Migration 0002_wallet_tx_sign_invariant requires online execution because it "
            "validates existing wallet_transactions rows before applying the CHECK constraint. "
            "Offline SQL generation cannot perform this validation. Run alembic upgrade head "
            "against the target SQLite database."
        )

    bind = op.get_bind()
    invalid_rows = bind.execute(
        sa.text(
            f"SELECT COUNT(*) FROM wallet_transactions WHERE NOT ({_SIGN_CONSTRAINT_SQL})"
        )
    ).scalar_one()
    if invalid_rows:
        raise RuntimeError(
            f"Cannot apply migration 0002_wallet_tx_sign_invariant: {invalid_rows} existing "
            "wallet_transactions row(s) violate ck_wallet_transactions_sign "
            "(earn must have amount_seconds > 0; spend and expire must have amount_seconds < 0). "
            "No historical ledger rows were modified."
        )

    with op.batch_alter_table("wallet_transactions", schema=None) as batch_op:
        batch_op.create_check_constraint(_SIGN_CONSTRAINT_NAME, _SIGN_CONSTRAINT_SQL)


def downgrade() -> None:
    """Remove ck_wallet_transactions_sign while preserving existing rows and constraints."""
    with op.batch_alter_table("wallet_transactions", schema=None) as batch_op:
        batch_op.drop_constraint(_SIGN_CONSTRAINT_NAME, type_="check")
