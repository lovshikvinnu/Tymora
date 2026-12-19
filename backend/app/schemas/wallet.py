"""Pydantic schemas for read-only wallet and ledger API responses."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer

from app.core.time import coerce_utc, to_utc_iso


def _serialize_utc_iso(dt: datetime) -> str:
    return to_utc_iso(coerce_utc(dt))


UtcDateTime = Annotated[
    datetime,
    AfterValidator(coerce_utc),
    PlainSerializer(_serialize_utc_iso, return_type=str, when_used="json"),
]


class CreditLotResponse(BaseModel):
    """Public read-only representation of an active unexpired credit lot."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    earn_transaction_id: UUID
    initial_seconds: int
    remaining_seconds: int
    expires_at: UtcDateTime
    status: Literal["active", "depleted", "expired"]
    created_at: UtcDateTime


class WalletSummaryResponse(BaseModel):
    """Read-only summary of live wallet balance, cap, and active unexpired lots."""

    available_balance_seconds: int
    max_balance_seconds: int
    active_lots: list[CreditLotResponse]
    as_of: UtcDateTime


class WalletTransactionResponse(BaseModel):
    """Public read-only ledger entry (intentionally omits idempotency_key)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaction_type: Literal["earn", "spend", "expire"]
    amount_seconds: int
    focus_session_id: UUID | None
    entertainment_session_id: UUID | None
    policy_id: UUID | None
    description: str | None
    created_at: UtcDateTime


class WalletTransactionsPageResponse(BaseModel):
    """Paginated ledger history response with exact total count."""

    items: list[WalletTransactionResponse]
    total: int
    limit: int
    offset: int
