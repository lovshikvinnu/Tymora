"""Owner/browser entertainment session lifecycle endpoints (Stage 3.3 PR D — T4).

Implements start, list, current, detail, and resume (D1) only.
Pause/Stop command endpoints belong to PR F (T6); lease engine belongs to PR E (T5);
recovery waiver belongs to PR G (T7).
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, Query, status
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.database.dependencies import get_db_engine, get_session_factory
from app.schemas.entertainment import (
    CurrentEntertainmentSessionResponse,
    EntertainmentSessionDetailResponse,
    EntertainmentSessionListResponse,
    EntertainmentSessionResumeRequest,
    EntertainmentSessionStartRequest,
)
from app.services import entertainment_service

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
