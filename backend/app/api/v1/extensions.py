"""Extension quote creation and explicit confirmation endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy import Engine

from app.core.exceptions import BadRequestError
from app.database.dependencies import get_db_engine
from app.schemas.debt import (
    ExtensionAuthorizationResponse,
    ExtensionConfirmRequest,
    ExtensionQuoteCreateRequest,
    ExtensionQuoteResponse,
)
from app.services import debt_service

router = APIRouter(prefix="/extension-requests", tags=["extensions"])


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise BadRequestError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required for this operation.",
        )
    return idempotency_key


@router.post(
    "",
    response_model=ExtensionQuoteResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_extension_quote(
    payload: ExtensionQuoteCreateRequest,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExtensionQuoteResponse:
    """Create (or replay) a non-binding extension quote."""
    required_key = _require_idempotency_key(idempotency_key)
    result = debt_service.create_extension_quote(
        engine,
        entertainment_session_id=payload.entertainment_session_id,
        requested_seconds=payload.requested_seconds,
        idempotency_key=required_key,
    )
    return ExtensionQuoteResponse.model_validate(result)


@router.post(
    "/{request_id}/confirm",
    response_model=ExtensionAuthorizationResponse,
    status_code=status.HTTP_201_CREATED,
)
def confirm_extension_request(
    request_id: str,
    payload: ExtensionConfirmRequest,
    response: Response,
    engine: Annotated[Engine, Depends(get_db_engine)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExtensionAuthorizationResponse:
    """Explicitly confirm an immutable extension quote and create authorization exposure."""
    required_key = _require_idempotency_key(idempotency_key)
    result = debt_service.confirm_extension_request(
        engine,
        request_id=request_id,
        idempotency_key=required_key,
        payload=payload.model_dump(),
    )
    response.status_code = (
        status.HTTP_200_OK if result.replayed else status.HTTP_201_CREATED
    )
    return ExtensionAuthorizationResponse.model_validate(result)
