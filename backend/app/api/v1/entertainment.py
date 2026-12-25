"""Owner/browser entertainment session lifecycle endpoints (Stage 3.3 PR D, PR F, PR G).

Implements start, list, current, detail, resume (D1), durable Pause/Stop commands,
and owner-authorized recovery waiver (D3).
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.commands import OwnerCommandResponse
from app.schemas.entertainment import (
    CurrentEntertainmentSessionResponse,
    EntertainmentSessionDetailResponse,
    EntertainmentSessionListResponse,
    EntertainmentSessionResumeRequest,
    EntertainmentSessionStartRequest,
)
from app.schemas.recovery import RecoveryWaiveRequest, RecoveryWaiveResponse
from app.services import (
    command_service,
    entertainment_service,
    idempotency_service,
    recovery_service,
)

router = APIRouter(prefix="/entertainment-sessions", tags=["entertainment"])


@router.post(
    "",
    response_model=EntertainmentSessionDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_entertainment_session(
    payload: EntertainmentSessionStartRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EntertainmentSessionDetailResponse:
    """Start a new entertainment session bound to one active enrolled device."""
    detail, _replayed = entertainment_service.start_entertainment_session(
        engine,
        device_id=payload.device_id,
        activity_label=payload.activity_label,
        notes=payload.notes,
        idempotency_key=idempotency_key,
    )
    return detail


@router.get("", response_model=EntertainmentSessionListResponse)
def list_entertainment_sessions(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EntertainmentSessionListResponse:
    """Strictly read-only paginated listing ordered started_at DESC, id DESC."""
    return entertainment_service.list_entertainment_sessions(
        session_factory,
        status=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get("/current", response_model=CurrentEntertainmentSessionResponse)
def get_current_entertainment_session(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> CurrentEntertainmentSessionResponse:
    """Strictly read-only current non-terminal entertainment session summary."""
    return entertainment_service.get_current_entertainment_session(session_factory)


@router.get("/{session_id}", response_model=EntertainmentSessionDetailResponse)
def get_entertainment_session_detail(
    session_id: str,
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> EntertainmentSessionDetailResponse:
    """Strictly read-only entertainment session detail with segments, leases, and command summary."""
    return entertainment_service.get_entertainment_session_detail(
        session_factory,
        session_id=session_id,
    )


@router.post("/{session_id}/resume", response_model=EntertainmentSessionDetailResponse)
def resume_entertainment_session(
    session_id: str,
    engine: Annotated[Engine, Depends(get_db_engine)],
    payload: Annotated[EntertainmentSessionResumeRequest | None, Body()] = None,
) -> EntertainmentSessionDetailResponse:
    """Resume a paused entertainment session atomically inside BEGIN IMMEDIATE (D1)."""
    device_id = payload.device_id if payload is not None else None
    return entertainment_service.resume_entertainment_session(
        engine,
        session_id=session_id,
        device_id=device_id,
    )


@router.post(
    "/{session_id}/pause",
    response_model=OwnerCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def pause_entertainment_session(
    session_id: str,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> OwnerCommandResponse:
    """Request a durable Pause command (HTTP 202 pending agent completion)."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    result, http_status = command_service.request_session_command(
        engine,
        session_id=session_id,
        command_type="pause",
        idempotency_key=idempotency_key,
    )
    response.status_code = http_status
    return result


@router.post(
    "/{session_id}/stop",
    response_model=OwnerCommandResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def stop_entertainment_session(
    session_id: str,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> OwnerCommandResponse:
    """Request a durable Stop command (HTTP 202 active; HTTP 200 clean already-paused)."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    result, http_status = command_service.request_session_command(
        engine,
        session_id=session_id,
        command_type="stop",
        idempotency_key=idempotency_key,
    )
    response.status_code = http_status
    return result


@router.post("/{session_id}/recovery/waive", response_model=RecoveryWaiveResponse)
def waive_entertainment_recovery(
    session_id: str,
    payload: RecoveryWaiveRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RecoveryWaiveResponse:
    """Owner-only audited recovery waiver for eligible expired or revoked leases (D3)."""
    if idempotency_key is None:
        raise idempotency_service.InvalidIdempotencyKeyError(
            "Idempotency-Key header is required."
        )
    return recovery_service.waive_lease_recovery(
        engine,
        session_id=session_id,
        request=payload,
        idempotency_key=idempotency_key,
    )
