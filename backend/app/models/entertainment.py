"""Entertainment session and segment ORM models."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import POSTGRES_INT32_MAX
from app.core.ids import new_uuid
from app.core.time import utc_now
from app.models.base import Base


class EntertainmentSession(Base):
    """Manually controlled timed entertainment session."""

    __tablename__ = "entertainment_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name="ck_entertainment_sessions_status",
        ),
        CheckConstraint(
            "total_active_seconds >= 0",
            name="ck_entertainment_sessions_active_secs",
        ),
        CheckConstraint(
            "credits_deducted_seconds IS NULL OR credits_deducted_seconds >= 0",
            name="ck_entertainment_sessions_deducted",
        ),
        CheckConstraint(
            "overdraft_seconds IS NULL OR overdraft_seconds >= 0",
            name="ck_entertainment_sessions_overdraft",
        ),
        Index(
            "uq_entertainment_sessions_single_open",
            text("1"),
            unique=True,
            sqlite_where=text("status IN ('active', 'paused')"),
            postgresql_where=text("status IN ('active', 'paused')"),
        ),
        Index("ix_entertainment_sessions_status", "status"),
        Index("ix_entertainment_sessions_started_at", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    activity_label: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_active_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    credits_deducted_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overdraft_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    segments: Mapped[list["EntertainmentSessionSegment"]] = relationship(
        back_populates="entertainment_session",
        cascade="all, delete-orphan",
        order_by="EntertainmentSessionSegment.segment_index",
    )
    leases: Mapped[list["EntertainmentSessionLease"]] = relationship(
        back_populates="entertainment_session",
        cascade="save-update, merge",
        order_by="EntertainmentSessionLease.sequence_number",
    )


class EntertainmentSessionSegment(Base):
    """Continuous active entertainment interval within an entertainment session."""

    __tablename__ = "entertainment_session_segments"
    __table_args__ = (
        CheckConstraint("segment_index >= 1", name="ck_entertainment_segments_index"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_entertainment_segments_duration",
        ),
        UniqueConstraint(
            "entertainment_session_id",
            "segment_index",
            name="uq_entertainment_segment_order",
        ),
        Index(
            "uq_entertainment_segment_single_open",
            "entertainment_session_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    entertainment_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("entertainment_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    entertainment_session: Mapped["EntertainmentSession"] = relationship(back_populates="segments")


class EntertainmentSessionLease(Base):
    """Backend-authoritative bounded entitlement lease for an entertainment session."""

    __tablename__ = "entertainment_session_leases"
    __table_args__ = (
        CheckConstraint("sequence_number >= 1", name="ck_entertainment_leases_seq"),
        CheckConstraint(
            "entitlement_type IN ('wallet', 'extension')",
            name="ck_entertainment_leases_entitlement_type",
        ),
        CheckConstraint(
            "(entitlement_type = 'wallet' AND extension_authorization_id IS NULL) "
            "OR (entitlement_type = 'extension' AND extension_authorization_id IS NOT NULL)",
            name="ck_entertainment_leases_entitlement_auth",
        ),
        CheckConstraint(
            f"authorized_seconds > 0 AND authorized_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_entertainment_leases_authorized_secs",
        ),
        CheckConstraint(
            "status IN ('active', 'unsettled_missing', 'settled', 'cancelled')",
            name="ck_entertainment_leases_status",
        ),
        CheckConstraint(
            "target_snapshot_hash IS NULL OR (length(target_snapshot_hash) = 64 AND target_snapshot_hash NOT GLOB '*[^0-9a-f]*')",
            name="ck_entertainment_leases_target_snapshot_hash",
        ),
        UniqueConstraint(
            "entertainment_session_id",
            "sequence_number",
            name="uq_entertainment_lease_session_seq",
        ),
        Index(
            "uq_entertainment_lease_single_unsettled",
            "entertainment_session_id",
            unique=True,
            sqlite_where=text("status IN ('active', 'unsettled_missing')"),
            postgresql_where=text("status IN ('active', 'unsettled_missing')"),
        ),
        Index(
            "uq_entertainment_lease_res_idempotency",
            "reservation_idempotency_key",
            unique=True,
            sqlite_where=text("reservation_idempotency_key IS NOT NULL"),
            postgresql_where=text("reservation_idempotency_key IS NOT NULL"),
        ),
        Index("ix_entertainment_leases_status", "status"),
        Index("ix_entertainment_leases_ext_auth", "extension_authorization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    device_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_devices.id"), nullable=True)
    target_snapshot_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("enforcement_target_snapshots.id"), nullable=True)
    target_snapshot_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signing_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contract_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entertainment_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("entertainment_sessions.id"), nullable=False
    )
    extension_authorization_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("extension_authorizations.id"), nullable=True
    )
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    entitlement_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="wallet"
    )
    authorized_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    reservation_idempotency_key: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    entertainment_session: Mapped["EntertainmentSession"] = relationship(
        back_populates="leases"
    )
    report: Mapped["EntertainmentLeaseReport | None"] = relationship(
        back_populates="lease", uselist=False, cascade="save-update, merge"
    )


class EntertainmentLeaseReport(Base):
    """Durable idempotent settlement receipt for an entertainment lease (including 0s use)."""

    __tablename__ = "entertainment_lease_reports"
    __table_args__ = (
        CheckConstraint(
            f"reported_active_seconds >= 0 AND reported_active_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_lease_reports_active_secs",
        ),
        CheckConstraint(
            "settlement_outcome IN ('settled_spend', 'settled_zero', 'settled_debt')",
            name="ck_lease_reports_outcome",
        ),
        CheckConstraint(
            "(reported_active_seconds = 0 AND settlement_outcome = 'settled_zero' "
            "AND wallet_transaction_id IS NULL) "
            "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_spend' "
            "AND wallet_transaction_id IS NOT NULL) "
            "OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_debt' "
            "AND wallet_transaction_id IS NULL)",
            name="ck_lease_reports_outcome_consistency",
        ),
        UniqueConstraint("lease_id", name="uq_entertainment_lease_reports_lease"),
        UniqueConstraint(
            "idempotency_key", name="uq_entertainment_lease_reports_idempotency"
        ),
        UniqueConstraint(
            "wallet_transaction_id", name="uq_entertainment_lease_reports_tx"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    lease_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("entertainment_session_leases.id"), nullable=False
    )
    reported_active_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    settlement_outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    wallet_transaction_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("wallet_transactions.id"), nullable=True
    )
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    lease: Mapped["EntertainmentSessionLease"] = relationship(back_populates="report")
