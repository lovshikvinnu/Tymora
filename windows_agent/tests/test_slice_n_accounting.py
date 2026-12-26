"""Comprehensive deterministic tests for Slice N (shared clock & durable report outbox)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import uuid4

import pytest

from tymora_agent.accounting import (
    ClockAuthorizationError,
    SharedEntertainmentClock,
    deliver_pending_reports,
    persist_lease_report,
    requeue_needs_attention_report,
    start_clock_from_reconciliation,
)
from tymora_agent.monitoring.models import ActiveAppSnapshot
from tymora_agent.network.errors import TransportError
from tymora_agent.network.http_client import BackendHttpClient, RawHttpResponse
from tymora_agent.reconciliation.models import ReconciliationOutcome
from tymora_agent.security import CredentialStore, DpapiProtector, VerifiedLeaseContract
from tymora_agent.storage import AgentDatabase, DuplicateLeaseReportError, ImmutableOutboxError
from tymora_agent.storage.repository import get_outbox_report, list_journal_entries, list_needs_attention_outbox_reports

BASE_UTC = datetime(2026, 12, 26, 15, 0, 0, tzinfo=timezone.utc)


class _StubDpapi:
    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        return b"S:" + bytes(b ^ 0x5A for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        return bytes(b ^ 0x5A for b in ciphertext[2:])


def _make_lease(*, authorized_seconds: int = 60, ttl_seconds: int = 60) -> VerifiedLeaseContract:
    return VerifiedLeaseContract(
        lease_id=str(uuid4()),
        entertainment_session_id=str(uuid4()),
        device_id=str(uuid4()),
        sequence_number=1,
        entitlement_type="wallet",
        authorized_seconds=authorized_seconds,
        issued_at=BASE_UTC,
        expires_at=BASE_UTC + timedelta(seconds=ttl_seconds),
        target_snapshot_hash="a" * 64,
        policy_snapshot_hash="b" * 64,
        signing_key_id="signing-v1",
        contract_version=1,
        extension_authorization_id=None,
    )


def _snap(
    active_apps: tuple[str, ...] = (),
    *,
    counts: tuple[tuple[str, int], ...] = (),
    grace_apps: tuple[str, ...] = (),
    monitor_state: str = "running",
    mono: float = 0.0,
    utc: datetime = BASE_UTC,
) -> ActiveAppSnapshot:
    return ActiveAppSnapshot(
        observed_at_utc=utc,
        observed_at_monotonic=mono,
        active_app_ids=frozenset(active_apps),
        active_process_counts=counts,
        in_transition_grace_app_ids=frozenset(grace_apps),
        monitor_state=monitor_state,  # type: ignore[arg-type]
        last_error_code=None,
        reconciliation_count=1,
        ignored_stale_or_duplicate_events=0,
    )


def test_shared_clock_refuses_unreconciled_or_unverified_lease() -> None:
    lease = _make_lease()
    for bad in (
        ReconciliationOutcome("recovering", "LEASE_CONTRACT_REQUIRED", "missing", "recovering"),
        ReconciliationOutcome("needs_attention", "INVALID_KRL", "bad", "needs_attention"),
        ReconciliationOutcome("reconciled", "OK", "no lease", "recovering", verified_lease=None),
        ReconciliationOutcome("reconciled", "OK", "unverified", "recovering", verified_lease=lease, unverified_active_lease=True),
    ):
        with pytest.raises(ClockAuthorizationError):
            start_clock_from_reconciliation(bad, now_monotonic=100.0, now_utc=BASE_UTC)

    ok_outcome = ReconciliationOutcome("reconciled", "OK", "ok", "recovering", verified_lease=lease)
    clk = start_clock_from_reconciliation(ok_outcome, now_monotonic=100.0, now_utc=BASE_UTC)
    assert clk.reported_active_seconds == 0


def test_shared_clock_single_multi_grace_degraded_sleep_discontinuity_and_expiry() -> None:
    lease = _make_lease(authorized_seconds=30, ttl_seconds=60)
    clk = SharedEntertainmentClock(lease=lease, start_monotonic=100.0, start_utc=BASE_UTC)

    # 1. Idle (no selected apps, even during grace aid) adds 0s!
    o0 = clk.tick(app_snapshot=_snap((), grace_apps=("app-a",)), now_monotonic=105.0, now_utc=BASE_UTC + timedelta(seconds=5))
    assert o0.status == "idle" and o0.reported_active_seconds == 0

    # 2. One app starts at t=105 -> transition tick sets active=True, 0 charged yet.
    clk.tick(app_snapshot=_snap(("app-a",), counts=(("app-a", 1),)), now_monotonic=105.0, now_utc=BASE_UTC + timedelta(seconds=5))
    # 3. Multiple selected apps + multiple processes run 10s -> STILL charges only 10s (never multiplied!).
    o1 = clk.tick(
        app_snapshot=_snap(("app-a", "app-b"), counts=(("app-a", 3), ("app-b", 2))),
        now_monotonic=115.0,
        now_utc=BASE_UTC + timedelta(seconds=15),
    )
    assert o1.status == "running" and o1.delta_charged_seconds == 10.0 and o1.reported_active_seconds == 10

    # 4. Monitor degradation -> stops accruing uncertain interval, marks needs_attention.
    o_deg = clk.tick(
        app_snapshot=_snap(("app-a",), monitor_state="degraded"),
        now_monotonic=120.0,
        now_utc=BASE_UTC + timedelta(seconds=20),
    )
    assert o_deg.status == "needs_attention" and o_deg.reason_code == "MONITOR_DEGRADED"
    assert o_deg.reported_active_seconds == 10  # zero fabricated seconds!

    # 5. Resume active cleanly; simulate sleep/suspend (wall jumps +120s while mono +5s) -> NO charge!
    clk.tick(app_snapshot=_snap(("app-a",)), now_monotonic=120.0, now_utc=BASE_UTC + timedelta(seconds=20))
    lease2 = _make_lease(authorized_seconds=30, ttl_seconds=600)
    clk2 = SharedEntertainmentClock(lease=lease2, start_monotonic=100.0, start_utc=BASE_UTC)
    clk2.tick(app_snapshot=_snap(("app-a",)), now_monotonic=100.0, now_utc=BASE_UTC)
    o_sleep = clk2.tick(
        app_snapshot=_snap(("app-a",)),
        now_monotonic=105.0,
        now_utc=BASE_UTC + timedelta(seconds=125),
    )
    assert o_sleep.status == "needs_attention" and o_sleep.reason_code == "SLEEP_OR_SUSPEND_DETECTED"
    assert o_sleep.reported_active_seconds == 0

    # 6. Backward monotonic jump -> CLOCK discontinuity, 0 charged.
    o_back = clk2.tick(
        app_snapshot=_snap(("app-a",)),
        now_monotonic=99.0,
        now_utc=BASE_UTC + timedelta(seconds=126),
    )
    assert o_back.status == "needs_attention" and o_back.reason_code == "MONOTONIC_BACKWARD_JUMP"
    assert o_back.reported_active_seconds == 0

    # 7. Allowance cap & UTC expiry strictly bound reported_active_seconds <= authorized_seconds.
    clk_cap = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=15, ttl_seconds=60), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_cap.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_cap = clk_cap.tick(app_snapshot=_snap(("app-a",)), now_monotonic=25.0, now_utc=BASE_UTC + timedelta(seconds=25))
    assert o_cap.lease_expired is True and o_cap.reported_active_seconds == 15

    # UTC expiry before allowance is reached: charges ONLY provably active 10s up to expiry (never 11s!).
    clk_exp = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_exp.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_exp = clk_exp.tick(app_snapshot=_snap(("app-a",)), now_monotonic=11.0, now_utc=BASE_UTC + timedelta(seconds=11))
    assert o_exp.lease_expired is True and o_exp.reason_code == "LEASE_EXPIRED_UTC"
    assert o_exp.delta_charged_seconds == 10.0
    assert o_exp.reported_active_seconds == 10  # accounts up to expiry, never past expiry!

    payload = clk_cap.build_report_payload()
    assert payload.reported_active_seconds == 15
    assert json.loads(payload.request_body_json)["reported_active_seconds"] == 15


def test_outbox_persistence_idempotent_retry_crash_recovery_and_rejections(tmp_path: Path) -> None:
    agent_dir = tmp_path / "outbox_agent"
    db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
    db.initialize()
    store = CredentialStore(agent_dir, protector=DpapiProtector(api=_StubDpapi()), enforce_windows_acl=False)
    store.save_credential(device_id=str(uuid4()), hmac_secret=b"\x11" * 32)
    try:
        lease = _make_lease(authorized_seconds=60)
        clk = SharedEntertainmentClock(lease=lease, start_monotonic=0.0, start_utc=BASE_UTC)
        clk.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
        clk.tick(app_snapshot=_snap(("app-a",)), now_monotonic=20.0, now_utc=BASE_UTC + timedelta(seconds=20))
        payload = clk.build_report_payload()
        idem_key = str(uuid4())

        # Persist BEFORE send; duplicate lease_id MUST fail.
        rec = persist_lease_report(db, payload, idempotency_key=idem_key, now_utc=BASE_UTC)
        assert rec.status == "pending" and rec.idempotency_key == idem_key
        with pytest.raises(DuplicateLeaseReportError):
            persist_lease_report(db, payload, idempotency_key=str(uuid4()), now_utc=BASE_UTC)

        # Simulate crash after persist / before send -> reopen DB and attempt delivery with timeout.
        db.close()
        db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
        db.initialize()
        seen: list[tuple[str, bytes]] = []

        def _timeout_transport(_b, _m, _p, headers, body, *_r):
            seen.append((headers["Idempotency-Key"], body))
            raise TransportError("timeout")

        r1 = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_timeout_transport),
            now_utc=BASE_UTC,
        )
        assert r1[0].outcome == "retry_scheduled"
        persisted = get_outbox_report(db.get_connection(), lease.lease_id)
        assert persisted is not None and persisted.status == "pending" and persisted.retry_count == 1

        # Retry BEFORE backoff expires is skipped.
        r_skip = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_timeout_transport),
            now_utc=BASE_UTC + timedelta(seconds=1),
        )
        assert r_skip[0].outcome == "skipped_backoff"

        # Retry AFTER backoff sends IDENTICAL idempotency key & body bytes and acknowledges!
        def _ok_transport(_b, _m, _p, headers, body, *_r):
            seen.append((headers["Idempotency-Key"], body))
            return RawHttpResponse(
                200,
                {"content-type": "application/json"},
                json.dumps(
                    {
                        "lease_id": lease.lease_id,
                        "report_id": str(uuid4()),
                        "entertainment_session_id": lease.entertainment_session_id,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 20,
                        "released_seconds": 40,
                        "settlement_outcome": "settled_spend",
                        "wallet_transaction_id": str(uuid4()),
                        "debt_lot_id": None,
                        "authorization_status": None,
                        "authorization_consumed_seconds": None,
                        "remaining_exposure_seconds": None,
                        "outstanding_debt_seconds": None,
                        "available_balance_seconds": 500,
                        "reserved_balance_seconds": 0,
                        "session_total_active_seconds": 20,
                        "session_credits_deducted_seconds": 20,
                        "replayed": True,
                    }
                ).encode("utf-8"),
            )

        r2 = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_ok_transport),
            now_utc=BASE_UTC + timedelta(seconds=10),
        )
        assert r2[0].outcome == "acknowledged" and r2[0].replayed is True
        assert len(seen) == 2
        assert seen[0] == seen[1] == (idem_key, payload.request_body_bytes)
        ack_rec = get_outbox_report(db.get_connection(), lease.lease_id)
        assert ack_rec is not None and ack_rec.status == "acknowledged" and ack_rec.acknowledged_at is not None

        # Backend 403/401 rejection marks needs_attention (never silently discards).
        lease_rej = _make_lease(authorized_seconds=60)
        p_rej = SharedEntertainmentClock(lease=lease_rej, start_monotonic=0.0, start_utc=BASE_UTC).build_report_payload()
        persist_lease_report(db, p_rej, now_utc=BASE_UTC)
        r_rej = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient(
                "https://hub.example.com",
                transport=lambda *_a: RawHttpResponse(
                    403, {"content-type": "application/json"}, b'{"error":{"code":"DEVICE_REVOKED","message":"revoked"}}'
                ),
            ),
            now_utc=BASE_UTC,
        )
        assert r_rej[0].outcome == "needs_attention" and r_rej[0].reason_code == "DEVICE_REVOKED"
        assert get_outbox_report(db.get_connection(), lease_rej.lease_id).status == "needs_attention"

        # No wallet or debt tables exist in local agent DB.
        tables = {r[0] for r in db.get_connection().execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert not any("wallet" in t or "debt" in t or "credit" in t for t in tables)
        assert len(list_journal_entries(db.get_connection())) >= 3
    finally:
        db.close()


def test_shared_clock_lease_expiry_boundary_cases() -> None:
    # 1. Immediately before expiry -> exact expiry -> after expiry (no double charging).
    clk1 = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk1.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_pre = clk1.tick(app_snapshot=_snap(("app-a",)), now_monotonic=9.5, now_utc=BASE_UTC + timedelta(seconds=9.5))
    assert o_pre.lease_expired is False and o_pre.delta_charged_seconds == 9.5
    o_exact = clk1.tick(app_snapshot=_snap(("app-a",)), now_monotonic=10.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_exact.lease_expired is True and o_exact.reason_code == "LEASE_EXPIRED_UTC"
    assert o_exact.delta_charged_seconds == 0.5 and o_exact.reported_active_seconds == 10
    o_after = clk1.tick(app_snapshot=_snap(("app-a",)), now_monotonic=12.0, now_utc=BASE_UTC + timedelta(seconds=12))
    assert o_after.lease_expired is True and o_after.reason_code == "LEASE_ALREADY_EXPIRED"
    assert o_after.delta_charged_seconds == 0.0 and o_after.reported_active_seconds == 10

    # 2. Exact tick directly at expiry from active start (T=0 -> T=10 on TTL=10).
    clk2 = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk2.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_at = clk2.tick(app_snapshot=_snap(("app-a",)), now_monotonic=10.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_at.lease_expired is True and o_at.delta_charged_seconds == 10.0 and o_at.reported_active_seconds == 10

    # 3. Delayed tick after expiry with slight positive wall-ahead drift (conservative deduction).
    clk3 = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk3.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_drift = clk3.tick(app_snapshot=_snap(("app-a",)), now_monotonic=11.6, now_utc=BASE_UTC + timedelta(seconds=12))
    assert o_drift.lease_expired is True and abs(o_drift.delta_charged_seconds - 9.6) < 1e-9
    assert o_drift.reported_active_seconds == 9

    # 4. Idle at expiry tick -> does NOT fabricate usage.
    clk_idle = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_idle.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_idle = clk_idle.tick(app_snapshot=_snap(()), now_monotonic=10.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_idle.lease_expired is True and o_idle.delta_charged_seconds == 0.0 and o_idle.reported_active_seconds == 0

    # 5. Monitor degradation crossing expiry -> 0 charged, expired + needs_attention.
    clk_deg = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_deg.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_deg = clk_deg.tick(app_snapshot=_snap(("app-a",), monitor_state="degraded"), now_monotonic=10.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_deg.lease_expired is True and o_deg.needs_attention is True
    assert o_deg.delta_charged_seconds == 0.0 and clk_deg.attention_reason == "MONITOR_DEGRADED"

    # 6. Sleep/suspend crossing expiry -> 0 charged, expired + needs_attention.
    clk_sleep = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_sleep.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_sleep = clk_sleep.tick(app_snapshot=_snap(("app-a",)), now_monotonic=10.0, now_utc=BASE_UTC + timedelta(seconds=120))
    assert o_sleep.lease_expired is True and o_sleep.needs_attention is True
    assert o_sleep.delta_charged_seconds == 0.0 and clk_sleep.attention_reason == "SLEEP_OR_SUSPEND_DETECTED"

    # 7. Backward monotonic jump at expiry -> 0 charged, expired + needs_attention.
    clk_back = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=10.0, start_utc=BASE_UTC)
    clk_back.tick(app_snapshot=_snap(("app-a",)), now_monotonic=10.0, now_utc=BASE_UTC)
    o_back = clk_back.tick(app_snapshot=_snap(("app-a",)), now_monotonic=9.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_back.lease_expired is True and o_back.needs_attention is True
    assert o_back.delta_charged_seconds == 0.0 and clk_back.attention_reason == "MONOTONIC_BACKWARD_JUMP"

    # 8. Authorized cap smaller than TTL expiry interval -> caps at authorized_seconds.
    clk_cap = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=6, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_cap.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    o_cap = clk_cap.tick(app_snapshot=_snap(("app-a",)), now_monotonic=12.0, now_utc=BASE_UTC + timedelta(seconds=12))
    assert o_cap.lease_expired is True and o_cap.delta_charged_seconds == 6.0 and o_cap.reported_active_seconds == 6

    # 9. Small backwards wall-clock jump (even within max_drift=5s) on normal tick -> 0 charged, needs_attention!
    clk_wback = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=30), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_wback.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    clk_wback.tick(app_snapshot=_snap(("app-a",)), now_monotonic=5.0, now_utc=BASE_UTC + timedelta(seconds=5))
    o_wb = clk_wback.tick(app_snapshot=_snap(("app-a",)), now_monotonic=6.0, now_utc=BASE_UTC + timedelta(seconds=4))
    assert o_wb.status == "needs_attention" and o_wb.reason_code == "WALL_CLOCK_BACKWARD_JUMP"
    assert o_wb.delta_charged_seconds == 0.0 and o_wb.reported_active_seconds == 5

    # 10. Negative wall_delta while monotonic advances in expiry branch -> 0 charged, expired + needs_attention!
    clk_exp_wb = SharedEntertainmentClock(lease=_make_lease(authorized_seconds=60, ttl_seconds=10), start_monotonic=0.0, start_utc=BASE_UTC)
    clk_exp_wb.tick(app_snapshot=_snap(("app-a",)), now_monotonic=0.0, now_utc=BASE_UTC)
    # Simulate clock having been skewed past expiry relative to current_utc == expires_at.
    clk_exp_wb._last_utc = BASE_UTC + timedelta(seconds=12)
    o_exp_wb = clk_exp_wb.tick(app_snapshot=_snap(("app-a",)), now_monotonic=2.0, now_utc=BASE_UTC + timedelta(seconds=10))
    assert o_exp_wb.lease_expired is True and o_exp_wb.needs_attention is True
    assert o_exp_wb.delta_charged_seconds == 0.0 and clk_exp_wb.attention_reason == "WALL_CLOCK_BACKWARD_JUMP"


def test_outbox_credential_unavailable_persists_backoff_and_survives_restart(tmp_path: Path) -> None:
    agent_dir = tmp_path / "cred_backoff_agent"
    db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
    db.initialize()
    store = CredentialStore(agent_dir, protector=DpapiProtector(api=_StubDpapi()), enforce_windows_acl=False)
    # Intentionally DO NOT save a credential!
    load_calls = 0
    orig_load = store.load_credential

    def _counting_load():
        nonlocal load_calls
        load_calls += 1
        return orig_load()

    store.load_credential = _counting_load  # type: ignore[method-assign]
    http = BackendHttpClient("https://hub.example.com", transport=lambda *_a: pytest.fail("must not send"))
    try:
        lease = _make_lease(authorized_seconds=60)
        payload = SharedEntertainmentClock(lease=lease, start_monotonic=0.0, start_utc=BASE_UTC).build_report_payload()
        persist_lease_report(db, payload, now_utc=BASE_UTC)

        # Attempt 1 fails on credential load -> persists retry_count=1 and next_retry_at (+2s).
        r1 = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=http,
            now_utc=BASE_UTC,
            base_backoff_seconds=2.0,
            max_attempts=2,
        )
        assert r1[0].outcome == "retry_scheduled" and r1[0].reason_code == "CREDENTIAL_UNAVAILABLE"
        assert load_calls == 1
        row1 = get_outbox_report(db.get_connection(), lease.lease_id)
        assert row1 is not None and row1.retry_count == 1
        assert row1.last_error_code == "CREDENTIAL_UNAVAILABLE" and row1.next_retry_at is not None

        # Simulate restart by closing and reopening SQLite DB.
        db.close()
        db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
        db.initialize()

        # Before backoff expires: skipped WITHOUT touching DPAPI!
        r_skip = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=http,
            now_utc=BASE_UTC + timedelta(seconds=1),
            base_backoff_seconds=2.0,
            max_attempts=2,
        )
        assert r_skip[0].outcome == "skipped_backoff" and r_skip[0].reason_code == "BACKOFF_ACTIVE"
        assert load_calls == 1

        # After backoff expires: attempt 2 hits max_attempts=2 -> transitions to needs_attention!
        r2 = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=http,
            now_utc=BASE_UTC + timedelta(seconds=3),
            base_backoff_seconds=2.0,
            max_attempts=2,
        )
        assert r2[0].outcome == "needs_attention" and r2[0].reason_code == "CREDENTIAL_UNAVAILABLE"
        assert load_calls == 2
        row2 = get_outbox_report(db.get_connection(), lease.lease_id)
        assert row2 is not None and row2.status == "needs_attention"
    finally:
        db.close()


def test_outbox_4xx_vs_5xx_classification_and_needs_attention_recovery(tmp_path: Path) -> None:
    agent_dir = tmp_path / "status_class_agent"
    db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
    db.initialize()
    store = CredentialStore(agent_dir, protector=DpapiProtector(api=_StubDpapi()), enforce_windows_acl=False)
    store.save_credential(device_id=str(uuid4()), hmac_secret=b"\x22" * 32)
    try:
        # 1. Ordinary HTTP 422 -> needs_attention immediately (no blind retry).
        lease_4xx = _make_lease(authorized_seconds=60)
        p_4xx = SharedEntertainmentClock(lease=lease_4xx, start_monotonic=0.0, start_utc=BASE_UTC).build_report_payload()
        idem_4xx = str(uuid4())
        persist_lease_report(db, p_4xx, idempotency_key=idem_4xx, now_utc=BASE_UTC)
        r_4xx = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient(
                "https://hub.example.com",
                transport=lambda *_a: RawHttpResponse(
                    422, {"content-type": "application/json"}, b'{"error":{"code":"VALIDATION_ERROR","message":"bad"}}'
                ),
            ),
            now_utc=BASE_UTC,
        )
        assert r_4xx[0].outcome == "needs_attention" and r_4xx[0].reason_code == "VALIDATION_ERROR"
        assert [r.lease_id for r in list_needs_attention_outbox_reports(db.get_connection())] == [lease_4xx.lease_id]

        # Normal delivery excludes needs_attention rows.
        assert deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: pytest.fail("must not send")),
            now_utc=BASE_UTC + timedelta(seconds=10),
        ) == ()

        # Explicit audited recovery requeues the exact immutable payload/key back to pending.
        requeued = requeue_needs_attention_report(
            db, lease_id=lease_4xx.lease_id, reason_code="OWNER_RECOVERY_RETRY", now_utc=BASE_UTC + timedelta(seconds=20)
        )
        assert requeued.status == "pending"
        assert requeued.idempotency_key == idem_4xx
        assert requeued.request_body == p_4xx.request_body_json
        assert any(e.event_type == "report_requeued" for e in list_journal_entries(db.get_connection()))

        # 2. HTTP 503 -> retry_scheduled with persisted backoff, then succeeds on retry with identical key/body!
        seen: list[tuple[str, bytes]] = []

        def _transient_503(_b, _m, _p, headers, body, *_r):
            seen.append((headers["Idempotency-Key"], body))
            return RawHttpResponse(
                503, {"content-type": "application/json"}, b'{"error":{"code":"SERVICE_UNAVAILABLE","message":"busy"}}'
            )

        r_5xx = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_transient_503),
            now_utc=BASE_UTC + timedelta(seconds=20),
        )
        assert r_5xx[0].outcome == "retry_scheduled" and r_5xx[0].reason_code == "SERVICE_UNAVAILABLE"

        def _ok_ack(_b, _m, _p, headers, body, *_r):
            seen.append((headers["Idempotency-Key"], body))
            return RawHttpResponse(
                200,
                {"content-type": "application/json"},
                json.dumps(
                    {
                        "lease_id": lease_4xx.lease_id,
                        "entertainment_session_id": lease_4xx.entertainment_session_id,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 0,
                        "settlement_outcome": "settled_zero",
                        "replayed": False,
                    }
                ).encode("utf-8"),
            )

        r_ok = deliver_pending_reports(
            database=db,
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_ok_ack),
            now_utc=BASE_UTC + timedelta(seconds=30),
        )
        assert r_ok[0].outcome == "acknowledged"
        assert seen[0] == seen[1] == (idem_4xx, p_4xx.request_body_bytes)

        # Acknowledged reports cannot be requeued!
        with pytest.raises(ImmutableOutboxError):
            requeue_needs_attention_report(db, lease_id=lease_4xx.lease_id)
    finally:
        db.close()
