"""Pydantic schemas for Stage 3.3 PR D (T4) entertainment session lifecycle."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EntertainmentSessionStartRequest(BaseModel):
    """Request body for POST /api/v1/entertainment-sessions (no client accounting totals)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str
    activity_label: str = Field(min_length=1, max_length=80)
    notes: str | None = None

    @field_validator("activity_label")
    @classmethod
    def validate_activity_label(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 80):
            raise ValueError("activity_label must be 1 to 80 characters after trimming.")
        return trimmed

    @field_validator("notes")
    @classmethod
    def normalize_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if len(trimmed) > 2000:
            raise ValueError("notes must not exceed 2000 characters.")
        return trimmed


class EntertainmentSessionResumeRequest(BaseModel):
    """Request body for POST /api/v1/entertainment-sessions/{session_id}/resume (D1)."""

    model_config = ConfigDict(extra="forbid")

    device_id: str | None = None


class EntertainmentSegmentResponse(BaseModel):
    """Single active entertainment segment summary."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    segment_index: int
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None


class EntertainmentLeaseSummaryResponse(BaseModel):
    """Non-secret persisted lease summary (no signing keys or crypto material)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: UUID | None
    sequence_number: int
    entitlement_type: Literal["wallet", "extension"]
    authorized_seconds: int
    status: Literal["active", "unsettled_missing", "settled", "cancelled"]
    issued_at: datetime
    expires_at: datetime


class SessionCommandSummaryResponse(BaseModel):
    """Non-secret persisted command summary."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: UUID
    lease_id: UUID | None
    sequence_number: int
    command_type: Literal["pause", "stop"]
    status: Literal[
        "pending", "acknowledged", "recovery_required", "completed", "waived", "superseded"
    ]
    created_at: datetime
    acknowledged_at: datetime | None
    completed_at: datetime | None
    resolved_at: datetime | None
    failure_code: str | None


class EntertainmentSessionSummaryResponse(BaseModel):
    """Paginated list item for GET /api/v1/entertainment-sessions."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: UUID | None
    activity_label: str
    notes: str | None
    status: Literal["active", "paused", "completed"]
    started_at: datetime
    paused_at: datetime | None
    ended_at: datetime | None
    total_active_seconds: int
    credits_deducted_seconds: int | None
    overdraft_seconds: int | None
    created_at: datetime
    updated_at: datetime


class EntertainmentSessionDetailResponse(EntertainmentSessionSummaryResponse):
    """Detailed entertainment session view including segments, leases, and command summary."""

    segments: list[EntertainmentSegmentResponse]
    leases: list[EntertainmentLeaseSummaryResponse]
    active_command: SessionCommandSummaryResponse | None
    commands: list[SessionCommandSummaryResponse]
    transition_pending: bool


class EntertainmentSessionListResponse(BaseModel):
    """Paginated response envelope for GET /api/v1/entertainment-sessions."""

    items: list[EntertainmentSessionSummaryResponse]
    total: int
    limit: int
    offset: int


class CurrentEntertainmentSessionResponse(BaseModel):
    """Response envelope for GET /api/v1/entertainment-sessions/current."""

    session: EntertainmentSessionDetailResponse | None
    as_of: datetime
