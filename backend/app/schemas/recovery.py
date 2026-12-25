"""Pydantic v2 schemas for Stage 3.3 PR G (T7) owner recovery waiver."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RecoveryWaiveRequest(BaseModel):
    """Request body for POST /api/v1/entertainment-sessions/{session_id}/recovery/waive.

    - ``confirm_unknown_usage`` must be literal boolean ``true``.
    - ``review_note`` is mandatory and trimmed to 1..1000 characters.
    - ``target_action`` is mandatory for command-less waivers (D3); never inferred.
    """

    model_config = ConfigDict(extra="forbid")

    # lease_id is required for lease-backed waivers. For a zero-lease command waiver
    # (session_commands.lease_id IS NULL), omit lease_id and supply command_id.
    lease_id: UUID | None = None
    command_id: UUID | None = None
    target_action: Literal["pause", "stop"] | None = None
    confirm_unknown_usage: Literal[True]
    review_note: str = Field(min_length=1, max_length=2000)
    actor_reference: str = Field(default="owner", min_length=1, max_length=200)

    @field_validator("confirm_unknown_usage", mode="before")
    @classmethod
    def _require_literal_true_bool(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("confirm_unknown_usage must be boolean true.")
        return value

    @field_validator("review_note")
    @classmethod
    def _validate_review_note(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 1000):
            raise ValueError("review_note must be 1 to 1000 characters after trimming.")
        return trimmed

    @field_validator("actor_reference")
    @classmethod
    def _validate_actor_reference(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 120):
            raise ValueError("actor_reference must be 1 to 120 characters after trimming.")
        return trimmed


class RecoveryWaiveResponse(BaseModel):
    """Authoritative result of an audited owner recovery waiver."""

    # audit_id is populated for lease-backed waivers (lease_recovery_audits.id).
    # For zero-lease command waivers (Migration 0007 requires non-NULL
    # lease_recovery_audits.lease_id), audit_id is None and the durable owner
    # waiver audit lives in append-only session_command_events (event_type='waived').
    audit_id: UUID | None
    entertainment_session_id: UUID
    lease_id: UUID | None
    device_id: UUID
    command_id: UUID | None
    command_status: Literal["waived"] | None
    action: Literal["owner_waiver"]
    target_action: Literal["pause", "stop"]
    entitlement_type: Literal["wallet", "extension"] | None
    previous_lease_status: Literal["active", "unsettled_missing"] | None
    final_lease_status: Literal["cancelled"] | None
    session_status: Literal["paused", "completed"]
    released_reservation_seconds: int | None
    expired_lot_count: int | None
    expired_lot_seconds: int | None
    released_extension_authorization_id: UUID | None
    released_extension_seconds: int | None
    closed_segment_id: UUID | None
    closed_segment_duration_seconds: int | None
    review_note: str
    actor_reference: str
    resolved_at: datetime
    replayed: bool = False
    # True on fresh execution and 7-day idempotency_records cache replay; False on
    # permanent post-7-day lease_recovery_audits replay where transient execution
    # metrics are explicitly NULL rather than fabricated zeros (consistent with IMPL-002).
    metrics_available: bool = True
