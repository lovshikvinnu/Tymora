"""Pydantic v2 schemas for Stage 3.4 PR E temporary target exclusions."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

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
    """Projected temporary exclusion state.

    Expiry semantics:
    - ``expires_at`` is the earliest server UTC timestamp at which an active exclusion
      becomes eligible for expiration/restoration.
    - Effective restoration occurs at the next safe boundary (no unsettled lease or
      unresolved command on a session bound to this device).
    - ``expiry_elapsed=true`` does NOT mean the target is already restored; while
      ``effectively_excluded=true``, the target remains omitted from the current
      effective target snapshot.
    """

    id: UUID
    device_id: UUID
    target_id: UUID
    target_key: str
    target_display_name: str
    status: ExclusionStatus
    duration_seconds: int
    requested_at: datetime
    effective_at: datetime | None
    expires_at: datetime | None = Field(
        default=None,
        description=(
            "Earliest server UTC timestamp at which an active exclusion becomes eligible "
            "for restoration; effective restoration may occur later at the next safe boundary."
        ),
    )
    restoration_requested_at: datetime | None
    restoration_reason: RestorationReason | None
    ended_at: datetime | None
    end_reason: EndReason | None
    version: int
    updated_at: datetime
    remaining_seconds: int | None
    effectively_excluded: bool = Field(
        description=(
            "True while the target is still omitted from the device's current effective "
            "target snapshot ('active' or 'pending_restoration')."
        )
    )
    expiry_elapsed: bool = Field(
        description=(
            "True when server UTC >= expires_at while the exclusion is still non-terminal; "
            "does NOT imply the target has already been restored."
        )
    )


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
