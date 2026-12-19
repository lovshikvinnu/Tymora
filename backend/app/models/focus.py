"""Focus session, segment, and recovery review audit ORM models."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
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


class FocusSession(Base):
    """Manual focus session entity."""

    __tablename__ = "focus_sessions"
    __table_args__ = (
        CheckConstraint(
            "session_mode IN ('manual_online', 'manual_offline')",
            name="ck_focus_sessions_mode",
        ),
        CheckConstraint(
            "verification_status IN ('self_reported')",
            name="ck_focus_sessions_verification",
        ),
        CheckConstraint(
            "status IN ('active', 'paused', 'needs_review', 'completed', 'cancelled')",
            name="ck_focus_sessions_status",
        ),
        CheckConstraint("total_active_seconds >= 0", name="ck_focus_sessions_active_secs"),
        CheckConstraint(
            f"total_active_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_sessions_active_secs_max",
        ),
        CheckConstraint(
            "reward_seconds_granted IS NULL OR reward_seconds_granted >= 0",
            name="ck_focus_sessions_reward_secs",
        ),
        Index(
            "uq_focus_sessions_single_open",
            text("1"),
            unique=True,
            sqlite_where=text("status IN ('active', 'paused', 'needs_review')"),
            postgresql_where=text("status IN ('active', 'paused', 'needs_review')"),
        ),
        Index("ix_focus_sessions_status", "status"),
        Index("ix_focus_sessions_started_at", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("reward_policies.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    is_self_reported: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    verification_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="self_reported"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total_active_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reward_seconds_granted: Mapped[int | None] = mapped_column(Integer, nullable=True)
    interruption_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    segments: Mapped[list["FocusSessionSegment"]] = relationship(
        back_populates="focus_session",
        cascade="all, delete-orphan",
        order_by="FocusSessionSegment.segment_index",
    )
    review_audits: Mapped[list["FocusSessionReviewAudit"]] = relationship(
        back_populates="focus_session",
        cascade="save-update, merge",
        order_by="FocusSessionReviewAudit.created_at",
    )
    policy_audits: Mapped[list["FocusSessionPolicyAudit"]] = relationship(
        back_populates="focus_session",
        cascade="save-update, merge",
        order_by="FocusSessionPolicyAudit.sequence_number",
    )


class FocusSessionSegment(Base):
    """Continuous active work interval within a focus session."""

    __tablename__ = "focus_session_segments"
    __table_args__ = (
        CheckConstraint("segment_index >= 1", name="ck_focus_segments_index"),
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="ck_focus_segments_duration",
        ),
        CheckConstraint(
            f"duration_seconds IS NULL OR duration_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_segments_duration_max",
        ),
        UniqueConstraint("focus_session_id", "segment_index", name="uq_focus_segment_order"),
        Index(
            "uq_focus_segment_single_open",
            "focus_session_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL"),
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    focus_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("focus_sessions.id", ondelete="CASCADE"),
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

    focus_session: Mapped["FocusSession"] = relationship(back_populates="segments")


class FocusSessionReviewAudit(Base):
    """Immutable audit record for recovery review of interrupted focus sessions."""

    __tablename__ = "focus_session_review_audits"
    __table_args__ = (
        CheckConstraint(
            "action IN ('adjust_and_complete', 'discard_session')",
            name="ck_focus_review_audits_action",
        ),
        CheckConstraint("raw_elapsed_seconds >= 0", name="ck_focus_review_audits_raw"),
        CheckConstraint(
            f"raw_elapsed_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_review_audits_raw_max",
        ),
        CheckConstraint("approved_active_seconds >= 0", name="ck_focus_review_audits_approved"),
        CheckConstraint(
            f"approved_active_seconds <= {POSTGRES_INT32_MAX}",
            name="ck_focus_review_audits_approved_max",
        ),
        Index("ix_focus_review_audits_session", "focus_session_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    focus_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("focus_sessions.id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(20), nullable=False)
    raw_elapsed_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_active_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    review_note: Mapped[str] = mapped_column(Text, nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    focus_session: Mapped["FocusSession"] = relationship(back_populates="review_audits")


class FocusSessionPolicyAudit(Base):
    """Immutable append-only audit record for immediate policy reassignments."""

    __tablename__ = "focus_session_policy_audits"
    __table_args__ = (
        CheckConstraint("sequence_number >= 1", name="ck_focus_policy_audits_sequence"),
        CheckConstraint(
            "previous_policy_id != new_policy_id",
            name="ck_focus_policy_audits_distinct_policies",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 1",
            name="ck_focus_policy_audits_reason_nonempty",
        ),
        UniqueConstraint(
            "focus_session_id",
            "sequence_number",
            name="uq_focus_policy_audit_session_seq",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_uuid)
    focus_session_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("focus_sessions.id"), nullable=False
    )
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("reward_policies.id"), nullable=False
    )
    new_policy_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("reward_policies.id"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    reassigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    focus_session: Mapped["FocusSession"] = relationship(back_populates="policy_audits")
