"""HMAC-authenticated agent heartbeat and health reporting endpoint (Stage 3.4 PR C)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import Engine

from app.core.agent_auth import require_authenticated_device
from app.database.dependencies import get_db_engine
from app.schemas.enforcement import AgentHeartbeatRequest, AgentHeartbeatResponse
from app.services import device_service
from app.services.device_service import AuthenticatedDevice

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/heartbeat", response_model=AgentHeartbeatResponse)
def post_agent_heartbeat(
    payload: AgentHeartbeatRequest,
    response: Response,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> AgentHeartbeatResponse:
    """Record an authenticated active device's latest privacy-minimal health snapshot."""
    result = device_service.record_device_heartbeat(
        engine,
        device_id=device.device_id,
        health_state=payload.health_state,
        pending_report_count=payload.pending_report_count,
        active_target_ids=payload.active_target_ids,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return AgentHeartbeatResponse.model_validate(result)
