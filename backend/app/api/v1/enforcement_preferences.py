"""Owner/browser endpoints for synchronized enforcement preferences (Stage 3.4 PR D)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import BadRequestError
from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.enforcement_preferences import (
    EnforcementPreferencesResponse,
    EnforcementPreferencesUpdateRequest,
    EnforcementPreferencesUpdateResponse,
)
from app.services import enforcement_preferences_service

router = APIRouter(prefix="/enforcement-preferences", tags=["enforcement-preferences"])


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise BadRequestError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required for this operation.",
        )
    return idempotency_key


@router.get("", response_model=EnforcementPreferencesResponse)
def get_enforcement_preferences(
    response: Response,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> EnforcementPreferencesResponse:
    """Strictly read-only fetch of the current enforcement preferences snapshot."""
    result = enforcement_preferences_service.get_preferences(session_factory)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EnforcementPreferencesResponse.model_validate(result)


@router.put("", response_model=EnforcementPreferencesUpdateResponse)
def put_enforcement_preferences(
    payload: EnforcementPreferencesUpdateRequest,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EnforcementPreferencesUpdateResponse:
    """Atomically update singleton enforcement preferences with idempotency and revision tracking."""
    required_key = _require_idempotency_key(idempotency_key)
    result = enforcement_preferences_service.update_preferences(
        engine,
        schema_version=payload.schema_version,
        exhaustion_mode=payload.exhaustion_mode,
        save_warning_seconds=payload.save_warning_seconds,
        close_wait_seconds=payload.close_wait_seconds,
        notifications=payload.notifications.model_dump(),
        default_extension_seconds=payload.default_extension_seconds,
        idempotency_key=required_key,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EnforcementPreferencesUpdateResponse.model_validate(result)
