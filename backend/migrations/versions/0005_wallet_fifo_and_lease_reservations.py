"""wallet_fifo_and_lease_reservations

Revision ID: 0005_wallet_fifo_and_lease_reservations
Revises: 0004_focus_persisted_duration_bounds
Create Date: 2026-12-21 19:00:00.000000

"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0005_wallet_fifo_and_lease_reservations"
down_revision: Union[str, Sequence[str], None] = "0004_focus_persisted_duration_bounds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen signed 32-bit integer bound embedded directly so this historical migration
# remains self-contained and deterministic regardless of future runtime constant changes.
_FROZEN_INT32_MAX = 2147483647

_SIGN_CONSTRAINT_SQL = (
    "(transaction_type = 'earn' AND amount_seconds > 0) "
    "OR (transaction_type IN ('spend', 'expire') AND amount_seconds < 0)"
)


def _ensure_wallet_tx_partial_indexes(*, entertainment_mode: str) -> None:
    """Ensure SQLite partial unique indexes on wallet_transactions match target state."""
    bind = op.get_bind()
    expected = {
        "uq_wallet_tx_focus_session": ("focus_session_id", "focus_session_id IS NOT NULL"),
        "uq_wallet_tx_idempotency": (
            ("transaction_type", "idempotency_key"),
            "idempotency_key IS NOT NULL",
        ),
    }
    if entertainment_mode == "lease":
        expected["uq_wallet_tx_entertainment_lease"] = (
            "entertainment_lease_id",
            "entertainment_lease_id IS NOT NULL",
        )
    else:
        expected["uq_wallet_tx_entertainment_session"] = (
            "entertainment_session_id",
            "entertainment_session_id IS NOT NULL",
        )

    for idx_name, (cols, where_clause) in expected.items():
        existing = bind.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :name"
            ),
            {"name": idx_name},
        ).scalar_one_or_none()
        col_list = [cols] if isinstance(cols, str) else list(cols)
        if existing is None or where_clause.lower() not in existing.lower():
            if existing is not None:
                op.drop_index(idx_name, table_name="wallet_transactions")
            op.create_index(
                idx_name,
                "wallet_transactions",
                col_list,
                unique=True,
                sqlite_where=sa.text(where_clause),
                postgresql_where=sa.text(where_clause),
            )


def upgrade() -> None:
    """Add lease/reservation/report tables and evolve wallet_transactions to per-lease spend identity."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Migration 0005_wallet_fifo_and_lease_reservations requires online execution "
            "because it validates historical wallet_transactions, credit_lots, and "
            "wallet_allocations rows before altering wallet_transactions. "
            "Offline SQL generation cannot perform this preflight validation. Run alembic "
            "upgrade head against the target SQLite database."
        )

    bind = op.get_bind()

    invalid_tx_sign = bind.execute(
        sa.text(
            f"SELECT COUNT(*) FROM wallet_transactions WHERE NOT ({_SIGN_CONSTRAINT_SQL})"
        )
    ).scalar_one()
    invalid_lots = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM credit_lots "
            "WHERE initial_seconds <= 0 OR remaining_seconds < 0 "
            "OR remaining_seconds > initial_seconds "
            "OR status NOT IN ('active', 'depleted', 'expired')"
        )
    ).scalar_one()
    invalid_allocs = bind.execute(
        sa.text("SELECT COUNT(*) FROM wallet_allocations WHERE seconds_deducted <= 0")
    ).scalar_one()

    if invalid_tx_sign or invalid_lots or invalid_allocs:
        raise RuntimeError(
            "Cannot apply migration 0005_wallet_fifo_and_lease_reservations: invalid "
            f"historical wallet records found (wallet_transactions={invalid_tx_sign}, "
            f"credit_lots={invalid_lots}, wallet_allocations={invalid_allocs}). "
            "No historical rows were modified."
        )

    op.create_table(
        "entertainment_session_leases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entertainment_session_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("entitlement_type", sa.String(length=20), nullable=False),
        sa.Column("authorized_seconds", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("reservation_idempotency_key", sa.String(length=64), nullable=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence_number >= 1", name="ck_entertainment_leases_seq"),
        sa.CheckConstraint(
            "entitlement_type IN ('wallet', 'extension')",
            name="ck_entertainment_leases_entitlement_type",
        ),
        sa.CheckConstraint(
            f"authorized_seconds > 0 AND authorized_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_entertainment_leases_authorized_secs",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'unsettled_missing', 'settled', 'cancelled')",
            name="ck_entertainment_leases_status",
        ),
        sa.ForeignKeyConstraint(
            ["entertainment_session_id"],
            ["entertainment_sessions.id"],
            name="fk_entertainment_leases_session",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "entertainment_session_id",
            "sequence_number",
            name="uq_entertainment_lease_session_seq",
        ),
    )
    op.create_index(
        "uq_entertainment_lease_single_unsettled",
        "entertainment_session_leases",
        ["entertainment_session_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('active', 'unsettled_missing')"),
        postgresql_where=sa.text("status IN ('active', 'unsettled_missing')"),
    )
    op.create_index(
        "uq_entertainment_lease_res_idempotency",
        "entertainment_session_leases",
        ["reservation_idempotency_key"],
        unique=True,
        sqlite_where=sa.text("reservation_idempotency_key IS NOT NULL"),
        postgresql_where=sa.text("reservation_idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "ix_entertainment_leases_status",
        "entertainment_session_leases",
        ["status"],
        unique=False,
    )

    op.create_table(
        "credit_lot_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lease_id", sa.Uuid(), nullable=False),
        sa.Column("credit_lot_id", sa.Uuid(), nullable=False),
        sa.Column("reserved_seconds", sa.Integer(), nullable=False),
        sa.Column("consumed_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("released_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            f"reserved_seconds > 0 AND reserved_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_credit_lot_res_reserved_secs",
        ),
        sa.CheckConstraint(
            "consumed_seconds >= 0 AND consumed_seconds <= reserved_seconds",
            name="ck_credit_lot_res_consumed_bounds",
        ),
        sa.CheckConstraint(
            "released_seconds >= 0 AND released_seconds <= reserved_seconds",
            name="ck_credit_lot_res_released_bounds",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'consumed', 'partially_consumed', 'released')",
            name="ck_credit_lot_res_status",
        ),
        sa.CheckConstraint(
            "(status != 'active') OR "
            "(consumed_seconds = 0 AND released_seconds = 0 AND resolved_at IS NULL)",
            name="ck_credit_lot_res_active_zero",
        ),
        sa.CheckConstraint(
            "(status = 'active') OR "
            "(consumed_seconds + released_seconds = reserved_seconds AND resolved_at IS NOT NULL)",
            name="ck_credit_lot_res_resolved_sum",
        ),
        sa.CheckConstraint(
            "(status != 'consumed') OR "
            "(consumed_seconds = reserved_seconds AND released_seconds = 0)",
            name="ck_credit_lot_res_consumed_exact",
        ),
        sa.CheckConstraint(
            "(status != 'partially_consumed') OR "
            "(consumed_seconds > 0 AND released_seconds > 0)",
            name="ck_credit_lot_res_partial_both",
        ),
        sa.CheckConstraint(
            "(status != 'released') OR "
            "(consumed_seconds = 0 AND released_seconds = reserved_seconds)",
            name="ck_credit_lot_res_released_exact",
        ),
        sa.ForeignKeyConstraint(
            ["credit_lot_id"],
            ["credit_lots.id"],
            name="fk_credit_lot_res_lot",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["entertainment_session_leases.id"],
            name="fk_credit_lot_res_lease",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lease_id", "credit_lot_id", name="uq_credit_lot_res_lease_lot"),
    )
    op.create_index(
        "ix_credit_lot_res_lot_status",
        "credit_lot_reservations",
        ["credit_lot_id", "status"],
        unique=False,
    )

    op.drop_index(
        "uq_wallet_tx_entertainment_session",
        table_name="wallet_transactions",
        sqlite_where=sa.text("entertainment_session_id IS NOT NULL"),
        postgresql_where=sa.text("entertainment_session_id IS NOT NULL"),
    )
    with op.batch_alter_table("wallet_transactions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("entertainment_lease_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_wallet_tx_entertainment_lease",
            "entertainment_session_leases",
            ["entertainment_lease_id"],
            ["id"],
        )
        batch_op.create_index(
            "ix_wallet_transactions_entertainment_session",
            ["entertainment_session_id"],
            unique=False,
        )
    _ensure_wallet_tx_partial_indexes(entertainment_mode="lease")

    op.create_table(
        "entertainment_lease_reports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lease_id", sa.Uuid(), nullable=False),
        sa.Column("reported_active_seconds", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("settlement_outcome", sa.String(length=32), nullable=False),
        sa.Column("wallet_transaction_id", sa.Uuid(), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"reported_active_seconds >= 0 AND reported_active_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_lease_reports_active_secs",
        ),
        sa.CheckConstraint(
            "settlement_outcome IN ('settled_spend', 'settled_zero')",
            name="ck_lease_reports_outcome",
        ),
        sa.CheckConstraint(
            "(reported_active_seconds = 0 AND settlement_outcome = 'settled_zero' "
            "AND wallet_transaction_id IS NULL) "
            "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_spend' "
            "AND wallet_transaction_id IS NOT NULL)",
            name="ck_lease_reports_outcome_consistency",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id"],
            ["entertainment_session_leases.id"],
            name="fk_lease_reports_lease",
        ),
        sa.ForeignKeyConstraint(
            ["wallet_transaction_id"],
            ["wallet_transactions.id"],
            name="fk_lease_reports_tx",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_entertainment_lease_reports_idempotency"),
        sa.UniqueConstraint("lease_id", name="uq_entertainment_lease_reports_lease"),
        sa.UniqueConstraint("wallet_transaction_id", name="uq_entertainment_lease_reports_tx"),
    )


def downgrade() -> None:
    """Safely revert Stage 3.1 tables and restore per-session index when zero Stage 3.1 data exists."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Downgrading 0005_wallet_fifo_and_lease_reservations requires online execution "
            "to verify no lease, reservation, report, or multi-spend wallet history would be lost."
        )

    bind = op.get_bind()
    lease_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM entertainment_session_leases")
    ).scalar_one()
    res_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM credit_lot_reservations")
    ).scalar_one()
    report_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM entertainment_lease_reports")
    ).scalar_one()
    lease_tx_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM wallet_transactions WHERE entertainment_lease_id IS NOT NULL"
        )
    ).scalar_one()
    multi_spend_sessions = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM ("
            "SELECT entertainment_session_id FROM wallet_transactions "
            "WHERE entertainment_session_id IS NOT NULL "
            "GROUP BY entertainment_session_id HAVING COUNT(*) > 1"
            ")"
        )
    ).scalar_one()

    if lease_count or res_count or report_count or lease_tx_count or multi_spend_sessions:
        raise RuntimeError(
            "Cannot downgrade 0005_wallet_fifo_and_lease_reservations: existing Stage 3.1 "
            f"audit/accounting data detected (leases={lease_count}, reservations={res_count}, "
            f"reports={report_count}, lease_linked_txs={lease_tx_count}, "
            f"multi_spend_sessions={multi_spend_sessions}). Refusing destructive downgrade."
        )

    op.drop_table("entertainment_lease_reports")

    op.drop_index(
        "uq_wallet_tx_entertainment_lease",
        table_name="wallet_transactions",
        sqlite_where=sa.text("entertainment_lease_id IS NOT NULL"),
        postgresql_where=sa.text("entertainment_lease_id IS NOT NULL"),
    )
    with op.batch_alter_table("wallet_transactions", schema=None) as batch_op:
        batch_op.drop_index("ix_wallet_transactions_entertainment_session")
        batch_op.drop_constraint("fk_wallet_tx_entertainment_lease", type_="foreignkey")
        batch_op.drop_column("entertainment_lease_id")
    _ensure_wallet_tx_partial_indexes(entertainment_mode="session")

    op.drop_index("ix_credit_lot_res_lot_status", table_name="credit_lot_reservations")
    op.drop_table("credit_lot_reservations")

    op.drop_index("ix_entertainment_leases_status", table_name="entertainment_session_leases")
    op.drop_index(
        "uq_entertainment_lease_res_idempotency",
        table_name="entertainment_session_leases",
        sqlite_where=sa.text("reservation_idempotency_key IS NOT NULL"),
        postgresql_where=sa.text("reservation_idempotency_key IS NOT NULL"),
    )
    op.drop_index(
        "uq_entertainment_lease_single_unsettled",
        table_name="entertainment_session_leases",
        sqlite_where=sa.text("status IN ('active', 'unsettled_missing')"),
        postgresql_where=sa.text("status IN ('active', 'unsettled_missing')"),
    )
    op.drop_table("entertainment_session_leases")
