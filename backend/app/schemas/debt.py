"""Pydantic schemas for extension quotes, confirmations, and read-only debt APIs."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from app.core.constants import POSTGRES_INT32_MAX
from app.core.ids import parse_uuidv4
from app.schemas.common import UtcDateTime


class ExtensionQuoteCreateRequest(BaseModel):
    """Payload for requesting a non-binding entertainment extension quote."""

    model_config = ConfigDict(extra="forbid")

    entertainment_session_id: StrictStr
    requested_seconds: StrictInt = Field(ge=1, le=POSTGRES_INT32_MAX)

    @field_validator("entertainment_session_id")
    @classmethod
    def _validate_entertainment_session_id(cls, value: str) -> str:
        return str(parse_uuidv4(value, field_name="entertainment_session_id"))


class ExtensionQuoteResponse(BaseModel):
    """Non-binding extension quote response (omits idempotency_key)."""

    model_config = ConfigDict(from_attributes=True)

    request_id: UUID
    entertainment_session_id: UUID
    policy_id: UUID
    reward_policy_id: UUID
    requested_seconds: int
    quoted_outstanding_debt_seconds: int
    quoted_productive_repayment_seconds: int
    max_extension_seconds: int
    max_outstanding_debt_seconds: int
    created_at: UtcDateTime
    expires_at: UtcDateTime
    replayed: bool


class ExtensionConfirmRequest(BaseModel):
    """Explicit confirmation payload: accepts an empty JSON object {} only."""

    model_config = ConfigDict(extra="forbid")


class ExtensionAuthorizationResponse(BaseModel):
    """Confirmed extension authorization response (omits idempotency_key)."""

    model_config = ConfigDict(from_attributes=True)

    authorization_id: UUID
    request_id: UUID
    entertainment_session_id: UUID
    policy_id: UUID
    approved_seconds: int
    consumed_seconds: int
    released_seconds: int
    remaining_exposure_seconds: int
    status: Literal["active", "consumed", "released", "revoked"]
    confirmed_at: UtcDateTime
    released_at: UtcDateTime | None
    resolved_at: UtcDateTime | None
    revocation_reason: str | None
    replayed: bool


class OpenDebtLotResponse(BaseModel):
    """Read-only representation of an open unpaid debt lot ordered FIFO."""

    model_config = ConfigDict(from_attributes=True)

    debt_lot_id: UUID
    extension_authorization_id: UUID
    lease_report_id: UUID
    amount_seconds: int
    repaid_seconds: int
    remaining_seconds: int
    created_at: UtcDateTime


class DebtSummaryResponse(BaseModel):
    """Read-only summary of outstanding debt, active exposure, capacity, and open lots."""

    model_config = ConfigDict(from_attributes=True)

    outstanding_debt_seconds: int
    active_extension_exposure_seconds: int
    total_debt_and_exposure_seconds: int
    max_outstanding_debt_seconds: int
    remaining_debt_capacity_seconds: int
    open_debt_lots: list[OpenDebtLotResponse]
    as_of: UtcDateTime


class DebtTransactionResponse(BaseModel):
    """Public read-only debt grant or repayment entry (omits idempotency_key)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaction_type: Literal["grant", "repay"]
    amount_seconds: int
    debt_lot_id: UUID
    extension_authorization_id: UUID | None
    lease_report_id: UUID | None
    repayment_allocation_id: UUID | None
    settlement_id: UUID | None
    focus_session_id: UUID | None
    created_at: UtcDateTime


class DebtTransactionsPageResponse(BaseModel):
    """Paginated read-only debt grant and repayment history."""

    model_config = ConfigDict(from_attributes=True)

    items: list[DebtTransactionResponse]
    total: int
    limit: int
    offset: int
