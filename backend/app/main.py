"""Tymora FastAPI application factory and entrypoint."""

from fastapi import FastAPI

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.security import configure_security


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
    )
    application.state.settings = resolved_settings

    register_exception_handlers(application)
    configure_security(application, resolved_settings)
    application.include_router(api_v1_router)

    return application


app = create_app()
