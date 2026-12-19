"""Read-only wallet summary and ledger history API endpoints."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.dependencies import get_db_session
from app.schemas.wallet import WalletSummaryResponse, WalletTransactionsPageResponse
from app.services import wallet_service

router = APIRouter(prefix="/wallet", tags=["wallet"])


@router.get("", response_model=WalletSummaryResponse)
def get_wallet(
    session: Annotated[Session, Depends(get_db_session)],
) -> WalletSummaryResponse:
    """Return live unexpired wallet balance, policy cap, and active credit lots."""
    return wallet_service.get_wallet_summary(session)


@router.get("/transactions", response_model=WalletTransactionsPageResponse)
def get_wallet_transactions(
    session: Annotated[Session, Depends(get_db_session)],
    transaction_type: Annotated[Literal["earn", "spend", "expire"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WalletTransactionsPageResponse:
    """Return paginated read-only wallet ledger entries ordered newest first."""
    return wallet_service.list_wallet_transactions(
        session,
        transaction_type=transaction_type,
        limit=limit,
        offset=offset,
    )
