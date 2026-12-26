"""device_management_audits

Revision ID: 0008_device_management_audits
Revises: 0007_stage_3_3_agent_commands_and_recovery
Create Date: 2026-12-26

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "0008_device_management_audits"
down_revision: Union[str, Sequence[str], None] = "0007_stage_3_3_agent_commands_and_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _preflight(bind: sa.Connection) -> None:
    """Verify SQLite prerequisites and existing FK integrity before schema mutation."""
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Migration 0008 is SQLite-only; refusing to run on another dialect.")
    inspector = sa.inspect(bind)
    if not inspector.has_table("enforcement_devices"):
        raise RuntimeError(
            "Migration 0008 preflight: required table 'enforcement_devices' is missing."
        )
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Migration 0008 preflight: existing foreign-key violations detected: "
            f"{violations!r}"
        )


def _preflight_downgrade(bind: sa.Connection) -> None:
    """Refuse a destructive downgrade once any device management audit rows exist."""
    count = int(
        bind.execute(sa.text("SELECT COUNT(*) FROM device_management_audits")).scalar_one()
    )
    if count:
        raise RuntimeError(
            "Cannot downgrade 0008_device_management_audits: "
            f"device management audit data would be destroyed (device_management_audits={count})."
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0008 is online-only and cannot run in Alembic offline mode.")
    _preflight(op.get_bind())

    op.create_table(
        "device_management_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("previous_display_name", sa.String(120), nullable=False),
        sa.Column("new_display_name", sa.String(120), nullable=False),
        sa.Column("actor_reference", sa.String(120), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('display_name_changed')",
            name="ck_device_management_audits_action",
        ),
        sa.CheckConstraint(
            "length(trim(previous_display_name)) BETWEEN 1 AND 120",
            name="ck_device_management_audits_prev_name",
        ),
        sa.CheckConstraint(
            "length(trim(new_display_name)) BETWEEN 1 AND 120",
            name="ck_device_management_audits_new_name",
        ),
        sa.CheckConstraint(
            "length(trim(actor_reference)) BETWEEN 1 AND 120",
            name="ck_device_management_audits_actor",
        ),
        sa.CheckConstraint(
            "length(trim(idempotency_key)) BETWEEN 1 AND 64",
            name="ck_device_management_audits_idempotency_key",
        ),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_device_management_audits_idempotency",
        ),
    )
    op.create_index(
        "ix_device_management_audits_device_created",
        "device_management_audits",
        ["device_id", "created_at"],
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0008 is online-only and cannot run in Alembic offline mode.")
    _preflight_downgrade(op.get_bind())
    op.drop_index(
        "ix_device_management_audits_device_created",
        table_name="device_management_audits",
    )
    op.drop_table("device_management_audits")
