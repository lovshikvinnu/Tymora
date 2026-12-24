"""HMAC-authenticated agent command polling, acknowledgement, and completion endpoints (Stage 3.3 PR F — T6).

Implements strictly ONLY the 3 T6 agent endpoints:
- GET  /api/v1/agent/commands/next
- POST /api/v1/agent/commands/{command_id}/ack
- POST /api/v1/agent/commands/{command_id}/complete

Recovery waiver and background reconciler belong to PR G (T7).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.agent_auth import (
    require_authenticated_device,
    require_authenticated_device_for_final_report,
)
from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.commands import (
    AgentCommandAckRequest,
    AgentCommandAckResponse,
    AgentCommandCompleteRequest,
    AgentCommandCompleteResponse,
    AgentNextCommandResponse,
)
from app.services import command_service, idempotency_service
from app.services.device_service import AuthenticatedDevice

router = APIRouter(prefix="/agent/commands", tags=["agent"])


@router.get("/next", response_model=AgentNextCommandResponse)
def poll_next_command(
    response: Response,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> AgentNextCommandResponse:
    """Strictly read-only at-least-once poll for the authenticated device's next command."""
    response.headers["Cache-Control"] = "no-store"
    return command_service.get_next_command_for_device(
        session_factory,
        device_id=device.device_id,
    )


@router.post("/{command_id}/ack", response_model=AgentCommandAckResponse)
def acknowledge_command(
    command_id: str,
    response: Response,
    device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    engine: Annotated[Engine, Depends(get_db_engine)],
    payload: Annotated[AgentCommandAckRequest | None, Body()] = None,
) -> AgentCommandAckResponse:
    """Idempotently acknowledge an exact pending command bound to this device."""
    response.headers["Cache-Control"] = "no-store"
    return command_service.acknowledge_command(
        engine,
        device_id=device.device_id,
        command_id=command_id,
        body_device_id=payload.device_id if payload is not None else None,
    )


@router.post("/{command_id}/complete", response_model=AgentCommandCompleteResponse)
def complete_command(
    command_id: str,
    response: Response,
    payload: AgentCommandCompleteRequest,
    device: Annotated[
        AuthenticatedDevice, Depends(require_authenticated_device_for_final_report)
    ],
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AgentCommandCompleteResponse:
    """Atomically settle bound lease (if any), close segment, and finalize command/session."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    response.headers["Cache-Control"] = "no-store"
    return command_service.complete_command(
        engine,
        device_id=device.device_id,
        command_id=command_id,
        request=payload,
        idempotency_key=idempotency_key,
    )
