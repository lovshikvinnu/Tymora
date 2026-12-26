"""Pydantic v2 schemas for Stage 3.4 PR E temporary target exclusions."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

ExclusionStatus = Literal[
    "pending_activation",
    "active",
    "pending_restoration",
    "ended_early",
    "expired",
    "cancelled",
]
RestorationReason = Literal["early_restore", "expired"]
EndReason = Literal["early_restore", "expired", "target_removed", "target_disabled"]


class _StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TargetExclusionCreateRequest(_StrictRequestModel):
    """Owner request for a fixed 30-minute (1,800s) temporary exclusion.

    Clients cannot supply duration, effective_at, or expires_at.
    """

    target_id: UUID


class TargetExclusionRestoreRequest(_StrictRequestModel):
    """Optional empty body for early target restoration (rejects any unknown fields)."""


class TargetExclusionItemResponse(BaseModel):
    id: UUID
    device_id: UUID
    target_id: UUID
    target_key: str
    target_display_name: str
    status: ExclusionStatus
    duration_seconds: int
    requested_at: datetime
    effective_at: datetime | None
    expires_at: datetime | None
    restoration_requested_at: datetime | None
    restoration_reason: RestorationReason | None
    ended_at: datetime | None
    end_reason: EndReason | None
    version: int
    updated_at: datetime
    remaining_seconds: int | None
    effectively_excluded: bool
    expiry_elapsed: bool


class TargetExclusionMutationResponse(BaseModel):
    exclusion: TargetExclusionItemResponse
    target_version: int
    target_hash: str
    replayed: bool
    server_time: datetime


class DeviceTargetExclusionsResponse(BaseModel):
    device_id: UUID
    target_version: int
    target_hash: str
    server_time: datetime
    exclusions: list[TargetExclusionItemResponse]
