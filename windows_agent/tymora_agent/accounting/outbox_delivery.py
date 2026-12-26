"""Transactional, idempotent durable usage-report outbox delivery (Slice N).

Reuses the existing Slice G ``report_outbox`` schema and immutability triggers verbatim
(zero SQLite migrations, zero wallet/debt tables, zero financial mutation locally).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from uuid import uuid4

from tymora_agent.accounting.clock import LeaseReportPayload
from tymora_agent.network.errors import (
    AuthenticationError,
    DeviceRevokedError,
    HttpStatusError,
    MalformedResponseError,
    NetworkError,
    RedirectRejectedError,
    ResponseTooLargeError,
    TransportError,
)
from tymora_agent.network.http_client import BackendHttpClient
from tymora_agent.security.credential_store import CredentialStore, CredentialStoreError
from tymora_agent.security.jcs import JCSSerializationError, loads_json_strict
from tymora_agent.storage.database import AgentDatabase
from tymora_agent.storage.repository import (
    OutboxReportRecord,
    append_journal_entry,
    enqueue_outbox_report,
    list_pending_outbox_reports,
    mark_outbox_acknowledged,
    mark_outbox_needs_attention,
    record_outbox_retry,
    requeue_outbox_report_for_retry,
    utc_now_iso,
)

DEFAULT_BASE_BACKOFF_SECONDS = 2.0
DEFAULT_MAX_BACKOFF_SECONDS = 60.0
DEFAULT_MAX_ATTEMPTS = 10


@dataclass(frozen=True, slots=True)
class DeliveryAttemptResult:
    lease_id: str
    outcome: str  # "acknowledged" | "retry_scheduled" | "needs_attention" | "skipped_backoff"
    reason_code: str
    replayed: bool = False


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("now_utc must be timezone-aware UTC.")
    return dt.astimezone(timezone.utc)


def _to_iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_z(value: str | None) -> datetime | None:
    if not value:
        return None
    norm = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def persist_lease_report(
    database: AgentDatabase,
    payload: LeaseReportPayload,
    *,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> OutboxReportRecord:
    """Atomically persist exact immutable lease report bytes BEFORE any network send."""
    key = idempotency_key if idempotency_key is not None else str(uuid4())
    ts = _to_iso_z(_ensure_utc(now_utc)) if now_utc is not None else utc_now_iso()
    with database.immediate_transaction() as conn:
        record = enqueue_outbox_report(
            conn,
            lease_id=payload.lease_id,
            idempotency_key=key,
            request_body=payload.request_body_json,
            created_at=ts,
        )
        append_journal_entry(
            conn,
            event_type="report_persisted",
            state="pending",
            reference_id=payload.lease_id,
            details_json=json.dumps(
                {
                    "sequence_number": payload.sequence_number,
                    "reported_active_seconds": payload.reported_active_seconds,
                },
                separators=(",", ":"),
            ),
            created_at=ts,
        )
    return record


def _validate_settlement_ack(
    resp_obj: dict,
    *,
    expected_lease_id: str,
    expected_body: dict,
) -> bool:
    if resp_obj.get("lease_id") != expected_lease_id:
        return False
    if resp_obj.get("entertainment_session_id") != expected_body.get("entertainment_session_id"):
        return False
    if resp_obj.get("entitlement_type") != expected_body.get("entitlement_type"):
        return False
    reported = resp_obj.get("reported_active_seconds")
    if isinstance(reported, bool) or reported != expected_body.get("reported_active_seconds"):
        return False
    if resp_obj.get("settlement_outcome") not in ("settled_spend", "settled_zero", "settled_debt"):
        return False
    return True


def _next_retry_iso(retry_count_after: int, now_dt: datetime, base: float, cap: float) -> str:
    delay = min(cap, base * (2 ** max(0, retry_count_after - 1)))
    return _to_iso_z(now_dt + timedelta(seconds=delay))


def _record_retry_or_needs_attention(
    *,
    database: AgentDatabase,
    rec: OutboxReportRecord,
    code: str,
    resolved_now: datetime,
    now_iso: str,
    base_backoff_seconds: float,
    max_backoff_seconds: float,
    max_attempts: int,
) -> DeliveryAttemptResult:
    next_count = rec.retry_count + 1
    if next_count >= max_attempts:
        with database.immediate_transaction() as conn:
            mark_outbox_needs_attention(
                conn,
                lease_id=rec.lease_id,
                last_error_code=code,
                last_attempt_at=now_iso,
            )
            append_journal_entry(
                conn,
                event_type="report_needs_attention",
                state="needs_attention",
                reference_id=rec.lease_id,
                details_json=json.dumps(
                    {"reason_code": code, "retry_count": next_count}, separators=(",", ":")
                ),
                created_at=now_iso,
            )
        return DeliveryAttemptResult(
            lease_id=rec.lease_id,
            outcome="needs_attention",
            reason_code=code,
        )

    next_due = _next_retry_iso(next_count, resolved_now, base_backoff_seconds, max_backoff_seconds)
    with database.immediate_transaction() as conn:
        record_outbox_retry(
            conn,
            lease_id=rec.lease_id,
            last_error_code=code,
            last_attempt_at=now_iso,
            next_retry_at=next_due,
        )
    return DeliveryAttemptResult(
        lease_id=rec.lease_id,
        outcome="retry_scheduled",
        reason_code=code,
    )


def requeue_needs_attention_report(
    database: AgentDatabase,
    *,
    lease_id: str,
    reason_code: str = "OWNER_RETRY_REQUESTED",
    now_utc: datetime | None = None,
) -> OutboxReportRecord:
    """Explicit recovery helper: move a ``needs_attention`` report back to ``pending``.

    Normal ``deliver_pending_reports()`` excludes ``needs_attention`` rows so permanently
    rejected or exhausted reports do not retry automatically. This helper preserves the
    exact immutable ``lease_id``, ``idempotency_key``, and ``request_body`` while recording
    the prior retry state in the append-only ``recovery_journal``.
    """
    now_iso = _to_iso_z(_ensure_utc(now_utc)) if now_utc is not None else utc_now_iso()
    with database.immediate_transaction() as conn:
        updated, prev_retries, prev_error = requeue_outbox_report_for_retry(
            conn,
            lease_id=lease_id,
            reason_code=reason_code,
            attempted_at=now_iso,
        )
        append_journal_entry(
            conn,
            event_type="report_requeued",
            state="pending",
            reference_id=lease_id,
            details_json=json.dumps(
                {
                    "reason_code": reason_code,
                    "previous_retry_count": prev_retries,
                    "previous_error_code": prev_error,
                },
                separators=(",", ":"),
            ),
            created_at=now_iso,
        )
    return updated


def deliver_pending_reports(
    *,
    database: AgentDatabase,
    credential_store: CredentialStore,
    http_client: BackendHttpClient,
    now_utc: datetime | None = None,
    base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
    max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> tuple[DeliveryAttemptResult, ...]:
    """Deliver pending immutable outbox reports idempotently without modifying payloads or keys."""
    resolved_now = _ensure_utc(now_utc)
    now_iso = _to_iso_z(resolved_now)
    pending = list_pending_outbox_reports(database.get_connection())
    if not pending:
        return ()

    # Evaluate persisted backoff BEFORE touching DPAPI so backed-off rows never spam credential loads.
    due_rows: list[OutboxReportRecord] = []
    skipped_ids: set[str] = set()
    for rec in pending:
        due_at = _parse_iso_z(rec.next_retry_at)
        if due_at is not None and resolved_now < due_at:
            skipped_ids.add(rec.lease_id)
        else:
            due_rows.append(rec)

    if not due_rows:
        return tuple(
            DeliveryAttemptResult(
                lease_id=rec.lease_id,
                outcome="skipped_backoff",
                reason_code="BACKOFF_ACTIVE",
            )
            for rec in pending
        )

    try:
        credential = credential_store.load_credential()
    except CredentialStoreError as exc:
        logging.getLogger("tymora_agent").warning(
            "event=outbox_delivery_blocked reason=CREDENTIAL_UNAVAILABLE error_type=%s",
            type(exc).__name__,
        )
        cred_results: list[DeliveryAttemptResult] = []
        for rec in pending:
            if rec.lease_id in skipped_ids:
                cred_results.append(
                    DeliveryAttemptResult(
                        lease_id=rec.lease_id,
                        outcome="skipped_backoff",
                        reason_code="BACKOFF_ACTIVE",
                    )
                )
            else:
                cred_results.append(
                    _record_retry_or_needs_attention(
                        database=database,
                        rec=rec,
                        code="CREDENTIAL_UNAVAILABLE",
                        resolved_now=resolved_now,
                        now_iso=now_iso,
                        base_backoff_seconds=base_backoff_seconds,
                        max_backoff_seconds=max_backoff_seconds,
                        max_attempts=max_attempts,
                    )
                )
        return tuple(cred_results)

    results: list[DeliveryAttemptResult] = []
    for rec in pending:
        if rec.lease_id in skipped_ids:
            results.append(
                DeliveryAttemptResult(
                    lease_id=rec.lease_id,
                    outcome="skipped_backoff",
                    reason_code="BACKOFF_ACTIVE",
                )
            )
            continue

        try:
            expected_body = loads_json_strict(rec.request_body)
        except (json.JSONDecodeError, JCSSerializationError):
            with database.immediate_transaction() as conn:
                mark_outbox_needs_attention(
                    conn,
                    lease_id=rec.lease_id,
                    last_error_code="CORRUPT_OUTBOX_PAYLOAD",
                    last_attempt_at=now_iso,
                )
                append_journal_entry(
                    conn,
                    event_type="report_needs_attention",
                    state="needs_attention",
                    reference_id=rec.lease_id,
                    details_json='{"reason_code":"CORRUPT_OUTBOX_PAYLOAD"}',
                    created_at=now_iso,
                )
            results.append(
                DeliveryAttemptResult(
                    lease_id=rec.lease_id,
                    outcome="needs_attention",
                    reason_code="CORRUPT_OUTBOX_PAYLOAD",
                )
            )
            continue

        try:
            resp = http_client.send_lease_report(
                credential,
                lease_id=rec.lease_id,
                request_body=rec.request_body.encode("utf-8"),
                idempotency_key=rec.idempotency_key,
            )
        except (DeviceRevokedError, AuthenticationError) as exc:
            code = exc.error_code or type(exc).__name__
            with database.immediate_transaction() as conn:
                mark_outbox_needs_attention(
                    conn,
                    lease_id=rec.lease_id,
                    last_error_code=code,
                    last_attempt_at=now_iso,
                )
                append_journal_entry(
                    conn,
                    event_type="report_needs_attention",
                    state="needs_attention",
                    reference_id=rec.lease_id,
                    details_json=json.dumps({"reason_code": code}, separators=(",", ":")),
                    created_at=now_iso,
                )
            results.append(
                DeliveryAttemptResult(
                    lease_id=rec.lease_id,
                    outcome="needs_attention",
                    reason_code=code,
                )
            )
            continue
        except (TransportError, ResponseTooLargeError, RedirectRejectedError, MalformedResponseError, NetworkError) as exc:
            # Ambiguous outcome: NEVER discard report or alter payload/key!
            if isinstance(exc, HttpStatusError) and 400 <= exc.status_code < 500:
                code = exc.error_code or f"HTTP_{exc.status_code}"
                with database.immediate_transaction() as conn:
                    mark_outbox_needs_attention(
                        conn,
                        lease_id=rec.lease_id,
                        last_error_code=code,
                        last_attempt_at=now_iso,
                    )
                    append_journal_entry(
                        conn,
                        event_type="report_needs_attention",
                        state="needs_attention",
                        reference_id=rec.lease_id,
                        details_json=json.dumps({"reason_code": code}, separators=(",", ":")),
                        created_at=now_iso,
                    )
                results.append(
                    DeliveryAttemptResult(
                        lease_id=rec.lease_id,
                        outcome="needs_attention",
                        reason_code=code,
                    )
                )
                continue

            code = (
                exc.error_code
                if isinstance(exc, HttpStatusError) and exc.error_code
                else (f"HTTP_{exc.status_code}" if isinstance(exc, HttpStatusError) else type(exc).__name__)
            )
            results.append(
                _record_retry_or_needs_attention(
                    database=database,
                    rec=rec,
                    code=code,
                    resolved_now=resolved_now,
                    now_iso=now_iso,
                    base_backoff_seconds=base_backoff_seconds,
                    max_backoff_seconds=max_backoff_seconds,
                    max_attempts=max_attempts,
                )
            )
            continue

        if not _validate_settlement_ack(
            resp, expected_lease_id=rec.lease_id, expected_body=expected_body
        ):
            with database.immediate_transaction() as conn:
                mark_outbox_needs_attention(
                    conn,
                    lease_id=rec.lease_id,
                    last_error_code="ACK_MISMATCH",
                    last_attempt_at=now_iso,
                )
                append_journal_entry(
                    conn,
                    event_type="report_needs_attention",
                    state="needs_attention",
                    reference_id=rec.lease_id,
                    details_json='{"reason_code":"ACK_MISMATCH"}',
                    created_at=now_iso,
                )
            results.append(
                DeliveryAttemptResult(
                    lease_id=rec.lease_id,
                    outcome="needs_attention",
                    reason_code="ACK_MISMATCH",
                )
            )
            continue

        with database.immediate_transaction() as conn:
            mark_outbox_acknowledged(conn, lease_id=rec.lease_id, acknowledged_at=now_iso)
            append_journal_entry(
                conn,
                event_type="report_acknowledged",
                state="resolved",
                reference_id=rec.lease_id,
                details_json=json.dumps(
                    {"replayed": bool(resp.get("replayed", False))}, separators=(",", ":")
                ),
                created_at=now_iso,
            )
        results.append(
            DeliveryAttemptResult(
                lease_id=rec.lease_id,
                outcome="acknowledged",
                reason_code="OK",
                replayed=bool(resp.get("replayed", False)),
            )
        )
    return tuple(results)
