"""Pydantic schemas for reward policy read and replacement endpoints."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.core.constants import POSTGRES_INT32_MAX
from app.schemas.common import UtcDateTime


class PolicyResponse(BaseModel):
    """Public representation of a versioned reward policy."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    earn_ratio_numerator: int
    earn_ratio_denominator: int
    max_balance_seconds: int
    credit_expiry_seconds: int
    min_earning_interval_seconds: int
    is_active: bool
    created_at: UtcDateTime


class PolicyUpdateRequest(BaseModel):
    """Full-replacement payload for PUT /api/v1/policy."""

    model_config = ConfigDict(extra="forbid")

    earn_ratio_numerator: StrictInt = Field(
        ge=1,
        le=POSTGRES_INT32_MAX,
        description="Integer numerator of the focus-to-credit earning ratio.",
    )
    earn_ratio_denominator: StrictInt = Field(
        ge=1,
        le=POSTGRES_INT32_MAX,
        description="Integer denominator of the focus-to-credit earning ratio.",
    )
    max_balance_seconds: StrictInt = Field(
        ge=60,
        le=POSTGRES_INT32_MAX,
        description="Maximum unexpired wallet balance in seconds.",
    )
    credit_expiry_seconds: StrictInt = Field(
        ge=60,
        le=POSTGRES_INT32_MAX,
        description="Lifetime of newly earned credit lots in seconds.",
    )
    min_earning_interval_seconds: StrictInt = Field(
        ge=1,
        le=POSTGRES_INT32_MAX,
        description="Minimum cumulative active focus duration in seconds required to earn credits.",
    )
