"""Owner/browser enforcement target management endpoints (Stage 3.3 PR D — T4)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.targets import (
    DeviceTargetsResponse,
    TargetItemResponse,
    TargetsPutRequest,
)
from app.services import target_service
from app.services.target_service import TargetInputSpec

router = APIRouter(prefix="/devices/{device_id}/targets", tags=["targets"])


@router.get("", response_model=DeviceTargetsResponse)
def get_targets(
    device_id: str,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> DeviceTargetsResponse:
    """Strictly read-only fetch of a device's target list, version, and hash."""
    view = target_service.get_device_targets(session_factory, device_id=device_id)
    return DeviceTargetsResponse(
        device_id=view.device_id,
        target_version=view.target_version,
        target_hash=view.target_hash,
        targets=[TargetItemResponse.model_validate(item) for item in view.targets],
        changed=None,
    )


@router.put("", response_model=DeviceTargetsResponse)
def put_targets(
    device_id: str,
    payload: TargetsPutRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> DeviceTargetsResponse:
    """Replace a device's targets; creates a new immutable snapshot only when canonical hash changes."""
    specs = [
        TargetInputSpec(
            target_key=t.target_key,
            display_name=t.display_name,
            enabled=t.enabled,
            force_terminate=t.force_terminate,
        )
        for t in payload.targets
    ]
    view = target_service.replace_device_targets(
        engine,
        device_id=device_id,
        targets=specs,
    )
    return DeviceTargetsResponse(
        device_id=view.device_id,
        target_version=view.target_version,
        target_hash=view.target_hash,
        targets=[TargetItemResponse.model_validate(item) for item in view.targets],
        changed=view.changed,
    )
