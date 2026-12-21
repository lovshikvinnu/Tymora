"""debt_accounting_and_extensions

Revision ID: 0006_debt_accounting_and_extensions
Revises: 0005_wallet_fifo_and_lease_reservations
Create Date: 2026-12-21 20:40:00.000000

"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0006_debt_accounting_and_extensions"
down_revision: Union[str, Sequence[str], None] = "0005_wallet_fifo_and_lease_reservations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen signed 32-bit integer bound embedded directly so this migration
# remains self-contained and deterministic regardless of future runtime constant changes.
_FROZEN_INT32_MAX = 2147483647

_OLD_OUTCOME_SQL = "settlement_outcome IN ('settled_spend', 'settled_zero')"
_OLD_OUTCOME_CONSISTENCY_SQL = (
    "(reported_active_seconds = 0 AND settlement_outcome = 'settled_zero' "
    "AND wallet_transaction_id IS NULL) "
    "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_spend' "
    "AND wallet_transaction_id IS NOT NULL)"
)

_NEW_OUTCOME_SQL = "settlement_outcome IN ('settled_spend', 'settled_zero', 'settled_debt')"
_NEW_OUTCOME_CONSISTENCY_SQL = (
    "(reported_active_seconds = 0 AND settlement_outcome = 'settled_zero' "
    "AND wallet_transaction_id IS NULL) "
    "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_spend' "
    "AND wallet_transaction_id IS NOT NULL) "
    "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_debt' "
    "AND wallet_transaction_id IS NULL)"
)

_LEASE_ENTITLEMENT_AUTH_SQL = (
    "(entitlement_type = 'wallet' AND extension_authorization_id IS NULL) "
    "OR (entitlement_type = 'extension' AND extension_authorization_id IS NOT NULL)"
)


def _normalize_sql_predicate(predicate: str) -> str:
    """Normalize whitespace and redundant outer parentheses in a SQLite WHERE predicate."""
    collapsed = " ".join(predicate.strip().rstrip(";").split()).lower()
    while collapsed.startswith("(") and collapsed.endswith(")"):
        depth = 0
        wraps_entire = True
        for i, ch in enumerate(collapsed):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(collapsed) - 1:
                    wraps_entire = False
                    break
        if wraps_entire and depth == 0:
            collapsed = collapsed[1:-1].strip()
        else:
            break
    return collapsed


def _extract_where_predicate(index_sql: str | None) -> str | None:
    """Extract and normalize the WHERE clause after the column list in CREATE INDEX SQL."""
    if not index_sql:
        return None
    open_idx = index_sql.find("(")
    if open_idx == -1:
        return None
    depth = 0
    close_idx = -1
    for i in range(open_idx, len(index_sql)):
        ch = index_sql[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                close_idx = i
                break
    if close_idx == -1:
        return None
    tail = index_sql[close_idx + 1 :].strip()
    if not tail.lower().startswith("where"):
        return None
    if len(tail) > 5 and not tail[5].isspace() and tail[5] != "(":
        return None
    return _normalize_sql_predicate(tail[5:])


def _inspect_sqlite_index(bind: sa.Connection, idx_name: str) -> dict[str, object] | None:
    """Return full SQLite definition details for idx_name or None if absent."""
    master_row = bind.execute(
        sa.text("SELECT tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name = :name"),
        {"name": idx_name},
    ).fetchone()
    if master_row is None:
        return None

    tbl_name = str(master_row[0])
    index_sql = str(master_row[1]) if master_row[1] is not None else None

    list_rows = bind.execute(sa.text(f'PRAGMA index_list("{tbl_name}")')).fetchall()
    is_unique = False
    is_partial = False
    for row in list_rows:
        if row[1] == idx_name:
            is_unique = bool(row[2])
            is_partial = bool(row[4])
            break

    info_rows = bind.execute(sa.text(f'PRAGMA index_info("{idx_name}")')).fetchall()
    ordered_cols = tuple(
        str(row[2]) if row[2] is not None else ""
        for row in sorted(info_rows, key=lambda r: int(r[0]))
    )

    return {
        "table_name": tbl_name,
        "sql": index_sql,
        "unique": is_unique,
        "partial": is_partial,
        "columns": ordered_cols,
        "normalized_where": _extract_where_predicate(index_sql),
    }


def _verify_index_spec_matches(
    bind: sa.Connection,
    idx_name: str,
    *,
    expected_table: str,
    expected_cols: tuple[str, ...],
    expected_unique: bool,
    expected_where: str | None = None,
    allow_missing: bool = False,
) -> dict[str, object] | None:
    """Verify an existing index's table, uniqueness, column order, and optional WHERE clause."""
    spec = _inspect_sqlite_index(bind, idx_name)
    if spec is None:
        if allow_missing:
            return None
        raise RuntimeError(
            f"Expected index '{idx_name}' on '{expected_table}' is missing in migration "
            "0006_debt_accounting_and_extensions."
        )

    mismatches: list[str] = []
    if spec["table_name"] != expected_table:
        mismatches.append(f"table={spec['table_name']!r} (expected {expected_table!r})")
    if spec["unique"] != expected_unique:
        mismatches.append(f"unique={spec['unique']!r} (expected {expected_unique!r})")
    if spec["columns"] != expected_cols:
        mismatches.append(f"columns={spec['columns']!r} (expected {expected_cols!r})")
    if expected_where is not None:
        expected_norm_where = _normalize_sql_predicate(expected_where)
        if not spec["partial"] or spec["normalized_where"] != expected_norm_where:
            mismatches.append(
                f"where={spec['normalized_where']!r} partial={spec['partial']!r} "
                f"(expected {expected_norm_where!r})"
            )

    if mismatches:
        raise RuntimeError(
            f"Cannot proceed in migration 0006_debt_accounting_and_extensions: "
            f"index '{idx_name}' has an unexpected definition ({'; '.join(mismatches)}). "
            "Refusing to silently accept or blindly replace a mismatched index."
        )
    return spec


_EXPECTED_LEASE_PARTIAL_INDEXES: dict[str, tuple[tuple[str, ...], bool, str]] = {
    "uq_entertainment_lease_single_unsettled": (
        ("entertainment_session_id",),
        True,
        "status IN ('active', 'unsettled_missing')",
    ),
    "uq_entertainment_lease_res_idempotency": (
        ("reservation_idempotency_key",),
        True,
        "reservation_idempotency_key IS NOT NULL",
    ),
}


def _verify_lease_partial_indexes(bind: sa.Connection, *, allow_missing: bool) -> None:
    """Validate Stage 3.1 partial unique indexes on entertainment_session_leases."""
    for idx_name, (cols, is_unique, where_clause) in _EXPECTED_LEASE_PARTIAL_INDEXES.items():
        _verify_index_spec_matches(
            bind,
            idx_name,
            expected_table="entertainment_session_leases",
            expected_cols=cols,
            expected_unique=is_unique,
            expected_where=where_clause,
            allow_missing=allow_missing,
        )


def _ensure_lease_partial_indexes(bind: sa.Connection) -> None:
    """Verify existing or recreate missing Stage 3.1 partial unique indexes after batch rebuild."""
    for idx_name, (cols, is_unique, where_clause) in _EXPECTED_LEASE_PARTIAL_INDEXES.items():
        spec = _verify_index_spec_matches(
            bind,
            idx_name,
            expected_table="entertainment_session_leases",
            expected_cols=cols,
            expected_unique=is_unique,
            expected_where=where_clause,
            allow_missing=True,
        )
        if spec is None:
            op.create_index(
                idx_name,
                "entertainment_session_leases",
                list(cols),
                unique=is_unique,
                sqlite_where=sa.text(where_clause),
                postgresql_where=sa.text(where_clause),
            )
            _verify_index_spec_matches(
                bind,
                idx_name,
                expected_table="entertainment_session_leases",
                expected_cols=cols,
                expected_unique=is_unique,
                expected_where=where_clause,
                allow_missing=False,
            )


def _verify_stage32_new_partial_indexes(bind: sa.Connection) -> None:
    """Verify Stage 3.2 partial unique indexes exist with exact predicates."""
    _verify_index_spec_matches(
        bind,
        "uq_entertainment_policies_single_active",
        expected_table="entertainment_policies",
        expected_cols=("is_active",),
        expected_unique=True,
        expected_where="is_active = 1",
        allow_missing=False,
    )
    _verify_index_spec_matches(
        bind,
        "uq_ext_auth_single_active_per_session",
        expected_table="extension_authorizations",
        expected_cols=("entertainment_session_id",),
        expected_unique=True,
        expected_where="status = 'active'",
        allow_missing=False,
    )


def upgrade() -> None:
    """Create Stage 3.2 debt/extension tables and evolve lease/report constraints."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Migration 0006_debt_accounting_and_extensions requires online execution "
            "because it validates existing Stage 3.1 lease/report indexes and confirms "
            "no historical extension leases exist before altering tables. "
            "Offline SQL generation is intentionally unsupported. Run alembic upgrade head "
            "against the target SQLite database."
        )

    bind = op.get_bind()

    # Preflight: ensure Stage 3.1 partial unique indexes are intact and no historical
    # extension leases already exist without an extension_authorization_id.
    _verify_lease_partial_indexes(bind, allow_missing=False)
    existing_ext_leases = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM entertainment_session_leases "
            "WHERE entitlement_type = 'extension'"
        )
    ).scalar_one()
    if existing_ext_leases:
        raise RuntimeError(
            "Cannot apply migration 0006_debt_accounting_and_extensions: "
            f"found {existing_ext_leases} existing entertainment_session_leases row(s) "
            "with entitlement_type = 'extension' lacking an extension_authorization_id."
        )

    # 1. entertainment_policies
    op.create_table(
        "entertainment_policies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("max_extension_seconds", sa.Integer(), nullable=False),
        sa.Column("max_outstanding_debt_seconds", sa.Integer(), nullable=False),
        sa.Column("max_lease_seconds", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "max_extension_seconds >= 1",
            name="ck_entertainment_policies_max_ext",
        ),
        sa.CheckConstraint(
            f"max_extension_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_entertainment_policies_max_ext_max",
        ),
        sa.CheckConstraint(
            "max_outstanding_debt_seconds >= 1",
            name="ck_entertainment_policies_max_debt",
        ),
        sa.CheckConstraint(
            f"max_outstanding_debt_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_entertainment_policies_max_debt_max",
        ),
        sa.CheckConstraint(
            "max_outstanding_debt_seconds >= max_extension_seconds",
            name="ck_entertainment_policies_debt_ge_ext",
        ),
        sa.CheckConstraint(
            "max_lease_seconds >= 1",
            name="ck_entertainment_policies_max_lease",
        ),
        sa.CheckConstraint(
            f"max_lease_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_entertainment_policies_max_lease_max",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_entertainment_policies_single_active",
        "entertainment_policies",
        ["is_active"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = true"),
    )

    # 2. entertainment_extension_requests
    op.create_table(
        "entertainment_extension_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entertainment_session_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("reward_policy_id", sa.Uuid(), nullable=False),
        sa.Column("requested_seconds", sa.Integer(), nullable=False),
        sa.Column("quoted_outstanding_debt_seconds", sa.Integer(), nullable=False),
        sa.Column("quoted_productive_repayment_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"requested_seconds > 0 AND requested_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_ext_requests_requested_secs",
        ),
        sa.CheckConstraint(
            f"quoted_outstanding_debt_seconds >= 0 "
            f"AND quoted_outstanding_debt_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_ext_requests_quoted_debt_secs",
        ),
        sa.CheckConstraint(
            f"quoted_productive_repayment_seconds >= 0 "
            f"AND quoted_productive_repayment_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_ext_requests_quoted_repay_secs",
        ),
        sa.ForeignKeyConstraint(
            ["entertainment_session_id"],
            ["entertainment_sessions.id"],
            name="fk_ext_requests_session",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["entertainment_policies.id"],
            name="fk_ext_requests_policy",
        ),
        sa.ForeignKeyConstraint(
            ["reward_policy_id"],
            ["reward_policies.id"],
            name="fk_ext_requests_reward_policy",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ext_requests_session",
        "entertainment_extension_requests",
        ["entertainment_session_id", "created_at"],
        unique=False,
    )

    # 3. extension_authorizations
    op.create_table(
        "extension_authorizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("entertainment_session_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("approved_seconds", sa.Integer(), nullable=False),
        sa.Column("consumed_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("released_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"approved_seconds > 0 AND approved_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_ext_auth_approved_secs",
        ),
        sa.CheckConstraint(
            "consumed_seconds >= 0 AND consumed_seconds <= approved_seconds",
            name="ck_ext_auth_consumed_bounds",
        ),
        sa.CheckConstraint(
            "released_seconds >= 0 AND released_seconds <= approved_seconds",
            name="ck_ext_auth_released_bounds",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'consumed', 'released', 'revoked')",
            name="ck_ext_auth_status",
        ),
        sa.CheckConstraint(
            "(status != 'active') OR "
            "(consumed_seconds < approved_seconds AND released_seconds = 0 "
            "AND released_at IS NULL AND resolved_at IS NULL AND revocation_reason IS NULL)",
            name="ck_ext_auth_active_state",
        ),
        sa.CheckConstraint(
            "(status != 'consumed') OR "
            "(consumed_seconds = approved_seconds AND released_seconds = 0 "
            "AND released_at IS NULL AND resolved_at IS NOT NULL AND revocation_reason IS NULL)",
            name="ck_ext_auth_consumed_state",
        ),
        sa.CheckConstraint(
            "(status != 'released') OR "
            "(consumed_seconds < approved_seconds "
            "AND released_seconds = approved_seconds - consumed_seconds "
            "AND released_at IS NOT NULL AND resolved_at IS NOT NULL "
            "AND revocation_reason IS NULL)",
            name="ck_ext_auth_released_state",
        ),
        sa.CheckConstraint(
            "(status != 'revoked') OR "
            "(consumed_seconds < approved_seconds "
            "AND released_seconds = approved_seconds - consumed_seconds "
            "AND released_at IS NOT NULL AND resolved_at IS NOT NULL "
            "AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 1)",
            name="ck_ext_auth_revoked_state",
        ),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["entertainment_extension_requests.id"],
            name="fk_ext_auth_request",
        ),
        sa.ForeignKeyConstraint(
            ["entertainment_session_id"],
            ["entertainment_sessions.id"],
            name="fk_ext_auth_session",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["entertainment_policies.id"],
            name="fk_ext_auth_policy",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_id", name="uq_extension_authorizations_request"),
        sa.UniqueConstraint("idempotency_key", name="uq_extension_authorizations_idempotency"),
    )
    op.create_index(
        "uq_ext_auth_single_active_per_session",
        "extension_authorizations",
        ["entertainment_session_id"],
        unique=True,
        sqlite_where=sa.text("status = 'active'"),
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_extension_authorizations_session",
        "extension_authorizations",
        ["entertainment_session_id"],
        unique=False,
    )

    # 4. debt_lots
    op.create_table(
        "debt_lots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("extension_authorization_id", sa.Uuid(), nullable=False),
        sa.Column("lease_report_id", sa.Uuid(), nullable=False),
        sa.Column("amount_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"amount_seconds > 0 AND amount_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_debt_lots_amount_secs",
        ),
        sa.ForeignKeyConstraint(
            ["extension_authorization_id"],
            ["extension_authorizations.id"],
            name="fk_debt_lots_ext_auth",
        ),
        sa.ForeignKeyConstraint(
            ["lease_report_id"],
            ["entertainment_lease_reports.id"],
            name="fk_debt_lots_lease_report",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lease_report_id", name="uq_debt_lots_lease_report"),
    )
    op.create_index("ix_debt_lots_fifo", "debt_lots", ["created_at", "id"], unique=False)
    op.create_index(
        "ix_debt_lots_auth", "debt_lots", ["extension_authorization_id"], unique=False
    )

    # 5. focus_reward_settlements
    op.create_table(
        "focus_reward_settlements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("focus_session_id", sa.Uuid(), nullable=False),
        sa.Column("gross_reward_seconds", sa.Integer(), nullable=False),
        sa.Column("debt_repaid_seconds", sa.Integer(), nullable=False),
        sa.Column("wallet_requested_seconds", sa.Integer(), nullable=False),
        sa.Column("wallet_granted_seconds", sa.Integer(), nullable=False),
        sa.Column("cap_forfeited_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"gross_reward_seconds >= 0 AND gross_reward_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_focus_reward_settlements_gross_bounds",
        ),
        sa.CheckConstraint(
            f"debt_repaid_seconds >= 0 AND debt_repaid_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_focus_reward_settlements_debt_bounds",
        ),
        sa.CheckConstraint(
            f"wallet_requested_seconds >= 0 AND wallet_requested_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_focus_reward_settlements_wallet_req_bounds",
        ),
        sa.CheckConstraint(
            f"wallet_granted_seconds >= 0 AND wallet_granted_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_focus_reward_settlements_wallet_grant_bounds",
        ),
        sa.CheckConstraint(
            f"cap_forfeited_seconds >= 0 AND cap_forfeited_seconds <= {_FROZEN_INT32_MAX}",
            name="ck_focus_reward_settlements_cap_forfeit_bounds",
        ),
        sa.CheckConstraint(
            "gross_reward_seconds = debt_repaid_seconds + wallet_requested_seconds",
            name="ck_focus_reward_settlements_gross_sum",
        ),
        sa.CheckConstraint(
            "wallet_requested_seconds = wallet_granted_seconds + cap_forfeited_seconds",
            name="ck_focus_reward_settlements_wallet_sum",
        ),
        sa.ForeignKeyConstraint(
            ["focus_session_id"],
            ["focus_sessions.id"],
            name="fk_focus_reward_settlements_session",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("focus_session_id", name="uq_focus_reward_settlements_session"),
    )

    # 6. debt_repayment_allocations
    op.create_table(
        "debt_repayment_allocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("debt_lot_id", sa.Uuid(), nullable=False),
        sa.Column("seconds_repaid", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"seconds_repaid > 0 AND seconds_repaid <= {_FROZEN_INT32_MAX}",
            name="ck_debt_repayment_alloc_secs",
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id"],
            ["focus_reward_settlements.id"],
            name="fk_debt_repayment_alloc_settlement",
        ),
        sa.ForeignKeyConstraint(
            ["debt_lot_id"],
            ["debt_lots.id"],
            name="fk_debt_repayment_alloc_debt_lot",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "settlement_id",
            "debt_lot_id",
            name="uq_debt_repayment_alloc_settlement_lot",
        ),
    )
    op.create_index(
        "ix_debt_repayment_alloc_lot",
        "debt_repayment_allocations",
        ["debt_lot_id"],
        unique=False,
    )

    # 7. Evolve entertainment_session_leases
    with op.batch_alter_table("entertainment_session_leases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("extension_authorization_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_entertainment_leases_ext_auth",
            "extension_authorizations",
            ["extension_authorization_id"],
            ["id"],
        )
        batch_op.create_check_constraint(
            "ck_entertainment_leases_entitlement_auth",
            _LEASE_ENTITLEMENT_AUTH_SQL,
        )
        batch_op.create_index(
            "ix_entertainment_leases_ext_auth",
            ["extension_authorization_id"],
            unique=False,
        )
    _ensure_lease_partial_indexes(bind)

    # 8. Evolve entertainment_lease_reports outcome constraints to support 'settled_debt'
    with op.batch_alter_table("entertainment_lease_reports", schema=None) as batch_op:
        batch_op.drop_constraint("ck_lease_reports_outcome", type_="check")
        batch_op.drop_constraint("ck_lease_reports_outcome_consistency", type_="check")
        batch_op.create_check_constraint("ck_lease_reports_outcome", _NEW_OUTCOME_SQL)
        batch_op.create_check_constraint(
            "ck_lease_reports_outcome_consistency", _NEW_OUTCOME_CONSISTENCY_SQL
        )

    _verify_stage32_new_partial_indexes(bind)


def downgrade() -> None:
    """Safely revert Stage 3.2 schema only when zero Stage 3.2 artifacts exist."""
    if context.is_offline_mode():
        raise RuntimeError(
            "Downgrading 0006_debt_accounting_and_extensions requires online execution "
            "to verify no Stage 3.2 policy, extension, lease, report, debt, or settlement "
            "data would be lost."
        )

    bind = op.get_bind()

    policy_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM entertainment_policies")
    ).scalar_one()
    request_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM entertainment_extension_requests")
    ).scalar_one()
    auth_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM extension_authorizations")
    ).scalar_one()
    debt_lot_count = bind.execute(sa.text("SELECT COUNT(*) FROM debt_lots")).scalar_one()
    settlement_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM focus_reward_settlements")
    ).scalar_one()
    repayment_alloc_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM debt_repayment_allocations")
    ).scalar_one()
    ext_lease_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM entertainment_session_leases "
            "WHERE entitlement_type = 'extension' OR extension_authorization_id IS NOT NULL"
        )
    ).scalar_one()
    ext_report_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM entertainment_lease_reports "
            "WHERE settlement_outcome = 'settled_debt' "
            "OR lease_id IN ("
            "SELECT id FROM entertainment_session_leases "
            "WHERE entitlement_type = 'extension' OR extension_authorization_id IS NOT NULL"
            ")"
        )
    ).scalar_one()

    if (
        policy_count
        or request_count
        or auth_count
        or debt_lot_count
        or settlement_count
        or repayment_alloc_count
        or ext_lease_count
        or ext_report_count
    ):
        raise RuntimeError(
            "Cannot downgrade 0006_debt_accounting_and_extensions: existing Stage 3.2 "
            f"artifacts detected (policies={policy_count}, requests={request_count}, "
            f"authorizations={auth_count}, debt_lots={debt_lot_count}, "
            f"settlements={settlement_count}, repayment_allocations={repayment_alloc_count}, "
            f"extension_leases={ext_lease_count}, extension_reports={ext_report_count}). "
            "Refusing destructive downgrade."
        )

    _verify_lease_partial_indexes(bind, allow_missing=False)

    # Revert entertainment_lease_reports constraints to 0005 definitions
    with op.batch_alter_table("entertainment_lease_reports", schema=None) as batch_op:
        batch_op.drop_constraint("ck_lease_reports_outcome", type_="check")
        batch_op.drop_constraint("ck_lease_reports_outcome_consistency", type_="check")
        batch_op.create_check_constraint("ck_lease_reports_outcome", _OLD_OUTCOME_SQL)
        batch_op.create_check_constraint(
            "ck_lease_reports_outcome_consistency", _OLD_OUTCOME_CONSISTENCY_SQL
        )

    # Revert entertainment_session_leases
    with op.batch_alter_table("entertainment_session_leases", schema=None) as batch_op:
        batch_op.drop_index("ix_entertainment_leases_ext_auth")
        batch_op.drop_constraint("ck_entertainment_leases_entitlement_auth", type_="check")
        batch_op.drop_constraint("fk_entertainment_leases_ext_auth", type_="foreignkey")
        batch_op.drop_column("extension_authorization_id")
    _ensure_lease_partial_indexes(bind)

    # Drop Stage 3.2 tables in reverse dependency order
    op.drop_index("ix_debt_repayment_alloc_lot", table_name="debt_repayment_allocations")
    op.drop_table("debt_repayment_allocations")

    op.drop_table("focus_reward_settlements")

    op.drop_index("ix_debt_lots_auth", table_name="debt_lots")
    op.drop_index("ix_debt_lots_fifo", table_name="debt_lots")
    op.drop_table("debt_lots")

    op.drop_index("ix_extension_authorizations_session", table_name="extension_authorizations")
    op.drop_index(
        "uq_ext_auth_single_active_per_session",
        table_name="extension_authorizations",
        sqlite_where=sa.text("status = 'active'"),
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("extension_authorizations")

    op.drop_index("ix_ext_requests_session", table_name="entertainment_extension_requests")
    op.drop_table("entertainment_extension_requests")

    op.drop_index(
        "uq_entertainment_policies_single_active",
        table_name="entertainment_policies",
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = true"),
    )
    op.drop_table("entertainment_policies")
