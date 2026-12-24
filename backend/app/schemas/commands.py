"""Pydantic v2 schemas for Stage 3.3 PR F (T6) durable Pause/Stop commands."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from app.schemas.agent_leases import LeaseSettlementResponse


class _StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Owner Pause/Stop command responses (HTTP 202 pending / HTTP 200 paused Stop)
# ---------------------------------------------------------------------------

class OwnerCommandResponse(BaseModel):
    """Response for POST /api/v1/entertainment-sessions/{session_id}/pause|stop."""

    command_id: UUID | None
    command_type: Literal["pause", "stop"]
    command_status: Literal[
        "pending",
        "acknowledged",
        "recovery_required",
        "completed",
        "waived",
        "superseded",
    ] | None
    session_id: UUID
    session_status: Literal["active", "paused", "completed"]
    device_id: UUID | None
    lease_id: UUID | None
    sequence_number: int | None
    ack_deadline_at: datetime | None
    transition_pending: bool
    replayed: bool = False


# ---------------------------------------------------------------------------
# Agent command polling (GET /api/v1/agent/commands/next)
# ---------------------------------------------------------------------------

class AgentCommandPayload(BaseModel):
    """Immutable command payload returned by at-least-once agent polling."""

    command_id: UUID
    entertainment_session_id: UUID
    device_id: UUID
    lease_id: UUID | None
    sequence_number: int
    command_type: Literal["pause", "stop"]
    status: Literal["pending", "acknowledged", "recovery_required"]
    created_at: datetime
    acknowledged_at: datetime | None
    ack_deadline_at: datetime
    completion_deadline_at: datetime | None
    retry_backoff_seconds: list[float]
    lease_authorized_seconds: int | None
    lease_entitlement_type: Literal["wallet", "extension"] | None


class AgentNextCommandResponse(BaseModel):
    command: AgentCommandPayload | None
    server_time: datetime


# ---------------------------------------------------------------------------
# Agent command acknowledgement (POST /api/v1/agent/commands/{command_id}/ack)
# ---------------------------------------------------------------------------

class AgentCommandAckRequest(_StrictRequestModel):
    device_id: UUID | None = None


class AgentCommandAckResponse(BaseModel):
    command_id: UUID
    entertainment_session_id: UUID
    device_id: UUID
    command_type: Literal["pause", "stop"]
    command_status: Literal["acknowledged"]
    acknowledged_at: datetime
    completion_deadline_at: datetime
    replayed: bool = False


# ---------------------------------------------------------------------------
# Agent atomic command completion (POST /api/v1/agent/commands/{command_id}/complete)
# ---------------------------------------------------------------------------

class FinalCommandLeaseReportInput(_StrictRequestModel):
    lease_id: UUID
    entertainment_session_id: UUID
    sequence_number: StrictInt = Field(ge=1)
    entitlement_type: Literal["wallet", "extension"]
    reported_active_seconds: StrictInt = Field(ge=0)

    @field_validator("sequence_number", "reported_active_seconds", mode="before")
    @classmethod
    def _reject_booleans(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean values are not allowed for integer fields.")
        return value


class AgentCommandCompleteRequest(_StrictRequestModel):
    command_id: UUID
    device_id: UUID
    enforcement_stopped: Literal[True]
    final_report: FinalCommandLeaseReportInput | None = None

    @field_validator("enforcement_stopped", mode="before")
    @classmethod
    def _require_literal_true_bool(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("enforcement_stopped must be boolean true.")
        return value


class AgentCommandCompleteResponse(BaseModel):
    command_id: UUID
    command_type: Literal["pause", "stop"]
    command_status: Literal["completed"]
    entertainment_session_id: UUID
    session_status: Literal["paused", "completed"]
    device_id: UUID
    lease_id: UUID | None
    acknowledged_at: datetime
    completed_at: datetime
    resolved_at: datetime
    closed_segment_id: UUID | None
    closed_segment_duration_seconds: int | None
    session_total_active_seconds: int
    session_credits_deducted_seconds: int | None
    released_extension_authorization_id: UUID | None
    released_extension_seconds: int | None
    settlement: LeaseSettlementResponse | None
    replayed: bool = False
