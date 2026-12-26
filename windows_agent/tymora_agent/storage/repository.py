"""Typed persistence helpers for agent metadata, recovery journal, and durable report outbox."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import sqlite3

from tymora_agent.storage.errors import (
    DuplicateLeaseReportError,
    ImmutableOutboxError,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class RecoveryJournalEntry:
    id: int
    event_type: str
    reference_id: str | None
    state: str
    details_json: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class OutboxReportRecord:
    lease_id: str
    idempotency_key: str
    request_body: str
    created_at: str
    retry_count: int
    last_attempt_at: str | None
    last_error_code: str | None
    next_retry_at: str | None
    acknowledged_at: str | None
    status: str


def _row_to_outbox(row: sqlite3.Row) -> OutboxReportRecord:
    return OutboxReportRecord(
        lease_id=str(row["lease_id"]),
        idempotency_key=str(row["idempotency_key"]),
        request_body=str(row["request_body"]),
        created_at=str(row["created_at"]),
        retry_count=int(row["retry_count"]),
        last_attempt_at=row["last_attempt_at"],
        last_error_code=row["last_error_code"],
        next_retry_at=row["next_retry_at"],
        acknowledged_at=row["acknowledged_at"],
        status=str(row["status"]),
    )


def set_metadata(
    conn: sqlite3.Connection,
    *,
    key: str,
    value: str,
    updated_at: str | None = None,
) -> None:
    ts = updated_at if updated_at is not None else utc_now_iso()
    conn.execute(
        "INSERT INTO agent_metadata (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, ts),
    )


def get_metadata(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM agent_metadata WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def append_journal_entry(
    conn: sqlite3.Connection,
    *,
    event_type: str,
    state: str,
    reference_id: str | None = None,
    details_json: str | None = None,
    created_at: str | None = None,
) -> int:
    ts = created_at if created_at is not None else utc_now_iso()
    cur = conn.execute(
        "INSERT INTO recovery_journal (event_type, reference_id, state, details_json, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (event_type, reference_id, state, details_json, ts),
    )
    return int(cur.lastrowid)


def list_journal_entries(conn: sqlite3.Connection) -> list[RecoveryJournalEntry]:
    rows = conn.execute(
        "SELECT id, event_type, reference_id, state, details_json, created_at "
        "FROM recovery_journal ORDER BY created_at ASC, id ASC"
    ).fetchall()
    return [
        RecoveryJournalEntry(
            id=int(r["id"]),
            event_type=str(r["event_type"]),
            reference_id=r["reference_id"],
            state=str(r["state"]),
            details_json=r["details_json"],
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


def enqueue_outbox_report(
    conn: sqlite3.Connection,
    *,
    lease_id: str,
    idempotency_key: str,
    request_body: str,
    created_at: str | None = None,
) -> OutboxReportRecord:
    """Persist an exact, immutable usage-report payload before any future network send."""
    ts = created_at if created_at is not None else utc_now_iso()
    try:
        conn.execute(
            "INSERT INTO report_outbox "
            "(lease_id, idempotency_key, request_body, created_at, retry_count, status) "
            "VALUES (?, ?, ?, ?, 0, 'pending')",
            (lease_id, idempotency_key, request_body, ts),
        )
    except sqlite3.IntegrityError as exc:
        raise DuplicateLeaseReportError(
            f"Outbox report already exists for lease_id={lease_id!r} or idempotency_key={idempotency_key!r}."
        ) from exc
    record = get_outbox_report(conn, lease_id)
    assert record is not None
    return record


def get_outbox_report(conn: sqlite3.Connection, lease_id: str) -> OutboxReportRecord | None:
    row = conn.execute(
        "SELECT * FROM report_outbox WHERE lease_id = ?",
        (lease_id,),
    ).fetchone()
    return _row_to_outbox(row) if row is not None else None


def list_pending_outbox_reports(conn: sqlite3.Connection) -> list[OutboxReportRecord]:
    rows = conn.execute(
        "SELECT * FROM report_outbox WHERE status = 'pending' ORDER BY created_at ASC, lease_id ASC"
    ).fetchall()
    return [_row_to_outbox(r) for r in rows]


def list_needs_attention_outbox_reports(conn: sqlite3.Connection) -> list[OutboxReportRecord]:
    rows = conn.execute(
        "SELECT * FROM report_outbox WHERE status = 'needs_attention' ORDER BY created_at ASC, lease_id ASC"
    ).fetchall()
    return [_row_to_outbox(r) for r in rows]


def requeue_outbox_report_for_retry(
    conn: sqlite3.Connection,
    *,
    lease_id: str,
    reason_code: str,
    attempted_at: str | None = None,
) -> tuple[OutboxReportRecord, int, str | None]:
    """Explicitly requeue a ``needs_attention`` report back to ``pending`` without altering payload/key.

    Returns ``(updated_record, previous_retry_count, previous_error_code)`` so callers can audit
    the transition in ``recovery_journal``.
    """
    existing = get_outbox_report(conn, lease_id)
    if existing is None:
        raise LookupError(f"Outbox report not found for lease_id={lease_id!r}.")
    if existing.status == "acknowledged":
        raise ImmutableOutboxError("Cannot requeue an already acknowledged outbox report.")
    if existing.status != "needs_attention":
        raise ValueError(
            f"Only needs_attention outbox reports can be requeued (got status={existing.status!r})."
        )
    ts = attempted_at if attempted_at is not None else utc_now_iso()
    conn.execute(
        "UPDATE report_outbox SET status = 'pending', retry_count = 0, "
        "last_attempt_at = ?, last_error_code = ?, next_retry_at = NULL "
        "WHERE lease_id = ?",
        (ts, reason_code, lease_id),
    )
    updated = get_outbox_report(conn, lease_id)
    assert updated is not None
    return updated, existing.retry_count, existing.last_error_code


def record_outbox_retry(
    conn: sqlite3.Connection,
    *,
    lease_id: str,
    last_error_code: str,
    last_attempt_at: str | None = None,
    next_retry_at: str | None = None,
) -> OutboxReportRecord:
    """Update retry metadata only; never modifies identity or original request_body."""
    existing = get_outbox_report(conn, lease_id)
    if existing is None:
        raise LookupError(f"Outbox report not found for lease_id={lease_id!r}.")
    if existing.status == "acknowledged":
        raise ImmutableOutboxError("Cannot record retry on an already acknowledged outbox report.")
    attempt_ts = last_attempt_at if last_attempt_at is not None else utc_now_iso()
    conn.execute(
        "UPDATE report_outbox SET retry_count = retry_count + 1, "
        "last_attempt_at = ?, last_error_code = ?, next_retry_at = ? "
        "WHERE lease_id = ?",
        (attempt_ts, last_error_code, next_retry_at, lease_id),
    )
    updated = get_outbox_report(conn, lease_id)
    assert updated is not None
    return updated


def mark_outbox_acknowledged(
    conn: sqlite3.Connection,
    *,
    lease_id: str,
    acknowledged_at: str | None = None,
) -> OutboxReportRecord:
    """Idempotently acknowledge a persisted outbox report (never alters original payload)."""
    existing = get_outbox_report(conn, lease_id)
    if existing is None:
        raise LookupError(f"Outbox report not found for lease_id={lease_id!r}.")
    if existing.status == "acknowledged":
        return existing
    ack_ts = acknowledged_at if acknowledged_at is not None else utc_now_iso()
    conn.execute(
        "UPDATE report_outbox SET status = 'acknowledged', acknowledged_at = ?, next_retry_at = NULL "
        "WHERE lease_id = ?",
        (ack_ts, lease_id),
    )
    updated = get_outbox_report(conn, lease_id)
    assert updated is not None
    return updated


def mark_outbox_needs_attention(
    conn: sqlite3.Connection,
    *,
    lease_id: str,
    last_error_code: str,
    last_attempt_at: str | None = None,
) -> OutboxReportRecord:
    existing = get_outbox_report(conn, lease_id)
    if existing is None:
        raise LookupError(f"Outbox report not found for lease_id={lease_id!r}.")
    if existing.status == "acknowledged":
        raise ImmutableOutboxError("Cannot mark an acknowledged outbox report as needs_attention.")
    attempt_ts = last_attempt_at if last_attempt_at is not None else utc_now_iso()
    conn.execute(
        "UPDATE report_outbox SET status = 'needs_attention', last_attempt_at = ?, "
        "last_error_code = ?, next_retry_at = NULL WHERE lease_id = ?",
        (attempt_ts, last_error_code, lease_id),
    )
    updated = get_outbox_report(conn, lease_id)
    assert updated is not None
    return updated
