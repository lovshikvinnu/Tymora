"""Synchronous SQLAlchemy 2.x database engine, pragmas, and transaction helpers."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return
    db_path = url.database
    if not db_path or db_path == ":memory:" or db_path.startswith("file:"):
        return
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def build_engine(database_url: str, busy_timeout_ms: int = 5000) -> Engine:
    """Create a configured synchronous SQLAlchemy engine."""
    _ensure_sqlite_parent_dir(database_url)
    url = make_url(database_url)
    is_sqlite = url.get_backend_name() == "sqlite"

    connect_args: dict[str, Any] = {}
    if is_sqlite:
        connect_args["check_same_thread"] = False

    engine = create_engine(
        database_url,
        connect_args=connect_args,
        future=True,
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
            # Manage transaction boundaries explicitly in SQLAlchemy for BEGIN / BEGIN IMMEDIATE.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode = WAL;")
                cursor.execute("PRAGMA foreign_keys = ON;")
                cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
            finally:
                cursor.close()

        @event.listens_for(engine, "begin")
        def _begin_sqlite_transaction(conn: Connection) -> None:
            mode = conn.info.pop("sqlite_begin_mode", "DEFERRED")
            if mode == "IMMEDIATE":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                conn.exec_driver_sql("BEGIN")

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a synchronous session factory bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def immediate_transaction(engine: Engine) -> Iterator[Session]:
    """Open an atomic write session using BEGIN IMMEDIATE on SQLite."""
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            conn.info["sqlite_begin_mode"] = "IMMEDIATE"
        with conn.begin():
            with Session(bind=conn, autoflush=False, expire_on_commit=False) as session:
                yield session
                session.flush()


@contextmanager
def read_session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    """Open a read-only database session without mutating state."""
    with session_factory() as session:
        yield session


def get_engine(settings: Settings | None = None) -> Engine:
    """Create an engine from application settings."""
    resolved = settings or get_settings()
    return build_engine(resolved.database_url, resolved.sqlite_busy_timeout_ms)
