"""Pydantic schemas for Stage 3.3 device enrollment, listing, and revocation."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EnrollmentRedeemRequest(BaseModel):
    """Request body for POST /api/v1/agent/enrollments (D7)."""

    model_config = ConfigDict(extra="forbid")

    enrollment_token: str = Field(min_length=1, max_length=256)
    display_name: str

    @field_validator("enrollment_token")
    @classmethod
    def validate_token(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("enrollment_token must be non-empty without surrounding whitespace.")
        return value

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 120):
            raise ValueError("display_name must be 1 to 120 characters after trimming.")
        return trimmed


class EnrollmentRedeemResponse(BaseModel):
    """Initial HTTP 201 response containing the plaintext HMAC secret exactly once (D7)."""

    device_id: UUID
    display_name: str
    status: Literal["active"]
    replaced_device_id: UUID | None
    hmac_secret: str
    created_at: datetime


class DeviceResponse(BaseModel):
    """Exact owner-facing GET /api/v1/devices item schema (no secret fields)."""

    model_config = ConfigDict(from_attributes=True)

    device_id: UUID
    display_name: str
    status: Literal["active", "revoked"]
    created_at: datetime
    replaced_device_id: UUID | None
    last_seen_at: datetime | None
    revoked_at: datetime | None
    revoke_reason: Literal["decommission", "compromise"] | None
    target_version: int
    target_hash: str


class DeviceListResponse(BaseModel):
    """Response envelope for GET /api/v1/devices."""

    devices: list[DeviceResponse]


class DeviceRevokeRequest(BaseModel):
    """Request body for POST /api/v1/devices/{device_id}/revoke."""

    model_config = ConfigDict(extra="forbid")

    reason: Literal["decommission", "compromise"]
    review_note: str | None = None

    @field_validator("review_note")
    @classmethod
    def normalize_review_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if len(trimmed) > 1000:
            raise ValueError("review_note must not exceed 1000 characters after trimming.")
        return trimmed


class DeviceRevokeResponse(BaseModel):
    """Response body for POST /api/v1/devices/{device_id}/revoke."""

    model_config = ConfigDict(from_attributes=True)

    device_id: UUID
    display_name: str
    status: Literal["revoked"]
    revoked_at: datetime
    revoke_reason: Literal["decommission", "compromise"]
    replaced_device_id: UUID | None
    replayed: bool = False


class DeviceDisplayNameUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/devices/{device_id}/display-name."""

    model_config = ConfigDict(extra="forbid")

    display_name: str

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 120):
            raise ValueError("display_name must be 1 to 120 characters after trimming.")
        return trimmed


class DeviceDisplayNameUpdateResponse(BaseModel):
    """Response body for PATCH /api/v1/devices/{device_id}/display-name."""

    model_config = ConfigDict(from_attributes=True)

    device_id: UUID
    display_name: str
    replayed: bool = False
