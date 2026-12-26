"""Stage 3.3 device enrollment, enforcement targets, commands, and recovery records."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, LargeBinary, String,
    Text, UniqueConstraint, Uuid, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ids import new_uuid
from app.core.time import utc_now
from app.models.base import Base


class EnforcementDevice(Base):
    __tablename__ = "enforcement_devices"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'revoked')", name="ck_enforcement_devices_status"),
        CheckConstraint("credential_version >= 1", name="ck_enforcement_devices_credential_version"),
        CheckConstraint("replaced_device_id IS NULL OR replaced_device_id != id", name="ck_enforcement_devices_not_self_replaced"),
        CheckConstraint("length(trim(display_name)) BETWEEN 1 AND 120", name="ck_enforcement_devices_display_name"),
        CheckConstraint("(status = 'active' AND revoked_at IS NULL AND revoke_reason IS NULL) OR (status = 'revoked' AND revoked_at IS NOT NULL AND revoke_reason IN ('decommission', 'compromise'))", name="ck_enforcement_devices_revocation_consistency"),
        CheckConstraint("revoke_reason IS NULL OR revoke_reason IN ('decommission', 'compromise')", name="ck_enforcement_devices_revoke_reason"),
        CheckConstraint("target_version >= 0", name="ck_enforcement_devices_target_version"),
        CheckConstraint("length(target_hash) = 64 AND target_hash NOT GLOB '*[^0-9a-f]*'", name="ck_enforcement_devices_target_hash"),
        CheckConstraint("reported_health_state IS NULL OR reported_health_state IN ('healthy', 'recovering', 'needs_attention')", name="ck_enforcement_devices_reported_health_state"),
        CheckConstraint("pending_report_count IS NULL OR pending_report_count BETWEEN 0 AND 100000", name="ck_enforcement_devices_pending_report_count"),
        CheckConstraint("active_target_ids IS NULL OR json_type(active_target_ids) = 'array'", name="ck_enforcement_devices_active_target_ids"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    credential_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    credential_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    replaced_device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    target_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945")
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reported_health_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    pending_report_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_target_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)


class EnforcementEnrollmentToken(Base):
    __tablename__ = "enforcement_enrollment_tokens"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="ck_enrollment_tokens_expiry"),
        CheckConstraint("(redeemed_at IS NULL AND redeemed_device_id IS NULL) OR (redeemed_at IS NOT NULL AND redeemed_device_id IS NOT NULL)", name="ck_enrollment_tokens_redemption_pair"),
        CheckConstraint("length(token_verifier) = 64 AND token_verifier NOT GLOB '*[^0-9a-f]*'", name="ck_enrollment_tokens_verifier_hex"),
        CheckConstraint("length(trim(created_by)) >= 1", name="ck_enrollment_tokens_created_by"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    token_verifier: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    replaces_device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    redeemed_device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)


class DeviceCredentialAudit(Base):
    __tablename__ = "device_credential_audits"
    __table_args__ = (
        CheckConstraint("action IN ('enrollment', 're-enrollment', 'revocation')", name="ck_device_credential_audits_action"),
        CheckConstraint("credential_version >= 1", name="ck_device_credential_audits_version"),
        CheckConstraint("length(trim(actor_reference)) >= 1", name="ck_device_credential_audits_actor"),
        UniqueConstraint("idempotency_key", name="uq_device_credential_audits_idempotency"),
        Index("ix_device_credential_audits_device_created", "device_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    replaced_device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    review_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class DeviceManagementAudit(Base):
    """Append-only audit record for non-credential owner device management actions."""

    __tablename__ = "device_management_audits"
    __table_args__ = (
        CheckConstraint("action IN ('display_name_changed')", name="ck_device_management_audits_action"),
        CheckConstraint("length(trim(previous_display_name)) BETWEEN 1 AND 120", name="ck_device_management_audits_prev_name"),
        CheckConstraint("length(trim(new_display_name)) BETWEEN 1 AND 120", name="ck_device_management_audits_new_name"),
        CheckConstraint("length(trim(actor_reference)) BETWEEN 1 AND 120", name="ck_device_management_audits_actor"),
        CheckConstraint("length(trim(idempotency_key)) BETWEEN 1 AND 64", name="ck_device_management_audits_idempotency_key"),
        UniqueConstraint("idempotency_key", name="uq_device_management_audits_idempotency"),
        Index("ix_device_management_audits_device_created", "device_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    new_display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    actor_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EnforcementTarget(Base):
    __tablename__ = "enforcement_targets"
    __table_args__ = (
        UniqueConstraint("device_id", "target_key", name="uq_enforcement_targets_device_key"),
        CheckConstraint("length(trim(target_key)) BETWEEN 1 AND 255", name="ck_enforcement_targets_key"),
        CheckConstraint("length(trim(display_name)) BETWEEN 1 AND 120", name="ck_enforcement_targets_display_name"),
        CheckConstraint("enabled IN (0, 1)", name="ck_enforcement_targets_enabled"),
        CheckConstraint("force_terminate IN (0, 1)", name="ck_enforcement_targets_force_terminate"),
        Index("ix_enforcement_targets_device_enabled", "device_id", "enabled"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    target_key: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(nullable=False, default=True)
    force_terminate: Mapped[bool] = mapped_column(nullable=False, default=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class EnforcementTargetSnapshot(Base):
    __tablename__ = "enforcement_target_snapshots"
    __table_args__ = (
        UniqueConstraint("device_id", "version", name="uq_target_snapshots_device_version"),
        CheckConstraint("version >= 1", name="ck_target_snapshots_version"),
        CheckConstraint("length(hash) = 64 AND hash NOT GLOB '*[^0-9a-f]*'", name="ck_target_snapshots_hash"),
        Index("ix_target_snapshots_device_hash", "device_id", "hash"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class SessionCommand(Base):
    """Durable owner Pause/Stop command.

    T1 enforces entity-existence FKs only (ON DELETE NO ACTION) to preserve
    nullable historical session/lease bindings and existing Stage 3.1/3.2
    partial/expression indexes without table rebuilds. Cross-row agreement
    (session.device_id == command.device_id == lease.device_id and
    lease.entertainment_session_id == command.entertainment_session_id) MUST
    be enforced transactionally in T4–T7 inside BEGIN IMMEDIATE and verified by
    T7's fail-closed startup integrity scan.
    """

    __tablename__ = "session_commands"
    __table_args__ = (
        CheckConstraint("sequence_number BETWEEN 1 AND 2147483647", name="ck_session_commands_sequence"),
        CheckConstraint("command_type IN ('pause', 'stop')", name="ck_session_commands_type"),
        CheckConstraint("status IN ('pending', 'acknowledged', 'recovery_required', 'completed', 'waived', 'superseded')", name="ck_session_commands_status"),
        CheckConstraint("length(trim(idempotency_key)) BETWEEN 1 AND 64", name="ck_session_commands_idempotency_key"),
        CheckConstraint("length(request_hash) = 64 AND request_hash NOT GLOB '*[^0-9a-f]*'", name="ck_session_commands_request_hash"),
        CheckConstraint("status NOT IN ('acknowledged', 'completed') OR acknowledged_at IS NOT NULL", name="ck_session_commands_acknowledged_at"),
        CheckConstraint("(status = 'completed' AND completed_at IS NOT NULL) OR (status != 'completed' AND completed_at IS NULL)", name="ck_session_commands_completed_at"),
        CheckConstraint("(status IN ('pending', 'acknowledged', 'recovery_required') AND resolved_at IS NULL) OR (status IN ('completed', 'waived', 'superseded') AND resolved_at IS NOT NULL)", name="ck_session_commands_resolved_at"),
        UniqueConstraint("entertainment_session_id", "sequence_number", name="uq_session_commands_session_sequence"),
        UniqueConstraint("entertainment_session_id", "idempotency_key", name="uq_session_commands_session_idempotency"),
        Index("uq_session_commands_single_unresolved", "entertainment_session_id", unique=True, sqlite_where=text("status IN ('pending', 'acknowledged', 'recovery_required')")),
        Index("ix_session_commands_device_status", "device_id", "status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    entertainment_session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("entertainment_sessions.id"), nullable=False)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    lease_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("entertainment_session_leases.id"), nullable=True)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    command_type: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SessionCommandEvent(Base):
    __tablename__ = "session_command_events"
    __table_args__ = (
        CheckConstraint("event_sequence BETWEEN 1 AND 2147483647", name="ck_session_command_events_sequence"),
        CheckConstraint("event_type IN ('created', 'delivered', 'acknowledged', 'retry', 'deadline_elapsed', 'completion_received', 'failed', 'superseded', 'waived')", name="ck_session_command_events_type"),
        CheckConstraint("length(trim(actor_class)) BETWEEN 1 AND 64", name="ck_session_command_events_actor"),
        UniqueConstraint("command_id", "event_sequence", name="uq_session_command_events_command_sequence"),
        Index("ix_session_command_events_command_occurred", "command_id", "occurred_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    command_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("session_commands.id"), nullable=False)
    event_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_class: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)


class LeaseRecoveryAudit(Base):
    """Append-only recovery/waiver audit record.

    T1 enforces entity-existence FKs only (ON DELETE NO ACTION); see
    SessionCommand docstring for the rationale. Cross-row agreement across
    entertainment_session_id, lease_id, device_id, and optional command_id
    MUST be enforced transactionally in T7 inside BEGIN IMMEDIATE and verified
    by T7's fail-closed startup integrity scan.
    """

    __tablename__ = "lease_recovery_audits"
    __table_args__ = (
        CheckConstraint("action IN ('evidence_reconciled', 'owner_waiver')", name="ck_lease_recovery_audits_action"),
        CheckConstraint("target_action IS NULL OR target_action IN ('pause', 'stop')", name="ck_lease_recovery_audits_target_action"),
        CheckConstraint("(action = 'owner_waiver' AND target_action IS NOT NULL AND target_action IN ('pause', 'stop')) OR (action = 'evidence_reconciled' AND target_action IS NULL)", name="ck_lease_recovery_audits_action_target_consistency"),
        CheckConstraint("entitlement_type IN ('wallet', 'extension')", name="ck_lease_recovery_audits_entitlement_type"),
        CheckConstraint("length(trim(review_note)) BETWEEN 1 AND 1000", name="ck_lease_recovery_audits_review_note"),
        CheckConstraint("length(trim(actor_reference)) BETWEEN 1 AND 120", name="ck_lease_recovery_audits_actor"),
        UniqueConstraint("idempotency_key", name="uq_lease_recovery_audits_idempotency"),
        UniqueConstraint("lease_id", name="uq_lease_recovery_audits_lease"),
        Index("ix_lease_recovery_audits_lease", "lease_id", "created_at"),
        Index("ix_lease_recovery_audits_session", "entertainment_session_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    entertainment_session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("entertainment_sessions.id"), nullable=False)
    lease_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("entertainment_session_leases.id"), nullable=False)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    command_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("session_commands.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    target_action: Mapped[str | None] = mapped_column(String(8), nullable=True)
    entitlement_type: Mapped[str] = mapped_column(String(20), nullable=False)
    previous_lease_status: Mapped[str] = mapped_column(String(24), nullable=False)
    final_lease_status: Mapped[str] = mapped_column(String(24), nullable=False)
    review_note: Mapped[str] = mapped_column(String(1000), nullable=False)
    actor_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    resolved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class DeviceRequestNonce(Base):
    __tablename__ = "device_request_nonces"
    __table_args__ = (
        UniqueConstraint("device_id", "nonce", name="uq_device_request_nonces_device_nonce"),
        CheckConstraint("length(trim(nonce)) BETWEEN 1 AND 64", name="ck_device_request_nonces_nonce"),
        CheckConstraint("expires_at > created_at", name="ck_device_request_nonces_expiry"),
        Index("ix_device_request_nonces_expires_at", "expires_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    request_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EnforcementPreferences(Base):
    """Singleton UX enforcement preferences synchronized to enrolled agents (Stage 3.4 PR D)."""

    __tablename__ = "enforcement_preferences"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_enforcement_preferences_singleton_id"),
        CheckConstraint("schema_version = 1", name="ck_enforcement_preferences_schema_version"),
        CheckConstraint("revision >= 1", name="ck_enforcement_preferences_revision"),
        CheckConstraint(
            "exhaustion_mode IN ('close_and_lock', 'close_without_persistent_lock', 'keep_open_during_grace')",
            name="ck_enforcement_preferences_exhaustion_mode",
        ),
        CheckConstraint("save_warning_seconds BETWEEN 0 AND 120", name="ck_enforcement_preferences_save_warning"),
        CheckConstraint("close_wait_seconds BETWEEN 0 AND 120", name="ck_enforcement_preferences_close_wait"),
        CheckConstraint("notify_low_balance IN (0, 1)", name="ck_enforcement_preferences_notify_low_balance"),
        CheckConstraint("notify_exhaustion IN (0, 1)", name="ck_enforcement_preferences_notify_exhaustion"),
        CheckConstraint("notify_save_work IN (0, 1)", name="ck_enforcement_preferences_notify_save_work"),
        CheckConstraint("notify_extension_debt IN (0, 1)", name="ck_enforcement_preferences_notify_extension_debt"),
        CheckConstraint("notify_agent_health IN (0, 1)", name="ck_enforcement_preferences_notify_agent_health"),
        CheckConstraint("notify_connectivity IN (0, 1)", name="ck_enforcement_preferences_notify_connectivity"),
        CheckConstraint("notify_temporary_exclusion IN (0, 1)", name="ck_enforcement_preferences_notify_temporary_exclusion"),
        CheckConstraint("default_extension_seconds BETWEEN 1 AND 900", name="ck_enforcement_preferences_default_extension"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    exhaustion_mode: Mapped[str] = mapped_column(String(36), nullable=False, default="close_and_lock")
    save_warning_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    close_wait_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    notify_low_balance: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_exhaustion: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_save_work: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_extension_debt: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_agent_health: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_connectivity: Mapped[bool] = mapped_column(nullable=False, default=True)
    notify_temporary_exclusion: Mapped[bool] = mapped_column(nullable=False, default=True)
    default_extension_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class TargetTemporaryExclusion(Base):
    """Per-device, fixed 30-minute temporary exclusion for a configured target (Stage 3.4 PR E).

    target_id intentionally has no foreign key so historical records survive target
    replacement/removal in enforcement_targets; target_key and target_display_name
    are immutable identity snapshots captured at request time.
    """

    __tablename__ = "target_temporary_exclusions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusions_status",
        ),
        CheckConstraint("duration_seconds = 1800", name="ck_target_exclusions_duration"),
        CheckConstraint("length(trim(target_key)) BETWEEN 1 AND 255", name="ck_target_exclusions_target_key"),
        CheckConstraint(
            "length(trim(target_display_name)) BETWEEN 1 AND 120",
            name="ck_target_exclusions_target_display_name",
        ),
        CheckConstraint("version >= 1", name="ck_target_exclusions_version"),
        CheckConstraint(
            "restoration_reason IS NULL OR restoration_reason IN ('early_restore', 'expired')",
            name="ck_target_exclusions_restoration_reason",
        ),
        CheckConstraint(
            "end_reason IS NULL OR end_reason IN ('early_restore', 'expired', 'target_removed', 'target_disabled')",
            name="ck_target_exclusions_end_reason",
        ),
        CheckConstraint(
            "(effective_at IS NULL AND expires_at IS NULL) OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND expires_at > effective_at)",
            name="ck_target_exclusions_effective_pair",
        ),
        CheckConstraint(
            "status != 'pending_activation' OR "
            "(effective_at IS NULL AND expires_at IS NULL AND restoration_requested_at IS NULL "
            "AND restoration_reason IS NULL AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_pending_activation_ts",
        ),
        CheckConstraint(
            "status != 'active' OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND restoration_requested_at IS NULL "
            "AND restoration_reason IS NULL AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_active_ts",
        ),
        CheckConstraint(
            "status != 'pending_restoration' OR "
            "(effective_at IS NOT NULL AND expires_at IS NOT NULL AND restoration_requested_at IS NOT NULL "
            "AND restoration_reason IN ('early_restore', 'expired') AND ended_at IS NULL AND end_reason IS NULL)",
            name="ck_target_exclusions_pending_restoration_ts",
        ),
        CheckConstraint(
            "status NOT IN ('ended_early', 'expired', 'cancelled') OR "
            "(ended_at IS NOT NULL AND end_reason IS NOT NULL)",
            name="ck_target_exclusions_terminal_ts",
        ),
        CheckConstraint(
            "status != 'ended_early' OR end_reason = 'early_restore'",
            name="ck_target_exclusions_ended_early_reason",
        ),
        CheckConstraint(
            "status != 'expired' OR (effective_at IS NOT NULL AND expires_at IS NOT NULL AND end_reason = 'expired')",
            name="ck_target_exclusions_expired_reason",
        ),
        CheckConstraint(
            "status != 'cancelled' OR end_reason IN ('target_removed', 'target_disabled')",
            name="ck_target_exclusions_cancelled_reason",
        ),
        Index(
            "uq_target_exclusions_single_non_terminal",
            "device_id",
            "target_id",
            unique=True,
            sqlite_where=text("status IN ('pending_activation', 'active', 'pending_restoration')"),
        ),
        Index("ix_target_exclusions_device_status", "device_id", "status"),
        Index("ix_target_exclusions_device_target", "device_id", "target_id", "requested_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    target_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_key: Mapped[str] = mapped_column(String(255), nullable=False)
    target_display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    restoration_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    restoration_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class TargetExclusionAudit(Base):
    """Append-only audit trail for temporary target exclusion lifecycle transitions (Stage 3.4 PR E).

    Immutability is enforced both in repository/service code and at the SQLite level via
    BEFORE UPDATE / BEFORE DELETE triggers created in Migration 0011.
    Durable idempotency uses (operation, idempotency_key) with a non-unique index paired
    with request_hash so post-7-day cache pruning replays only matching operation/key/
    fingerprint/resource requests and conflicts cleanly instead of raising unique errors.
    """

    __tablename__ = "target_exclusion_audits"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('requested_pending', 'activated', 'restoration_requested', "
            "'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_event_type",
        ),
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_prev_status",
        ),
        CheckConstraint(
            "new_status IN ('pending_activation', 'active', 'pending_restoration', 'ended_early', 'expired', 'cancelled')",
            name="ck_target_exclusion_audits_new_status",
        ),
        CheckConstraint("length(trim(actor_reference)) BETWEEN 1 AND 120", name="ck_target_exclusion_audits_actor"),
        CheckConstraint("length(trim(target_key)) BETWEEN 1 AND 255", name="ck_target_exclusion_audits_target_key"),
        CheckConstraint(
            "length(trim(target_display_name)) BETWEEN 1 AND 120",
            name="ck_target_exclusion_audits_target_display_name",
        ),
        CheckConstraint(
            "(operation IS NULL AND idempotency_key IS NULL AND request_hash IS NULL) OR "
            "(operation IS NOT NULL AND operation IN ('target_exclusion_create', 'target_exclusion_restore') "
            "AND idempotency_key IS NOT NULL AND length(trim(idempotency_key)) BETWEEN 1 AND 64 "
            "AND request_hash IS NOT NULL AND length(request_hash) = 64 "
            "AND request_hash NOT GLOB '*[^0-9a-f]*')",
            name="ck_target_exclusion_audits_idempotency_tuple",
        ),
        Index("ix_target_exclusion_audits_exclusion_occurred", "exclusion_id", "occurred_at"),
        Index("ix_target_exclusion_audits_device_occurred", "device_id", "occurred_at"),
        Index("ix_target_exclusion_audits_op_idempotency", "operation", "idempotency_key"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    exclusion_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("target_temporary_exclusions.id"), nullable=False)
    device_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=False)
    target_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_key: Mapped[str] = mapped_column(String(255), nullable=False)
    target_display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    new_status: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_reference: Mapped[str] = mapped_column(String(120), nullable=False)
    operation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
