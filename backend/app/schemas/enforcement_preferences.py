"""Pydantic schemas for backend-synchronized enforcement preferences (Stage 3.4 PR D)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ExhaustionMode = Literal[
    "close_and_lock",
    "close_without_persistent_lock",
    "keep_open_during_grace",
]


class NotificationPreferencesSchema(BaseModel):
    """Presentation-only notification preference flags (never disable enforcement)."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    low_balance: bool = Field(strict=True)
    exhaustion: bool = Field(strict=True)
    save_work: bool = Field(strict=True)
    extension_debt: bool = Field(strict=True)
    agent_health: bool = Field(strict=True)
    connectivity: bool = Field(strict=True)
    temporary_exclusion: bool = Field(strict=True)


class EnforcementPreferencesUpdateRequest(BaseModel):
    """Request body for PUT /api/v1/enforcement-preferences (strict, schema-versioned)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(strict=True)
    exhaustion_mode: ExhaustionMode
    save_warning_seconds: int = Field(strict=True, ge=0, le=120)
    close_wait_seconds: int = Field(strict=True, ge=0, le=120)
    notifications: NotificationPreferencesSchema
    default_extension_seconds: int = Field(strict=True, ge=1, le=900)

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("Unsupported schema_version; expected 1.")
        return value


class EnforcementPreferencesResponse(BaseModel):
    """Effective UX enforcement preference snapshot (read-only owner & agent GETs)."""

    model_config = ConfigDict(from_attributes=True)

    schema_version: int
    revision: int
    exhaustion_mode: ExhaustionMode
    save_warning_seconds: int
    close_wait_seconds: int
    notifications: NotificationPreferencesSchema
    default_extension_seconds: int
    updated_at: datetime


class EnforcementPreferencesUpdateResponse(EnforcementPreferencesResponse):
    """Response body for PUT /api/v1/enforcement-preferences."""

    replayed: bool = False
