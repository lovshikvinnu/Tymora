"""stage_3_3_agent_commands_and_recovery

Revision ID: 0007_stage_3_3_agent_commands_and_recovery
Revises: 0006_debt_accounting_and_extensions
Create Date: 2026-12-24

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "0007_stage_3_3_agent_commands_and_recovery"
down_revision: Union[str, Sequence[str], None] = "0006_debt_accounting_and_extensions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INT32_MAX = 2147483647


def _preflight(bind: sa.Connection) -> None:
    """Reject known-invalid historical state before any schema mutation."""
    if bind.dialect.name != "sqlite":
        raise RuntimeError("Migration 0007 is SQLite-only; refusing to run on another dialect.")
    required = {
        "entertainment_sessions": {"id", "status"},
        "entertainment_session_leases": {"id", "entertainment_session_id", "sequence_number"},
    }
    inspector = sa.inspect(bind)
    for table, expected in required.items():
        if not inspector.has_table(table):
            raise RuntimeError(f"Migration 0007 preflight: required table '{table}' is missing.")
        actual = {column["name"] for column in inspector.get_columns(table)}
        missing = expected - actual
        if missing:
            raise RuntimeError(
                f"Migration 0007 preflight: table '{table}' is missing columns {sorted(missing)}."
            )

    overflow = bind.execute(
        sa.text(
            "SELECT id, sequence_number FROM entertainment_session_leases "
            "WHERE sequence_number < 1 OR sequence_number > :maximum LIMIT 1"
        ),
        {"maximum": _INT32_MAX},
    ).first()
    if overflow is not None:
        raise RuntimeError(
            "Migration 0007 preflight: historical entertainment lease sequence is outside "
            f"the supported 1..{_INT32_MAX} range (lease={overflow[0]!s}, sequence={overflow[1]!r})."
        )

    orphan = bind.execute(
        sa.text(
            "SELECT l.id FROM entertainment_session_leases AS l "
            "LEFT JOIN entertainment_sessions AS s ON s.id = l.entertainment_session_id "
            "WHERE s.id IS NULL LIMIT 1"
        )
    ).first()
    if orphan is not None:
        raise RuntimeError(
            "Migration 0007 preflight: historical lease references a missing session "
            f"(lease={orphan[0]!s}); refusing to alter the schema."
        )

    # Validate all pre-existing FK relationships before the migration changes the schema.
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            "Migration 0007 preflight: existing foreign-key violations detected: "
            f"{violations!r}"
        )


def _preflight_downgrade(bind: sa.Connection) -> None:
    """Refuse a destructive downgrade once any Stage 3.3 records have been written."""
    new_tables = (
        "enforcement_devices",
        "enforcement_enrollment_tokens",
        "device_credential_audits",
        "enforcement_targets",
        "enforcement_target_snapshots",
        "session_commands",
        "session_command_events",
        "lease_recovery_audits",
        "device_request_nonces",
    )
    populated: list[str] = []
    for table in new_tables:
        count = int(bind.execute(sa.text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
        if count:
            populated.append(f"{table}={count}")

    for table, columns in {
        "entertainment_sessions": ("device_id",),
        "entertainment_session_leases": (
            "device_id", "target_snapshot_id", "target_snapshot_hash", "signing_key_id", "contract_version"
        ),
    }.items():
        for column in columns:
            count = int(
                bind.execute(
                    sa.text(f'SELECT COUNT(*) FROM "{table}" WHERE "{column}" IS NOT NULL')
                ).scalar_one()
            )
            if count:
                populated.append(f"{table}.{column}={count}")

    if populated:
        raise RuntimeError(
            "Cannot downgrade 0007_stage_3_3_agent_commands_and_recovery: "
            "Stage 3.3 data would be destroyed (" + ", ".join(populated) + ")."
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0007 is online-only and cannot run in Alembic offline mode.")
    bind = op.get_bind()
    _preflight(bind)

    # Device table precedes all device FKs. Credentials are ciphertext only.
    op.create_table(
        "enforcement_devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("credential_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("credential_key_id", sa.String(64), nullable=False),
        sa.Column("credential_version", sa.Integer(), nullable=False),
        sa.Column("replaced_device_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(20), nullable=True),
        sa.Column("target_version", sa.Integer(), nullable=False),
        sa.Column("target_hash", sa.String(64), nullable=False),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_enforcement_devices_status"),
        sa.CheckConstraint("credential_version >= 1", name="ck_enforcement_devices_credential_version"),
        sa.CheckConstraint("replaced_device_id IS NULL OR replaced_device_id != id", name="ck_enforcement_devices_not_self_replaced"),
        sa.CheckConstraint("length(trim(display_name)) BETWEEN 1 AND 120", name="ck_enforcement_devices_display_name"),
        sa.CheckConstraint("(status = 'active' AND revoked_at IS NULL AND revoke_reason IS NULL) OR (status = 'revoked' AND revoked_at IS NOT NULL AND revoke_reason IN ('decommission', 'compromise'))", name="ck_enforcement_devices_revocation_consistency"),
        sa.CheckConstraint("revoke_reason IS NULL OR revoke_reason IN ('decommission', 'compromise')", name="ck_enforcement_devices_revoke_reason"),
        sa.CheckConstraint("target_version >= 0", name="ck_enforcement_devices_target_version"),
        sa.CheckConstraint("length(target_hash) = 64 AND target_hash NOT GLOB '*[^0-9a-f]*'", name="ck_enforcement_devices_target_hash"),
        sa.ForeignKeyConstraint(["replaced_device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "enforcement_enrollment_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("token_verifier", sa.String(64), nullable=False),
        sa.Column("replaces_device_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redeemed_device_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=False),
        sa.CheckConstraint("expires_at > created_at", name="ck_enrollment_tokens_expiry"),
        sa.CheckConstraint("(redeemed_at IS NULL AND redeemed_device_id IS NULL) OR (redeemed_at IS NOT NULL AND redeemed_device_id IS NOT NULL)", name="ck_enrollment_tokens_redemption_pair"),
        sa.CheckConstraint("length(token_verifier) = 64 AND token_verifier NOT GLOB '*[^0-9a-f]*'", name="ck_enrollment_tokens_verifier_hex"),
        sa.CheckConstraint("length(trim(created_by)) >= 1", name="ck_enrollment_tokens_created_by"),
        sa.ForeignKeyConstraint(["replaces_device_id"], ["enforcement_devices.id"]),
        sa.ForeignKeyConstraint(["redeemed_device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_verifier", name="uq_enforcement_enrollment_tokens_token_verifier"),
    )

    op.create_table(
        "device_credential_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("replaced_device_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("credential_version", sa.Integer(), nullable=False),
        sa.Column("actor_reference", sa.String(120), nullable=False),
        sa.Column("review_note", sa.String(1000), nullable=True),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('enrollment', 're-enrollment', 'revocation')", name="ck_device_credential_audits_action"),
        sa.CheckConstraint("credential_version >= 1", name="ck_device_credential_audits_version"),
        sa.CheckConstraint("length(trim(actor_reference)) >= 1", name="ck_device_credential_audits_actor"),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.ForeignKeyConstraint(["replaced_device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_device_credential_audits_idempotency"),
    )
    op.create_index("ix_device_credential_audits_device_created", "device_credential_audits", ["device_id", "created_at"])

    op.create_table(
        "enforcement_targets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("target_key", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("force_terminate", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(trim(target_key)) BETWEEN 1 AND 255", name="ck_enforcement_targets_key"),
        sa.CheckConstraint("length(trim(display_name)) BETWEEN 1 AND 120", name="ck_enforcement_targets_display_name"),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_enforcement_targets_enabled"),
        sa.CheckConstraint("force_terminate IN (0, 1)", name="ck_enforcement_targets_force_terminate"),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "target_key", name="uq_enforcement_targets_device_key"),
    )
    op.create_index("ix_enforcement_targets_device_enabled", "enforcement_targets", ["device_id", "enabled"])

    op.create_table(
        "enforcement_target_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("canonical_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_target_snapshots_version"),
        sa.CheckConstraint("length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*'", name="ck_target_snapshots_hash"),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "version", name="uq_target_snapshots_device_version"),
    )
    op.create_index("ix_target_snapshots_device_hash", "enforcement_target_snapshots", ["device_id", "hash"])

    # SQLite cannot ALTER ADD CONSTRAINT through Alembic's normal operation.  Raw
    # ADD COLUMN ... REFERENCES is supported with FK enforcement disabled by env.py
    # and preserves the pre-existing expression/partial indexes byte-for-byte.
    bind.exec_driver_sql(
        "ALTER TABLE entertainment_sessions ADD COLUMN device_id CHAR(32) "
        "REFERENCES enforcement_devices (id)"
    )
    bind.exec_driver_sql(
        "ALTER TABLE entertainment_session_leases ADD COLUMN device_id CHAR(32) "
        "REFERENCES enforcement_devices (id)"
    )
    bind.exec_driver_sql(
        "ALTER TABLE entertainment_session_leases ADD COLUMN target_snapshot_id CHAR(32) "
        "REFERENCES enforcement_target_snapshots (id)"
    )
    bind.exec_driver_sql(
        "ALTER TABLE entertainment_session_leases ADD COLUMN target_snapshot_hash VARCHAR(64) "
        "CONSTRAINT ck_entertainment_leases_target_snapshot_hash "
        "CHECK (target_snapshot_hash IS NULL OR (length(target_snapshot_hash) = 64 AND target_snapshot_hash NOT GLOB '*[^0-9a-f]*'))"
    )
    op.add_column("entertainment_session_leases", sa.Column("signing_key_id", sa.String(64), nullable=True))
    op.add_column("entertainment_session_leases", sa.Column("contract_version", sa.Integer(), nullable=True))

    op.create_table(
        "session_commands",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entertainment_session_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("lease_id", sa.Uuid(), nullable=True),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("command_type", sa.String(8), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.String(64), nullable=True),
        sa.CheckConstraint("sequence_number BETWEEN 1 AND 2147483647", name="ck_session_commands_sequence"),
        sa.CheckConstraint("command_type IN ('pause', 'stop')", name="ck_session_commands_type"),
        sa.CheckConstraint("status IN ('pending', 'acknowledged', 'recovery_required', 'completed', 'waived', 'superseded')", name="ck_session_commands_status"),
        sa.CheckConstraint("length(trim(idempotency_key)) BETWEEN 1 AND 64", name="ck_session_commands_idempotency_key"),
        sa.CheckConstraint("length(request_hash) = 64 AND request_hash NOT GLOB '*[^0-9a-f]*'", name="ck_session_commands_request_hash"),
        sa.CheckConstraint("status NOT IN ('acknowledged', 'completed') OR acknowledged_at IS NOT NULL", name="ck_session_commands_acknowledged_at"),
        sa.CheckConstraint("(status = 'completed' AND completed_at IS NOT NULL) OR (status != 'completed' AND completed_at IS NULL)", name="ck_session_commands_completed_at"),
        sa.CheckConstraint("(status IN ('pending', 'acknowledged', 'recovery_required') AND resolved_at IS NULL) OR (status IN ('completed', 'waived', 'superseded') AND resolved_at IS NOT NULL)", name="ck_session_commands_resolved_at"),
        sa.ForeignKeyConstraint(["entertainment_session_id"], ["entertainment_sessions.id"]),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.ForeignKeyConstraint(["lease_id"], ["entertainment_session_leases.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entertainment_session_id", "sequence_number", name="uq_session_commands_session_sequence"),
        sa.UniqueConstraint("entertainment_session_id", "idempotency_key", name="uq_session_commands_session_idempotency"),
    )
    op.create_index("uq_session_commands_single_unresolved", "session_commands", ["entertainment_session_id"], unique=True, sqlite_where=sa.text("status IN ('pending', 'acknowledged', 'recovery_required')"))
    op.create_index("ix_session_commands_device_status", "session_commands", ["device_id", "status"])

    op.create_table(
        "session_command_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("command_id", sa.Uuid(), nullable=False),
        sa.Column("event_sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_class", sa.String(64), nullable=False),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.CheckConstraint("event_sequence BETWEEN 1 AND 2147483647", name="ck_session_command_events_sequence"),
        sa.CheckConstraint("event_type IN ('created', 'delivered', 'acknowledged', 'retry', 'deadline_elapsed', 'completion_received', 'failed', 'superseded', 'waived')", name="ck_session_command_events_type"),
        sa.CheckConstraint("length(trim(actor_class)) BETWEEN 1 AND 64", name="ck_session_command_events_actor"),
        sa.ForeignKeyConstraint(["command_id"], ["session_commands.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("command_id", "event_sequence", name="uq_session_command_events_command_sequence"),
    )
    op.create_index("ix_session_command_events_command_occurred", "session_command_events", ["command_id", "occurred_at"])

    op.create_table(
        "lease_recovery_audits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entertainment_session_id", sa.Uuid(), nullable=False),
        sa.Column("lease_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("command_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("target_action", sa.String(8), nullable=True),
        sa.Column("entitlement_type", sa.String(20), nullable=False),
        sa.Column("previous_lease_status", sa.String(24), nullable=False),
        sa.Column("final_lease_status", sa.String(24), nullable=False),
        sa.Column("review_note", sa.String(1000), nullable=False),
        sa.Column("actor_reference", sa.String(120), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('evidence_reconciled', 'owner_waiver')", name="ck_lease_recovery_audits_action"),
        sa.CheckConstraint("target_action IS NULL OR target_action IN ('pause', 'stop')", name="ck_lease_recovery_audits_target_action"),
        sa.CheckConstraint("(action = 'owner_waiver' AND target_action IS NOT NULL AND target_action IN ('pause', 'stop')) OR (action = 'evidence_reconciled' AND target_action IS NULL)", name="ck_lease_recovery_audits_action_target_consistency"),
        sa.CheckConstraint("entitlement_type IN ('wallet', 'extension')", name="ck_lease_recovery_audits_entitlement_type"),
        sa.CheckConstraint("length(trim(review_note)) BETWEEN 1 AND 1000", name="ck_lease_recovery_audits_review_note"),
        sa.CheckConstraint("length(trim(actor_reference)) BETWEEN 1 AND 120", name="ck_lease_recovery_audits_actor"),
        sa.ForeignKeyConstraint(["entertainment_session_id"], ["entertainment_sessions.id"]),
        sa.ForeignKeyConstraint(["lease_id"], ["entertainment_session_leases.id"]),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.ForeignKeyConstraint(["command_id"], ["session_commands.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_lease_recovery_audits_idempotency"),
        sa.UniqueConstraint("lease_id", name="uq_lease_recovery_audits_lease"),
    )
    op.create_index("ix_lease_recovery_audits_lease", "lease_recovery_audits", ["lease_id", "created_at"])
    op.create_index("ix_lease_recovery_audits_session", "lease_recovery_audits", ["entertainment_session_id", "created_at"])

    op.create_table(
        "device_request_nonces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("request_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(trim(nonce)) BETWEEN 1 AND 64", name="ck_device_request_nonces_nonce"),
        sa.CheckConstraint("expires_at > created_at", name="ck_device_request_nonces_expiry"),
        sa.ForeignKeyConstraint(["device_id"], ["enforcement_devices.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "nonce", name="uq_device_request_nonces_device_nonce"),
    )
    op.create_index("ix_device_request_nonces_expires_at", "device_request_nonces", ["expires_at"])


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Migration 0007 is online-only and cannot run in Alembic offline mode.")
    _preflight_downgrade(op.get_bind())
    op.drop_index("ix_device_request_nonces_expires_at", table_name="device_request_nonces")
    op.drop_table("device_request_nonces")
    op.drop_index("ix_lease_recovery_audits_session", table_name="lease_recovery_audits")
    op.drop_index("ix_lease_recovery_audits_lease", table_name="lease_recovery_audits")
    op.drop_table("lease_recovery_audits")
    op.drop_index("ix_session_command_events_command_occurred", table_name="session_command_events")
    op.drop_table("session_command_events")
    op.drop_index("ix_session_commands_device_status", table_name="session_commands")
    op.drop_index("uq_session_commands_single_unresolved", table_name="session_commands")
    op.drop_table("session_commands")
    bind = op.get_bind()
    bind.exec_driver_sql("ALTER TABLE entertainment_session_leases DROP COLUMN contract_version")
    bind.exec_driver_sql("ALTER TABLE entertainment_session_leases DROP COLUMN signing_key_id")
    bind.exec_driver_sql("ALTER TABLE entertainment_session_leases DROP COLUMN target_snapshot_hash")
    bind.exec_driver_sql("ALTER TABLE entertainment_session_leases DROP COLUMN target_snapshot_id")
    bind.exec_driver_sql("ALTER TABLE entertainment_session_leases DROP COLUMN device_id")
    bind.exec_driver_sql("ALTER TABLE entertainment_sessions DROP COLUMN device_id")
    op.drop_index("ix_target_snapshots_device_hash", table_name="enforcement_target_snapshots")
    op.drop_table("enforcement_target_snapshots")
    op.drop_index("ix_enforcement_targets_device_enabled", table_name="enforcement_targets")
    op.drop_table("enforcement_targets")
    op.drop_index("ix_device_credential_audits_device_created", table_name="device_credential_audits")
    op.drop_table("device_credential_audits")
    op.drop_table("enforcement_enrollment_tokens")
    op.drop_table("enforcement_devices")
