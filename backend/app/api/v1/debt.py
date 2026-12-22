"""Read-only debt summary and debt transaction history API endpoints."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database.dependencies import get_db_session
from app.schemas.debt import DebtSummaryResponse, DebtTransactionsPageResponse
from app.services import debt_service

router = APIRouter(prefix="/debt", tags=["debt"])


@router.get("", response_model=DebtSummaryResponse)
def get_debt_summary(
    session: Annotated[Session, Depends(get_db_session)],
) -> DebtSummaryResponse:
    """Return strictly read-only outstanding debt, active exposure, capacity, and open lots."""
    snapshot = debt_service.get_debt_ledger_snapshot(session)
    return DebtSummaryResponse.model_validate(snapshot)


@router.get("/transactions", response_model=DebtTransactionsPageResponse)
def get_debt_transactions(
    session: Annotated[Session, Depends(get_db_session)],
    transaction_type: Annotated[Literal["grant", "repay"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DebtTransactionsPageResponse:
    """Return strictly read-only paginated debt grant and repayment history (newest first)."""
    page = debt_service.list_debt_transactions(
        session,
        transaction_type=transaction_type,
        limit=limit,
        offset=offset,
    )
    return DebtTransactionsPageResponse.model_validate(page)
