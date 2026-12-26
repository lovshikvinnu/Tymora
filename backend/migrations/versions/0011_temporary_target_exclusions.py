"""temporary_target_exclusions

Revision ID: 0011_temporary_target_exclusions
Revises: 0010_enforcement_preferences
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "0011_temporary_target_exclusions"
down_revision: Union[str, Sequence[str], None] = "0010_enforcement_preferences"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _preflight(bind: sa.Connection) -> None:
    """Verify SQLite prerequisites and existing FK integrity before schema mutation."""
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Migration 0011 is SQLite-only; refusing to run on another dialect.")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Migration 0011 preflight: existing foreign-key violations detected: "
            f"{violations!r}"
        )


def _preflight_downgrade(bind: sa.Connection) -> None:
    """Refuse a destructive downgrade once exclusion or audit history exists."""
    exclusion_count = int(
        bind.execute(sa.text("SELECT COUNT(*) FROM target_temporary_exclusions")).scalar_one()
    )
    audit_count = int(
        bind.execute(sa.text("SELECT COUNT(*) FROM target_exclusion_audits")).scalar_one()
    )
    if exclusion_count > 0 or audit_count > 0:
        raise RuntimeError(
            "Cannot downgrade 0011_temporary_target_exclusions: "
            f"exclusion/audit history would be destroyed (exclusions={exclusion_count}, audits={audit_count})."
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0011 is online-only and cannot run in Alembic offline mode.")
    bind = op.get_bind()
    _preflight(bind)

    op.create_table(
        "target_temporary_exclusions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("device_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_key", sa.String(255), nullable=False),
        sa.Column("target_display_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restoration_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restoration_reason", sa.String(24), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusions_status",
        ),
        sa.CheckConstraint("duration_seconds = 1800", name="ck_target_exclusions_duration"),
        sa.CheckConstraint(
            "length(trim(target_key)) BETWEEN 1 AND 255",
            name="ck_target_exclusions_target_key",
        ),
        sa.CheckConstraint(
            "length(trim(target_display_name)) BETWEEN 1 AND 120",
            name="ck_target_exclusions_target_display_name",
        ),
        sa.CheckConstraint("version >= 1", name="ck_target_exclusions_version"),
        sa.CheckConstraint(
            "restoration_reason IS NULL OR restoration_reason IN ('early_restore', 'expired')",
            name="ck_target_exclusions_restoration_reason",
        ),
        sa.CheckConstraint(
            "end_reason IS NULL OR end_reason IN ('early_restore', 'expired', 'target_removed', 'target_disabled')",
            name="ck_target_exclusions_end_reason",
        ),
        sa.CheckConstraint(
            "(effective_at IS NULL AND expires_at IS NULL) OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND expires_at > effective_at)",
            name="ck_target_exclusions_effective_pair",
        ),
        sa.CheckConstraint(
            "status != 'pending_activation' OR "
            "(effective_at IS NULL AND expires_at IS NULL AND restoration_requested_at IS NULL "
            "AND restoration_reason IS NULL AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_pending_activation_ts",
        ),
        sa.CheckConstraint(
            "status != 'active' OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND restoration_requested_at IS NULL "
            "AND restoration_reason IS NULL AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_active_ts",
        ),
        sa.CheckConstraint(
            "status != 'pending_restoration' OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND restoration_requested_at IS NOT NULL "
            "AND restoration_reason IN ('early_restore', 'expired') AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_pending_restoration_ts",
        ),
        sa.CheckConstraint(
            "status NOT IN ('ended_early', 'expired', 'cancelled') OR "
            "(ended_at IS NOT NULL AND end_reason IS NOT NULL)",
            name="ck_target_exclusions_terminal_ts",
        ),
        sa.CheckConstraint(
            "status != 'ended_early' OR end_reason = 'early_restore'",
            name="ck_target_exclusions_ended_early_reason",
        ),
        sa.CheckConstraint(
            "status != 'expired' OR (effective_at IS NOT NULL AND expires_at IS NOT NULL AND end_reason = 'expired')",
            name="ck_target_exclusions_expired_reason",
        ),
        sa.CheckConstraint(
            "status != 'cancelled' OR end_reason IN ('target_removed', 'target_disabled')",
            name="ck_target_exclusions_cancelled_reason",
        ),
    )
    op.create_index(
        "uq_target_exclusions_single_non_terminal",
        "target_temporary_exclusions",
        ["device_id", "target_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('pending_activation', 'active', 'pending_restoration')"),
    )
    op.create_index(
        "ix_target_exclusions_device_status",
        "target_temporary_exclusions",
        ["device_id", "status"],
    )
    op.create_index(
        "ix_target_exclusions_device_target",
        "target_temporary_exclusions",
        ["device_id", "target_id", "requested_at"],
    )

    op.create_table(
        "target_exclusion_audits",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("exclusion_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("device_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_key", sa.String(255), nullable=False),
        sa.Column("target_display_name", sa.String(120), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("previous_status", sa.String(24), nullable=True),
        sa.Column("new_status", sa.String(24), nullable=False),
        sa.Column("actor_reference", sa.String(120), nullable=False),
        sa.Column("operation", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.Column("request_hash", sa.String(64), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["exclusion_id"], ["target_temporary_exclusions.id"]),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "event_type IN ('requested_pending', 'activated', 'restoration_requested', "
            "'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_event_type",
        ),
        sa.CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_prev_status",
        ),
        sa.CheckConstraint(
            "new_status IN ('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_new_status",
        ),
        sa.CheckConstraint(
            "length(trim(actor_reference)) BETWEEN 1 AND 120",
            name="ck_target_exclusion_audits_actor",
        ),
        sa.CheckConstraint(
            "length(trim(target_key)) BETWEEN 1 AND 255",
            name="ck_target_exclusion_audits_target_key",
        ),
        sa.CheckConstraint(
            "length(trim(target_display_name)) BETWEEN 1 AND 120",
            name="ck_target_exclusion_audits_target_display_name",
        ),
        sa.CheckConstraint(
            "(operation IS NULL AND idempotency_key IS NULL AND request_hash IS NULL) OR "
            "(operation IS NOT NULL AND operation IN ('target_exclusion_create', 'target_exclusion_restore') "
            "AND idempotency_key IS NOT NULL AND length(trim(idempotency_key)) BETWEEN 1 AND 64 "
            "AND request_hash IS NOT NULL AND length(request_hash) = 64 "
            "AND request_hash NOT GLOB '*[^0-9a-f]*')",
            name="ck_target_exclusion_audits_idempotency_tuple",
        ),
    )
    op.create_index(
        "ix_target_exclusion_audits_exclusion_occurred",
        "target_exclusion_audits",
        ["exclusion_id", "occurred_at"],
    )
    op.create_index(
        "ix_target_exclusion_audits_device_occurred",
        "target_exclusion_audits",
        ["device_id", "occurred_at"],
    )
    op.create_index(
        "ix_target_exclusion_audits_op_idempotency",
        "target_exclusion_audits",
        ["operation", "idempotency_key"],
    )
    # Enforce database-level append-only immutability on target_exclusion_audits.
    op.execute(
        sa.text(
            "CREATE TRIGGER trg_target_exclusion_audits_no_update "
            "BEFORE UPDATE ON target_exclusion_audits "
            "BEGIN "
            "SELECT RAISE(ABORT, 'target_exclusion_audits is append-only; UPDATE is prohibited'); "
            "END"
        )
    )
    op.execute(
        sa.text(
            "CREATE TRIGGER trg_target_exclusion_audits_no_delete "
            "BEFORE DELETE ON target_exclusion_audits "
            "BEGIN "
            "SELECT RAISE(ABORT, 'target_exclusion_audits is append-only; DELETE is prohibited'); "
            "END"
        )
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0011 is online-only and cannot run in Alembic offline mode.")
    _preflight_downgrade(op.get_bind())
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_target_exclusion_audits_no_update"))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_target_exclusion_audits_no_delete"))
    op.drop_index("ix_target_exclusion_audits_op_idempotency", table_name="target_exclusion_audits")
    op.drop_index("ix_target_exclusion_audits_device_occurred", table_name="target_exclusion_audits")
    op.drop_index("ix_target_exclusion_audits_exclusion_occurred", table_name="target_exclusion_audits")
    op.drop_table("target_exclusion_audits")
    op.drop_index("ix_target_exclusions_device_target", table_name="target_temporary_exclusions")
    op.drop_index("ix_target_exclusions_device_status", table_name="target_temporary_exclusions")
    op.drop_index("uq_target_exclusions_single_non_terminal", table_name="target_temporary_exclusions")
    op.drop_table("target_temporary_exclusions")
