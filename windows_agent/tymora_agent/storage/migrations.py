"""Versioned local SQLite schema migrations using ``PRAGMA user_version`` (Slice G).

Contains ONLY local agent metadata, append-only recovery journal, and immutable-payload
durable usage-report outbox. Wallet and debt tables belong exclusively to the backend.
"""

from __future__ import annotations

import sqlite3

from tymora_agent.storage.errors import UnsupportedSchemaVersionError

CURRENT_SCHEMA_VERSION = 1

_MIGRATION_1_SQL: tuple[str, ...] = (
    """
    CREATE TABLE agent_metadata (
        key TEXT PRIMARY KEY NOT NULL,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (length(trim(key)) >= 1),
        CHECK (
            lower(key) NOT LIKE '%secret%'
            AND lower(key) NOT LIKE '%hmac%'
            AND lower(key) NOT LIKE '%credential%'
            AND lower(key) NOT LIKE '%token%'
            AND lower(key) NOT LIKE '%private_key%'
        )
    )
    """,
    """
    CREATE TABLE recovery_journal (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        reference_id TEXT,
        state TEXT NOT NULL,
        details_json TEXT,
        created_at TEXT NOT NULL,
        CHECK (length(trim(event_type)) >= 1),
        CHECK (state IN ('pending', 'reconciling', 'needs_attention', 'resolved'))
    )
    """,
    "CREATE INDEX ix_recovery_journal_created ON recovery_journal (created_at, id)",
    "CREATE INDEX ix_recovery_journal_state ON recovery_journal (state, id)",
    """
    CREATE TRIGGER trg_recovery_journal_no_update
    BEFORE UPDATE ON recovery_journal
    BEGIN
        SELECT RAISE(ABORT, 'recovery_journal is append-only; UPDATE is prohibited');
    END
    """,
    """
    CREATE TRIGGER trg_recovery_journal_no_delete
    BEFORE DELETE ON recovery_journal
    BEGIN
        SELECT RAISE(ABORT, 'recovery_journal is append-only; DELETE is prohibited');
    END
    """,
    """
    CREATE TABLE report_outbox (
        lease_id TEXT PRIMARY KEY NOT NULL,
        idempotency_key TEXT NOT NULL UNIQUE,
        request_body TEXT NOT NULL,
        created_at TEXT NOT NULL,
        retry_count INTEGER NOT NULL DEFAULT 0,
        last_attempt_at TEXT,
        last_error_code TEXT,
        next_retry_at TEXT,
        acknowledged_at TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        CHECK (length(trim(lease_id)) >= 1),
        CHECK (length(trim(idempotency_key)) >= 1),
        CHECK (length(request_body) >= 2),
        CHECK (retry_count >= 0),
        CHECK (status IN ('pending', 'acknowledged', 'needs_attention')),
        CHECK (
            (status = 'acknowledged' AND acknowledged_at IS NOT NULL)
            OR (status != 'acknowledged' AND acknowledged_at IS NULL)
        )
    )
    """,
    "CREATE INDEX ix_report_outbox_status_retry ON report_outbox (status, next_retry_at, created_at)",
    """
    CREATE TRIGGER trg_report_outbox_immutable_payload
    BEFORE UPDATE ON report_outbox
    WHEN NEW.lease_id != OLD.lease_id
        OR NEW.idempotency_key != OLD.idempotency_key
        OR NEW.request_body != OLD.request_body
        OR NEW.created_at != OLD.created_at
    BEGIN
        SELECT RAISE(ABORT, 'report_outbox identity and request_body are immutable');
    END
    """,
    """
    CREATE TRIGGER trg_report_outbox_no_delete
    BEFORE DELETE ON report_outbox
    BEGIN
        SELECT RAISE(ABORT, 'report_outbox rows cannot be deleted');
    END
    """,
)

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: _MIGRATION_1_SQL,
}


def get_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def apply_migrations(conn: sqlite3.Connection) -> int:
    """Atomically apply pending schema migrations inside ``BEGIN IMMEDIATE``."""
    current = get_schema_version(conn)
    if current > CURRENT_SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"Local agent schema version {current} is newer than supported version {CURRENT_SCHEMA_VERSION}; "
            "refusing to open or modify database."
        )
    if current < 0:
        raise UnsupportedSchemaVersionError(
            f"Invalid negative local agent schema version {current}."
        )
    if current == CURRENT_SCHEMA_VERSION:
        return current

    conn.execute("BEGIN IMMEDIATE")
    try:
        version = get_schema_version(conn)
        if version > CURRENT_SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f"Local agent schema version {version} is newer than supported version {CURRENT_SCHEMA_VERSION}."
            )
        while version < CURRENT_SCHEMA_VERSION:
            next_version = version + 1
            statements = MIGRATIONS[next_version]
            for stmt in statements:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {next_version}")
            version = next_version
        conn.execute("COMMIT")
        return version
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
