"""Alembic migration environment for Tymora."""

import os
from logging.config import fileConfig
from typing import Any

from alembic import context

from app.core.config import get_settings
from app.database.session import build_engine
from app.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _set_sqlite_foreign_keys(driver_conn: Any, *, enabled: bool) -> int:
    """Toggle SQLite PRAGMA foreign_keys outside any transaction and verify state."""
    if getattr(driver_conn, "in_transaction", False):
        raise RuntimeError(
            "Cannot change SQLite PRAGMA foreign_keys while a DBAPI transaction is active."
        )
    mode = "ON" if enabled else "OFF"
    expected = 1 if enabled else 0
    cursor = driver_conn.cursor()
    try:
        cursor.execute(f"PRAGMA foreign_keys = {mode};")
        row = cursor.execute("PRAGMA foreign_keys;").fetchone()
    finally:
        cursor.close()
    actual = int(row[0]) if row is not None else -1
    if actual != expected:
        raise RuntimeError(
            f"SQLite PRAGMA foreign_keys verification failed: expected {expected}, got {actual}."
        )
    return actual


def _resolve_database_url() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    if "db_url" in x_args and x_args["db_url"]:
        return str(x_args["db_url"])
    env_url = os.environ.get("TYMORA_DATABASE_URL")
    if env_url:
        return env_url
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return get_settings().database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _resolve_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = _resolve_database_url()
    settings = get_settings()
    connectable = build_engine(url, busy_timeout_ms=settings.sqlite_busy_timeout_ms)

    try:
        with connectable.connect() as connection:
            driver_conn = connection.connection.driver_connection
            if connection.in_transaction() or getattr(driver_conn, "in_transaction", False):
                raise RuntimeError(
                    "Migration connection unexpectedly started with an active transaction."
                )

            _set_sqlite_foreign_keys(driver_conn, enabled=False)
            migration_error: BaseException | None = None
            try:
                with connection.begin():
                    context.configure(
                        connection=connection,
                        target_metadata=target_metadata,
                        render_as_batch=True,
                        compare_type=True,
                        transactional_ddl=True,
                    )
                    with context.begin_transaction():
                        context.run_migrations()
                    violations = connection.exec_driver_sql(
                        "PRAGMA foreign_key_check;"
                    ).fetchall()
                    if violations:
                        raise RuntimeError(
                            f"SQLite PRAGMA foreign_key_check detected violations: {violations!r}"
                        )
            except BaseException as exc:
                migration_error = exc
                raise
            finally:
                try:
                    if connection.in_transaction() or getattr(
                        driver_conn, "in_transaction", False
                    ):
                        raise RuntimeError(
                            "Cannot restore PRAGMA foreign_keys while a transaction is still active."
                        )
                    _set_sqlite_foreign_keys(driver_conn, enabled=True)
                except BaseException as restore_exc:
                    try:
                        connection.invalidate()
                    finally:
                        connectable.dispose()
                    if migration_error is not None:
                        raise RuntimeError(
                            f"Migration failed ({migration_error}) and foreign-key restoration failed ({restore_exc})."
                        ) from restore_exc
                    raise RuntimeError(
                        f"Failed to restore SQLite PRAGMA foreign_keys=ON after migration: {restore_exc}"
                    ) from restore_exc
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
