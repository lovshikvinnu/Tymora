"""Manual focus session lifecycle, read, and recovery review endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.database.dependencies import get_db_engine, get_db_session
from app.schemas.focus import (
    CurrentFocusSessionResponse,
    FocusSessionCompleteResponse,
    FocusSessionDetailResponse,
    FocusSessionListResponse,
    FocusSessionReviewRequest,
    FocusSessionReviewResponse,
    FocusSessionStartRequest,
    FocusStatus,
)
from app.services import focus_service

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", response_model=FocusSessionDetailResponse, status_code=status.HTTP_201_CREATED)
def start_session(
    payload: FocusSessionStartRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> FocusSessionDetailResponse:
    """Start a new active manual focus session with segment #1."""
    return focus_service.start_focus_session(
        engine,
        title=payload.title,
        category=payload.category,
        notes=payload.notes,
        session_mode=payload.session_mode,
        idempotency_key=idempotency_key,
    )


@router.get("", response_model=FocusSessionListResponse)
def list_sessions(
    session: Annotated[Session, Depends(get_db_session)],
    session_status: Annotated[FocusStatus | None, Query(alias="status")] = None,
    category: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FocusSessionListResponse:
    """List focus sessions strictly read-only, ordered newest first."""
    return focus_service.list_focus_sessions(
        session,
        status=session_status,
        category=category,
        limit=limit,
        offset=offset,
    )


# Registered strictly before /{session_id} so 'current' is never treated as a session_id.
@router.get("/current", response_model=CurrentFocusSessionResponse)
def get_current_session(
    session: Annotated[Session, Depends(get_db_session)],
) -> CurrentFocusSessionResponse:
    """Return the current non-terminal focus session or null when idle (read-only)."""
    return focus_service.get_current_focus_session(session)


@router.get("/{session_id}", response_model=FocusSessionDetailResponse)
def get_session(
    session_id: str,
    session: Annotated[Session, Depends(get_db_session)],
) -> FocusSessionDetailResponse:
    """Return full focus session detail with segments and audit trails (read-only)."""
    return focus_service.get_focus_session_detail(session, session_id)


@router.post("/{session_id}/pause", response_model=FocusSessionDetailResponse)
def pause_session(
    session_id: str,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> FocusSessionDetailResponse:
    """Pause an active focus session or trigger 4h recovery review."""
    return focus_service.pause_focus_session(engine, session_id)


@router.post("/{session_id}/resume", response_model=FocusSessionDetailResponse)
def resume_session(
    session_id: str,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> FocusSessionDetailResponse:
    """Resume a paused focus session while enforcing ADR-010 mutual exclusion."""
    return focus_service.resume_focus_session(engine, session_id)


@router.post("/{session_id}/complete", response_model=FocusSessionCompleteResponse)
def complete_session(
    session_id: str,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> FocusSessionCompleteResponse:
    """Atomically complete an active or paused focus session and settle rewards."""
    return focus_service.complete_focus_session(
        engine,
        session_id,
        idempotency_key=idempotency_key,
    )


@router.post("/{session_id}/cancel", response_model=FocusSessionDetailResponse)
def cancel_session(
    session_id: str,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> FocusSessionDetailResponse:
    """Cancel an active or paused focus session without granting credits."""
    return focus_service.cancel_focus_session(engine, session_id)


@router.post("/{session_id}/review", response_model=FocusSessionReviewResponse)
def review_session(
    session_id: str,
    payload: FocusSessionReviewRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> FocusSessionReviewResponse:
    """Resolve an interrupted needs_review focus session with mandatory audit trail."""
    return focus_service.review_focus_session(
        engine,
        session_id,
        action=payload.action,
        review_note=payload.review_note,
        approved_active_seconds=payload.approved_active_seconds,
        idempotency_key=idempotency_key,
    )
