"""Standard-library SQLite WAL connection manager with integrity and ACL safety (Slice G)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys
from typing import Iterator

from tymora_agent.platform.windows_acl import (
    protect_directory_current_user,
    protect_file_current_user,
)
from tymora_agent.storage.errors import (
    CorruptDatabaseError,
    DatabaseIntegrityError,
    UnsupportedSchemaVersionError,
)
from tymora_agent.storage.migrations import apply_migrations, get_schema_version

SQLITE_BUSY_TIMEOUT_MS = 5000
_SQLITE_HEADER = b"SQLite format 3\x00"


def _configure_connection(conn: sqlite3.Connection) -> None:
    """Apply and verify mandatory WAL, FK, busy timeout, and FULL sync PRAGMAs."""
    jm_row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
    if jm_row is None or str(jm_row[0]).lower() != "wal":
        raise DatabaseIntegrityError(f"Failed to enable SQLite WAL mode (got {jm_row!r}).")

    conn.execute("PRAGMA foreign_keys = ON")
    fk_row = conn.execute("PRAGMA foreign_keys").fetchone()
    if fk_row is None or int(fk_row[0]) != 1:
        raise DatabaseIntegrityError(f"Failed to enable SQLite foreign_keys (got {fk_row!r}).")

    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    bt_row = conn.execute("PRAGMA busy_timeout").fetchone()
    if bt_row is None or int(bt_row[0]) != SQLITE_BUSY_TIMEOUT_MS:
        raise DatabaseIntegrityError(f"Failed to set busy_timeout={SQLITE_BUSY_TIMEOUT_MS} (got {bt_row!r}).")

    conn.execute("PRAGMA synchronous = FULL")
    sync_row = conn.execute("PRAGMA synchronous").fetchone()
    if sync_row is None or int(sync_row[0]) != 2:  # FULL == 2
        raise DatabaseIntegrityError(f"Failed to set synchronous=FULL (got {sync_row!r}).")


def verify_sqlite_integrity(conn: sqlite3.Connection) -> None:
    """Verify full SQLite page integrity and foreign-key consistency."""
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError as exc:
        raise CorruptDatabaseError(f"SQLite integrity_check failed: {exc}") from exc
    if not rows or len(rows) != 1 or str(rows[0][0]).lower() != "ok":
        raise CorruptDatabaseError(f"SQLite integrity_check reported corruption: {rows!r}")

    fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_violations:
        raise DatabaseIntegrityError(
            f"SQLite foreign_key_check reported violations: {fk_violations!r}"
        )


def _preflight_existing_file(db_path: Path) -> None:
    """Reject corrupt/non-SQLite files without modifying or deleting a single byte."""
    if not db_path.exists():
        return
    size = db_path.stat().st_size
    if size == 0:
        raise CorruptDatabaseError(
            f"Existing agent database file is empty and preserved untouched: {db_path}"
        )
    if size < len(_SQLITE_HEADER):
        raise CorruptDatabaseError(
            f"Existing agent database file is truncated and preserved untouched: {db_path}"
        )
    with db_path.open("rb") as fh:
        header = fh.read(len(_SQLITE_HEADER))
    if header != _SQLITE_HEADER:
        raise CorruptDatabaseError(
            f"Existing agent database file has invalid SQLite header and is preserved untouched: {db_path}"
        )


class AgentDatabase:
    """Independent local SQLite WAL store for agent metadata, recovery journal, and outbox."""

    def __init__(self, db_path: Path, *, enforce_windows_acl: bool = True) -> None:
        self._db_path = Path(db_path).expanduser().resolve()
        self._enforce_windows_acl = enforce_windows_acl
        self._conn: sqlite3.Connection | None = None
        self._owner_sid: str | None = None

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def owner_sid(self) -> str | None:
        return self._owner_sid

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    def connect(self) -> sqlite3.Connection:
        """Open a fresh configured SQLite connection (for safe per-thread concurrency)."""
        conn = sqlite3.connect(
            str(self._db_path),
            isolation_level=None,  # Explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK only
            timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0,
        )
        conn.row_factory = sqlite3.Row
        try:
            _configure_connection(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def initialize(self) -> int:
        """Protect directory, validate integrity, apply migrations atomically, and keep primary handle."""
        if self._conn is not None:
            return get_schema_version(self._conn)

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        if self._enforce_windows_acl and sys.platform == "win32":
            self._owner_sid = protect_directory_current_user(self._db_path.parent)

        # Fail closed BEFORE opening if an existing file is corrupt/truncated/non-SQLite.
        _preflight_existing_file(self._db_path)

        try:
            conn = self.connect()
        except sqlite3.DatabaseError as exc:
            raise CorruptDatabaseError(
                f"Failed to open local agent database (preserved untouched): {exc}"
            ) from exc

        try:
            verify_sqlite_integrity(conn)
            version = apply_migrations(conn)
            verify_sqlite_integrity(conn)
            if self._enforce_windows_acl and sys.platform == "win32":
                for candidate in (
                    self._db_path,
                    Path(f"{self._db_path}-wal"),
                    Path(f"{self._db_path}-shm"),
                ):
                    if candidate.exists():
                        protect_file_current_user(candidate, sid=self._owner_sid)
        except (CorruptDatabaseError, UnsupportedSchemaVersionError, DatabaseIntegrityError):
            conn.close()
            self._conn = None
            raise
        except sqlite3.DatabaseError as exc:
            conn.close()
            self._conn = None
            raise CorruptDatabaseError(
                f"Database error during initialization (preserved untouched): {exc}"
            ) from exc
        except Exception:
            conn.close()
            self._conn = None
            raise

        self._conn = conn
        return version

    def get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise DatabaseIntegrityError("AgentDatabase is not initialized.")
        return self._conn

    @contextmanager
    def immediate_transaction(self, *, connection: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
        """Run an explicit ``BEGIN IMMEDIATE`` write transaction with guaranteed rollback on error."""
        conn = connection if connection is not None else self.get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        conn = self._conn
        if conn is not None:
            self._conn = None
            conn.close()

    def __enter__(self) -> AgentDatabase:
        self.initialize()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
