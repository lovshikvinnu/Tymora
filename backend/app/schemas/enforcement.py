"""Pydantic schemas for Stage 3.3 device enrollment, listing, and revocation."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.ids import parse_uuidv4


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
    last_heartbeat_at: datetime | None
    is_online: bool
    is_stale: bool
    health_status: Literal["healthy", "recovering", "needs_attention", "offline"]
    pending_report_count: int | None
    active_target_ids: list[UUID]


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


class AgentHeartbeatRequest(BaseModel):
    """Request body for POST /api/v1/agent/heartbeat (strict, privacy-minimal)."""

    model_config = ConfigDict(extra="forbid")

    health_state: Literal["healthy", "recovering", "needs_attention"]
    pending_report_count: int = Field(strict=True, ge=0, le=100000)
    active_target_ids: list[UUID] = Field(max_length=256)

    @field_validator("active_target_ids", mode="before")
    @classmethod
    def validate_active_target_ids(cls, value: object) -> object:
        if not isinstance(value, list):
            raise ValueError("active_target_ids must be a list of UUIDv4 strings.")
        if len(value) > 256:
            raise ValueError("active_target_ids must contain at most 256 target IDs.")
        parsed_ids: list[str] = []
        seen: set[UUID] = set()
        for item in value:
            if not isinstance(item, (str, UUID)):
                raise ValueError("Each active_target_ids entry must be a UUIDv4 string.")
            try:
                parsed = parse_uuidv4(item, field_name="active_target_ids")
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            if parsed in seen:
                raise ValueError(f"Duplicate target ID in active_target_ids: {parsed}")
            seen.add(parsed)
            parsed_ids.append(str(parsed))
        return parsed_ids


class AgentHeartbeatResponse(BaseModel):
    """Minimal server-acknowledged heartbeat response (Cache-Control: no-store)."""

    model_config = ConfigDict(from_attributes=True)

    device_id: UUID
    last_heartbeat_at: datetime
    health_state: Literal["healthy", "recovering", "needs_attention"]
    pending_report_count: int
    active_target_ids: list[UUID]
