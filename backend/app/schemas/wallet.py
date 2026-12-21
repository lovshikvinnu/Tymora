"""Pydantic schemas for read-only wallet and ledger API responses."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.common import UtcDateTime


class CreditLotResponse(BaseModel):
    """Public read-only representation of an active unexpired credit lot."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    earn_transaction_id: UUID
    initial_seconds: int
    remaining_seconds: int
    reserved_seconds: int
    spendable_seconds: int
    expires_at: UtcDateTime
    created_at: UtcDateTime


class WalletSummaryResponse(BaseModel):
    """Read-only summary of spendable balance, reserved balance, cap, and active lots."""

    available_balance_seconds: int
    reserved_balance_seconds: int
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
