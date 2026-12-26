"""HMAC-authenticated agent state and sequential lease endpoints (Stage 3.3 PR E — T5).

Implements strictly ONLY the 3 T5 routes:
- GET  /api/v1/agent/state
- POST /api/v1/agent/leases/renew
- POST /api/v1/agent/leases/{lease_id}/report

Pause/Stop commands (PR F) and recovery/reconciler (PR G) are NOT implemented here.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.agent_auth import require_authenticated_device
from app.core.key_custody import CryptoRuntimeContext
from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.agent_leases import (
    AgentStateResponse,
    LeaseRenewRequest,
    LeaseRenewResponse,
    LeaseSettlementResponse,
    StandaloneLeaseReportRequest,
)
from app.services import idempotency_service, lease_service
from app.services.device_service import AuthenticatedDevice

router = APIRouter(prefix="/agent", tags=["agent"])


def _get_crypto_context(request: Request) -> CryptoRuntimeContext | None:
    return getattr(request.app.state, "crypto_context", None)


@router.get("/state", response_model=AgentStateResponse)
def get_agent_state(
    request: Request,
    response: Response,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> AgentStateResponse:
    """Strictly read-only reconciliation state for the authenticated active device."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return lease_service.get_agent_state(
        session_factory,
        crypto_context=_get_crypto_context(request),
        device_id=device.device_id,
    )


@router.post("/leases/renew", response_model=LeaseRenewResponse)
def renew_agent_lease(
    request: Request,
    response: Response,
    payload: LeaseRenewRequest,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> LeaseRenewResponse:
    """Initial lease issuance and sequential renewal with D2 HTTP 200 cutoff semantics."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    response.headers["Cache-Control"] = "no-store"
    return lease_service.renew_lease(
        engine,
        crypto_context=_get_crypto_context(request),
        device_id=device.device_id,
        request=payload,
        idempotency_key=idempotency_key,
    )


@router.post("/leases/{lease_id}/report", response_model=LeaseSettlementResponse)
def report_agent_lease(
    lease_id: str,
    response: Response,
    payload: StandaloneLeaseReportRequest,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> LeaseSettlementResponse:
    """Ordinary natural-expiry standalone lease report and atomic settlement."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    response.headers["Cache-Control"] = "no-store"
    return lease_service.report_lease(
        engine,
        device_id=device.device_id,
        lease_id=lease_id,
        request=payload,
        idempotency_key=idempotency_key,
    )
