"""HMAC-authenticated read-only agent endpoint for enforcement preferences (Stage 3.4 PR D)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session, sessionmaker

from app.core.agent_auth import require_authenticated_device
from app.database.dependencies import get_session_factory
from app.schemas.enforcement_preferences import EnforcementPreferencesResponse
from app.services import enforcement_preferences_service
from app.services.device_service import AuthenticatedDevice

router = APIRouter(prefix="/agent", tags=["agent"])


@router.get("/enforcement-preferences", response_model=EnforcementPreferencesResponse)
def get_agent_enforcement_preferences(
    response: Response,
    _device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> EnforcementPreferencesResponse:
    """Strictly read-only preference snapshot for an authenticated active device.

    Preserves last_seen_at (updated by HMAC auth) and never updates last_heartbeat_at.
    """
    result = enforcement_preferences_service.get_preferences(session_factory)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EnforcementPreferencesResponse.model_validate(result)
