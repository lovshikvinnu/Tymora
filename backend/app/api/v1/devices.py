"""Owner/browser device listing and revocation endpoints (Stage 3.3 PR C — T2)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import BadRequestError
from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.enforcement import (
    DeviceDisplayNameUpdateRequest,
    DeviceDisplayNameUpdateResponse,
    DeviceListResponse,
    DeviceResponse,
    DeviceRevokeRequest,
    DeviceRevokeResponse,
)
from app.services import device_service

router = APIRouter(prefix="/devices", tags=["devices"])


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise BadRequestError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required for this operation.",
        )
    return idempotency_key


@router.get("", response_model=DeviceListResponse)
def list_devices(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> DeviceListResponse:
    """Strictly read-only owner listing ordered created_at DESC, id DESC."""
    devices = device_service.list_devices(session_factory)
    return DeviceListResponse(
        devices=[DeviceResponse.model_validate(device) for device in devices]
    )


@router.post("/{device_id}/revoke", response_model=DeviceRevokeResponse)
def revoke_device(
    device_id: str,
    payload: DeviceRevokeRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DeviceRevokeResponse:
    """Owner-only device revocation with explicit reason ('decommission' | 'compromise')."""
    required_key = _require_idempotency_key(idempotency_key)
    result = device_service.revoke_device(
        engine,
        device_id=device_id,
        reason=payload.reason,
        review_note=payload.review_note,
        idempotency_key=required_key,
    )
    return DeviceRevokeResponse.model_validate(result)


@router.patch("/{device_id}/display-name", response_model=DeviceDisplayNameUpdateResponse)
def update_device_display_name(
    device_id: str,
    payload: DeviceDisplayNameUpdateRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> DeviceDisplayNameUpdateResponse:
    """Owner-only device friendly-name update with append-only management audit."""
    required_key = _require_idempotency_key(idempotency_key)
    result = device_service.update_device_display_name(
        engine,
        device_id=device_id,
        display_name=payload.display_name,
        idempotency_key=required_key,
    )
    return DeviceDisplayNameUpdateResponse.model_validate(result)
