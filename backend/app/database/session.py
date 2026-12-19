"""Synchronous SQLAlchemy 2.x database engine, pragmas, and transaction helpers."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

_ALLOWED_SQLITE_DRIVERS = {"sqlite", "sqlite+pysqlite"}


def _validate_sync_sqlite_url(database_url: str) -> None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise ValueError(
            f"Unsupported database backend {url.get_backend_name()!r}; v0.1 supports only synchronous SQLite."
        )
    if url.drivername.lower() not in _ALLOWED_SQLITE_DRIVERS:
        raise ValueError(
            f"Unsupported SQLite driver {url.drivername!r}; allowed synchronous drivers: {sorted(_ALLOWED_SQLITE_DRIVERS)}."
        )
    if not url.database:
        raise ValueError("SQLite database URL must include a database path or ':memory:'.")


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    url = make_url(database_url)
    db_path = url.database
    if not db_path or db_path == ":memory:" or db_path.startswith("file:"):
        return
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def build_engine(database_url: str, busy_timeout_ms: int = 5000) -> Engine:
    """Create a configured synchronous SQLAlchemy SQLite engine."""
    _validate_sync_sqlite_url(database_url)
    _ensure_sqlite_parent_dir(database_url)

    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},
        future=True,
    )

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
