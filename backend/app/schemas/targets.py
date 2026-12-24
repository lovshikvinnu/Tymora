"""Pydantic schemas for Stage 3.3 PR D (T4) enforcement target management."""

from datetime import datetime
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

# Strict executable identity (basename or reverse-DNS app ID); never paths,
# whitespace, CLI flags, quotes, or shell metacharacters.
_TARGET_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


class TargetItemInput(BaseModel):
    """Single enforcement target configuration entry."""

    model_config = ConfigDict(extra="forbid")

    target_key: str = Field(min_length=1, max_length=255)
    display_name: str
    enabled: StrictBool = True
    force_terminate: StrictBool = False

    @field_validator("target_key")
    @classmethod
    def validate_target_key(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("target_key must be non-empty without surrounding whitespace.")
        if ".." in value or not _TARGET_KEY_RE.fullmatch(value):
            raise ValueError(
                "target_key must be a valid executable identity or reverse-DNS identifier "
                "(ASCII alphanumeric, '.', '_', '-'; no paths, spaces, flags, or shell characters)."
            )
        return value

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not (1 <= len(trimmed) <= 120):
            raise ValueError("display_name must be 1 to 120 characters after trimming.")
        return trimmed


class TargetsPutRequest(BaseModel):
    """Full-replacement request body for PUT /api/v1/devices/{device_id}/targets."""

    model_config = ConfigDict(extra="forbid")

    targets: list[TargetItemInput] = Field(default_factory=list)


class TargetItemResponse(BaseModel):
    """Public target entry returned by GET/PUT /api/v1/devices/{device_id}/targets."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    device_id: UUID
    target_key: str
    display_name: str
    enabled: bool
    force_terminate: bool
    created_at: datetime
    updated_at: datetime


class DeviceTargetsResponse(BaseModel):
    """Response envelope for GET/PUT /api/v1/devices/{device_id}/targets."""

    device_id: UUID
    target_version: int
    target_hash: str
    targets: list[TargetItemResponse]
    changed: bool | None = None
