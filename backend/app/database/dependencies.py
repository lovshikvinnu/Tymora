"""FastAPI database dependency helpers backed by application.state."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker


class DatabaseStateError(RuntimeError):
    """Raised when database resources are missing from FastAPI application state."""


def get_db_engine(request: Request) -> Engine:
    """Return the application SQLAlchemy Engine initialized during lifespan startup."""
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise DatabaseStateError(
            "Application database engine is not initialized; lifespan startup has not run or failed."
        )
    return engine


def get_session_factory(request: Request) -> sessionmaker[Session]:
    """Return the application sessionmaker initialized during lifespan startup."""
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is None:
        raise DatabaseStateError(
            "Application database session factory is not initialized; lifespan startup has not run or failed."
        )
    return factory


def get_db_session(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> Iterator[Session]:
    """Yield a short-lived synchronous SQLAlchemy Session without auto-committing."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
