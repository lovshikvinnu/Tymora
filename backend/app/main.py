"""Tymora FastAPI application factory and entrypoint."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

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
from app.services.recovery_service import (
    RECONCILER_INTERVAL_SECONDS,
    reconciler_loop,
    run_startup_entertainment_integrity_scan,
)


def _clear_database_state(application: FastAPI) -> None:
    application.state.db_engine = None
    application.state.db_session_factory = None
    application.state.default_policy_id = None
    application.state.crypto_context = None
    application.state.reconciler_task = None
    application.state.reconciler_stop_event = None


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite engine, validated crypto keys, policies, integrity scan, and reconciler."""
    resolved_settings: Settings = application.state.settings
    engine = build_engine(
        resolved_settings.database_url,
        busy_timeout_ms=resolved_settings.sqlite_busy_timeout_ms,
    )
    reconciler_task: asyncio.Task[None] | None = None
    reconciler_stop_event = asyncio.Event()
    try:
        crypto_context = load_and_validate_crypto_context(resolved_settings)
        default_policy_id = initialize_default_policy(engine)
        initialize_default_entertainment_policy(engine)
        recover_interrupted_focus_sessions(engine)
        # Read-only startup integrity scan MUST succeed before starting reconciler or serving.
        run_startup_entertainment_integrity_scan(engine, crypto_context=crypto_context)
        session_factory = create_session_factory(engine)
        application.state.db_engine = engine
        application.state.db_session_factory = session_factory
        application.state.default_policy_id = default_policy_id
        application.state.crypto_context = crypto_context
        reconciler_task = asyncio.create_task(
            reconciler_loop(
                engine,
                reconciler_stop_event,
                interval_seconds=RECONCILER_INTERVAL_SECONDS,
            )
        )
        application.state.reconciler_task = reconciler_task
        application.state.reconciler_stop_event = reconciler_stop_event
    except BaseException:
        if reconciler_task is not None:
            reconciler_stop_event.set()
            with suppress(asyncio.CancelledError):
                await reconciler_task
        _clear_database_state(application)
        engine.dispose()
        raise

    try:
        yield
    finally:
        if reconciler_task is not None:
            reconciler_stop_event.set()
            with suppress(asyncio.CancelledError):
                await reconciler_task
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
