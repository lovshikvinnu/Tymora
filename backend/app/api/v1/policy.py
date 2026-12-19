"""Read-only retrieval and versioned replacement endpoints for reward policy."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.database.dependencies import get_db_engine, get_db_session
from app.schemas.policy import PolicyResponse, PolicyUpdateRequest
from app.services import policy_service

router = APIRouter(prefix="/policy", tags=["policy"])


@router.get("", response_model=PolicyResponse)
def get_policy(
    session: Annotated[Session, Depends(get_db_session)],
) -> PolicyResponse:
    """Return the currently active reward policy without mutating database state."""
    return policy_service.get_active_policy_summary(session)


@router.put("", response_model=PolicyResponse)
def put_policy(
    payload: PolicyUpdateRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> PolicyResponse:
    """Atomically replace the active reward policy and reassign non-terminal focus sessions."""
    return policy_service.update_active_policy(
        engine,
        earn_ratio_numerator=payload.earn_ratio_numerator,
        earn_ratio_denominator=payload.earn_ratio_denominator,
        max_balance_seconds=payload.max_balance_seconds,
        credit_expiry_seconds=payload.credit_expiry_seconds,
        min_earning_interval_seconds=payload.min_earning_interval_seconds,
    )
