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
