"""Owner/browser temporary target exclusion endpoints (Stage 3.4 PR E).

Mounted under /api/v1/devices/{device_id}/target-exclusions so strict browser-only
Host/Origin/Sec-Fetch-Site/X-Tymora-Request CSRF protections apply to all methods.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import BadRequestError
from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.target_exclusions import (
    DeviceTargetExclusionsResponse,
    TargetExclusionCreateRequest,
    TargetExclusionMutationResponse,
    TargetExclusionRestoreRequest,
)
from app.services import target_exclusion_service

router = APIRouter(
    prefix="/devices/{device_id}/target-exclusions",
    tags=["target-exclusions"],
)


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise BadRequestError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required for this operation.",
        )
    return idempotency_key


@router.get("", response_model=DeviceTargetExclusionsResponse)
def list_target_exclusions(
    device_id: str,
    response: Response,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    include_terminal: Annotated[bool, Query()] = True,
) -> DeviceTargetExclusionsResponse:
    """Strictly read-only list of temporary exclusions for a device."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return target_exclusion_service.list_exclusions_for_device(
        session_factory,
        device_id=device_id,
        include_terminal=include_terminal,
    )


@router.post("", response_model=TargetExclusionMutationResponse)
def create_target_exclusion(
    device_id: str,
    payload: TargetExclusionCreateRequest,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TargetExclusionMutationResponse:
    """Request a fixed 30-minute temporary exclusion for one configured enabled target."""
    required_key = _require_idempotency_key(idempotency_key)
    result = target_exclusion_service.request_exclusion(
        engine,
        device_id=device_id,
        target_id=payload.target_id,
        idempotency_key=required_key,
    )
    response.status_code = result.status_code
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return result.response


@router.post("/{exclusion_id}/restore", response_model=TargetExclusionMutationResponse)
def restore_target_exclusion(
    device_id: str,
    exclusion_id: str,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    payload: Annotated[TargetExclusionRestoreRequest | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TargetExclusionMutationResponse:
    """Request early restoration of a temporary target exclusion."""
    _ = payload
    required_key = _require_idempotency_key(idempotency_key)
    result = target_exclusion_service.restore_exclusion(
        engine,
        device_id=device_id,
        exclusion_id=exclusion_id,
        idempotency_key=required_key,
    )
    response.status_code = result.status_code
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return result.response
