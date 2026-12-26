"""device_heartbeat_health

Revision ID: 0009_device_heartbeat_health
Revises: 0008_device_management_audits
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "0009_device_heartbeat_health"
down_revision: Union[str, Sequence[str], None] = "0008_device_management_audits"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _preflight(bind: sa.Connection) -> None:
    """Verify SQLite prerequisites and existing FK integrity before schema mutation."""
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Migration 0009 is SQLite-only; refusing to run on another dialect.")
    inspector = sa.inspect(bind)
    if not inspector.has_table("enforcement_devices"):
        raise RuntimeError(
            "Migration 0009 preflight: required table 'enforcement_devices' is missing."
        )
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Migration 0009 preflight: existing foreign-key violations detected: "
            f"{violations!r}"
        )


def _preflight_downgrade(bind: sa.Connection) -> None:
    """Refuse a destructive downgrade once any heartbeat snapshot data has been written."""
    count = int(
        bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM enforcement_devices "
                "WHERE last_heartbeat_at IS NOT NULL "
                "OR reported_health_state IS NOT NULL "
                "OR pending_report_count IS NOT NULL "
                "OR active_target_ids IS NOT NULL"
            )
        ).scalar_one()
    )
    if count:
        raise RuntimeError(
            "Cannot downgrade 0009_device_heartbeat_health: "
            f"device heartbeat snapshot data would be destroyed (devices={count})."
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0009 is online-only and cannot run in Alembic offline mode.")
    bind = op.get_bind()
    _preflight(bind)

    # Column-level CHECK constraints keep ALTER TABLE DROP COLUMN reversible without table rebuilds
    # and preserve all existing enforcement_devices foreign keys and rows.
    op.add_column(
        "enforcement_devices",
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    bind.exec_driver_sql(
        "ALTER TABLE enforcement_devices ADD COLUMN reported_health_state VARCHAR(24) "
        "CONSTRAINT ck_enforcement_devices_reported_health_state "
        "CHECK (reported_health_state IS NULL OR reported_health_state IN ('healthy', 'recovering', 'needs_attention'))"
    )
    bind.exec_driver_sql(
        "ALTER TABLE enforcement_devices ADD COLUMN pending_report_count INTEGER "
        "CONSTRAINT ck_enforcement_devices_pending_report_count "
        "CHECK (pending_report_count IS NULL OR pending_report_count BETWEEN 0 AND 100000)"
    )
    bind.exec_driver_sql(
        "ALTER TABLE enforcement_devices ADD COLUMN active_target_ids JSON "
        "CONSTRAINT ck_enforcement_devices_active_target_ids "
        "CHECK (active_target_ids IS NULL OR json_type(active_target_ids) = 'array')"
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0009 is online-only and cannot run in Alembic offline mode.")
    bind = op.get_bind()
    _preflight_downgrade(bind)
    bind.exec_driver_sql("ALTER TABLE enforcement_devices DROP COLUMN active_target_ids")
    bind.exec_driver_sql("ALTER TABLE enforcement_devices DROP COLUMN pending_report_count")
    bind.exec_driver_sql("ALTER TABLE enforcement_devices DROP COLUMN reported_health_state")
    bind.exec_driver_sql("ALTER TABLE enforcement_devices DROP COLUMN last_heartbeat_at")
