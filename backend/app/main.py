"""Tymora FastAPI application factory and entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.key_custody import load_and_validate_crypto_context
from app.core.logging import configure_logging
from app.core.security import configure_security
from app.database.session import build_engine, create_session_factory
from app.services.entertainment_policy_service import (
    initialize_default_entertainment_policy,
)
from app.services.focus_service import recover_interrupted_focus_sessions
from app.services.policy_service import initialize_default_policy


def _clear_database_state(application: FastAPI) -> None:
    application.state.db_engine = None
    application.state.db_session_factory = None
    application.state.default_policy_id = None
    application.state.crypto_context = None


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite engine, validated crypto keys, default policies, and session factory."""
    resolved_settings: Settings = application.state.settings
    engine = build_engine(
        resolved_settings.database_url,
        busy_timeout_ms=resolved_settings.sqlite_busy_timeout_ms,
    )
    try:
        crypto_context = load_and_validate_crypto_context(resolved_settings)
        default_policy_id = initialize_default_policy(engine)
        initialize_default_entertainment_policy(engine)
        recover_interrupted_focus_sessions(engine)
        session_factory = create_session_factory(engine)
        application.state.db_engine = engine
        application.state.db_session_factory = session_factory
        application.state.default_policy_id = default_policy_id
        application.state.crypto_context = crypto_context
    except BaseException:
        _clear_database_state(application)
        engine.dispose()
        raise

    try:
        yield
    finally:
        _clear_database_state(application)
        engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    application = FastAPI(
        title="Tymora API",
        version="0.1.0",
        description="Personal time-intelligence and productivity reward system.",
        docs_url="/api/v1/docs",
        redoc_url="/api/v1/redoc",
        openapi_url="/api/v1/openapi.json",
        lifespan=_lifespan,
    )
    application.state.settings = resolved_settings
    _clear_database_state(application)

    register_exception_handlers(application)
    configure_security(application, resolved_settings)
    application.include_router(api_v1_router)

    return application


app = create_app()
