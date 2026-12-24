"""FastAPI dependency for HMAC-SHA256 authenticated agent requests."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine

from app.core.key_custody import CryptoRuntimeContext
from app.database.dependencies import get_db_engine
from app.services.device_service import AuthenticatedDevice, authenticate_agent_request


def _get_crypto_context(request: Request) -> CryptoRuntimeContext | None:
    return getattr(request.app.state, "crypto_context", None)


async def require_authenticated_device(
    request: Request,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> AuthenticatedDevice:
    """Verify agent HMAC signature over exact ASGI raw bytes and commit nonce before dispatch."""
    raw_path = request.scope.get("raw_path")
    if raw_path is None:
        raw_path = request.url.path.encode("latin-1")
    query_string = request.scope.get("query_string", b"")
    body = await request.body()
    return authenticate_agent_request(
        engine,
        crypto_context=_get_crypto_context(request),
        method=request.method,
        raw_path=raw_path,
        query_string=query_string,
        headers=request.headers,
        body=body,
    )


async def require_authenticated_device_for_final_report(
    request: Request,
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> AuthenticatedDevice:
    """Authenticate command completion, permitting decommission pre-revocation final reports only.

    Compromised devices remain unconditionally hard-blocked inside authenticate_agent_request().
    Service-layer command_service.complete_command() further verifies pre-revocation command
    and lease timestamps and exact bindings.
    """
    raw_path = request.scope.get("raw_path")
    if raw_path is None:
        raw_path = request.url.path.encode("latin-1")
    query_string = request.scope.get("query_string", b"")
    body = await request.body()
    return authenticate_agent_request(
        engine,
        crypto_context=_get_crypto_context(request),
        method=request.method,
        raw_path=raw_path,
        query_string=query_string,
        headers=request.headers,
        body=body,
        allow_decommissioned_final_report=True,
    )
