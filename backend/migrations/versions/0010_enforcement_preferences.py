"""enforcement_preferences

Revision ID: 0010_enforcement_preferences
Revises: 0009_device_heartbeat_health
Create Date: 2026-12-26

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "0010_enforcement_preferences"
down_revision: Union[str, Sequence[str], None] = "0009_device_heartbeat_health"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _preflight(bind: sa.Connection) -> None:
    """Verify SQLite prerequisites and existing FK integrity before schema mutation."""
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Migration 0010 is SQLite-only; refusing to run on another dialect.")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Migration 0010 preflight: existing foreign-key violations detected: "
            f"{violations!r}"
        )


def _preflight_downgrade(bind: sa.Connection) -> None:
    """Refuse a destructive downgrade once enforcement preferences have been modified."""
    rows = bind.execute(
        sa.text(
            "SELECT id, schema_version, revision, exhaustion_mode, "
            "save_warning_seconds, close_wait_seconds, "
            "notify_low_balance, notify_exhaustion, notify_save_work, "
            "notify_extension_debt, notify_agent_health, notify_connectivity, "
            "notify_temporary_exclusion, default_extension_seconds "
            "FROM enforcement_preferences"
        )
    ).fetchall()
    expected_default = (1, 1, 1, "close_and_lock", 30, 30, 1, 1, 1, 1, 1, 1, 1, 300)
    if len(rows) != 1 or tuple(rows[0]) != expected_default:
        raise RuntimeError(
            "Cannot downgrade 0010_enforcement_preferences: "
            "user-modified enforcement preferences would be destroyed."
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0010 is online-only and cannot run in Alembic offline mode.")
    bind = op.get_bind()
    _preflight(bind)

    op.create_table(
        "enforcement_preferences",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("exhaustion_mode", sa.String(36), nullable=False),
        sa.Column("save_warning_seconds", sa.Integer(), nullable=False),
        sa.Column("close_wait_seconds", sa.Integer(), nullable=False),
        sa.Column("notify_low_balance", sa.Boolean(), nullable=False),
        sa.Column("notify_exhaustion", sa.Boolean(), nullable=False),
        sa.Column("notify_save_work", sa.Boolean(), nullable=False),
        sa.Column("notify_extension_debt", sa.Boolean(), nullable=False),
        sa.Column("notify_agent_health", sa.Boolean(), nullable=False),
        sa.Column("notify_connectivity", sa.Boolean(), nullable=False),
        sa.Column("notify_temporary_exclusion", sa.Boolean(), nullable=False),
        sa.Column("default_extension_seconds", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_enforcement_preferences_singleton_id"),
        sa.CheckConstraint("schema_version = 1", name="ck_enforcement_preferences_schema_version"),
        sa.CheckConstraint("revision >= 1", name="ck_enforcement_preferences_revision"),
        sa.CheckConstraint(
            "exhaustion_mode IN ('close_and_lock', 'close_without_persistent_lock', 'keep_open_during_grace')",
            name="ck_enforcement_preferences_exhaustion_mode",
        ),
        sa.CheckConstraint(
            "save_warning_seconds BETWEEN 0 AND 120",
            name="ck_enforcement_preferences_save_warning",
        ),
        sa.CheckConstraint(
            "close_wait_seconds BETWEEN 0 AND 120",
            name="ck_enforcement_preferences_close_wait",
        ),
        sa.CheckConstraint(
            "notify_low_balance IN (0, 1)",
            name="ck_enforcement_preferences_notify_low_balance",
        ),
        sa.CheckConstraint(
            "notify_exhaustion IN (0, 1)",
            name="ck_enforcement_preferences_notify_exhaustion",
        ),
        sa.CheckConstraint(
            "notify_save_work IN (0, 1)",
            name="ck_enforcement_preferences_notify_save_work",
        ),
        sa.CheckConstraint(
            "notify_extension_debt IN (0, 1)",
            name="ck_enforcement_preferences_notify_extension_debt",
        ),
        sa.CheckConstraint(
            "notify_agent_health IN (0, 1)",
            name="ck_enforcement_preferences_notify_agent_health",
        ),
        sa.CheckConstraint(
            "notify_connectivity IN (0, 1)",
            name="ck_enforcement_preferences_notify_connectivity",
        ),
        sa.CheckConstraint(
            "notify_temporary_exclusion IN (0, 1)",
            name="ck_enforcement_preferences_notify_temporary_exclusion",
        ),
        sa.CheckConstraint(
            "default_extension_seconds BETWEEN 1 AND 900",
            name="ck_enforcement_preferences_default_extension",
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    seeded_at = datetime.now(timezone.utc)
    bind.execute(
        sa.text(
            "INSERT INTO enforcement_preferences ("
            "id, schema_version, revision, exhaustion_mode, "
            "save_warning_seconds, close_wait_seconds, "
            "notify_low_balance, notify_exhaustion, notify_save_work, "
            "notify_extension_debt, notify_agent_health, notify_connectivity, "
            "notify_temporary_exclusion, default_extension_seconds, updated_at"
            ") VALUES ("
            "1, 1, 1, 'close_and_lock', 30, 30, "
            "1, 1, 1, 1, 1, 1, 1, 300, :updated_at"
            ")"
        ),
        {"updated_at": seeded_at},
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0010 is online-only and cannot run in Alembic offline mode.")
    _preflight_downgrade(op.get_bind())
    op.drop_table("enforcement_preferences")
