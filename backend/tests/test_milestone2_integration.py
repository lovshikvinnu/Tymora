"""Milestone 2 Stage 6 end-to-end cross-stage integration and invariant tests."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine, select, text

from app.core.config import Settings
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import coerce_utc, ensure_utc
import app.core.time as time_module
from app.database.session import create_session_factory, immediate_transaction
import app.main as main_module
from app.models.entertainment import EntertainmentSession, EntertainmentSessionSegment
from app.models.wallet import CreditLot, IdempotencyRecord, WalletTransaction
from app.services import focus_service, idempotency_service, policy_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]

_SAFE_HEADERS = {"Host": "127.0.0.1:8000"}
_BROWSER_MUTATION_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    REQUIRED_CUSTOM_HEADER: "1",
}

_ALL_TABLES = (
    "reward_policies",
    "focus_sessions",
    "focus_session_segments",
    "focus_session_review_audits",
    "focus_session_policy_audits",
    "entertainment_sessions",
    "entertainment_session_segments",
    "wallet_transactions",
    "credit_lots",
    "wallet_allocations",
    "idempotency_records",
)


class _ControllableClock:
    """Deterministic UTC clock patched across service modules for HTTP E2E flows."""

    def __init__(self, initial: datetime) -> None:
        self.current = initial

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _install_fake_clock(
    monkeypatch: pytest.MonkeyPatch, initial: datetime
) -> _ControllableClock:
    clock = _ControllableClock(initial)
    for mod in (
        time_module,
        focus_service,
        policy_service,
        wallet_service,
        idempotency_service,
    ):
        monkeypatch.setattr(mod, "utc_now", clock)
    return clock


def _setup_migrated_db(tmp_path: Path, name: str) -> str:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


def _make_settings(db_url: str) -> Settings:
    return Settings(_env_file=None, env="test", database_url=db_url)


def _snapshot_all_tables(engine: Engine) -> dict[str, list[tuple[object, ...]]]:
    snapshot: dict[str, list[tuple[object, ...]]] = {}
    with engine.connect() as conn:
        for table in _ALL_TABLES:
            rows = conn.execute(text(f"SELECT * FROM {table} ORDER BY id ASC")).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
    return snapshot


def _mutation_headers(*, idempotency_key: str | None = None) -> dict[str, str]:
    headers = dict(_BROWSER_MUTATION_HEADERS)
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _seed_active_entertainment(engine: Engine, now_utc: datetime) -> UUID:
    with immediate_transaction(engine) as session:
        ent = EntertainmentSession(
            activity_label="Gaming",
            status="active",
            started_at=now_utc,
            paused_at=None,
            ended_at=None,
            total_active_seconds=0,
        )
        session.add(ent)
        session.flush()
        session.add(
            EntertainmentSessionSegment(
                entertainment_session_id=ent.id,
                segment_index=1,
                started_at=now_utc,
                ended_at=None,
                duration_seconds=None,
            )
        )
        return ent.id


def _assert_wallet_accounting_invariants(
    engine: Engine,
    *,
    now_utc: datetime,
    expected_spendable_balance: int,
    expected_ledger_balance: int | None = None,
) -> None:
    """Verify ledger sign, non-negativity, spendable unexpired balance, and overdue gap."""
    resolved_now = ensure_utc(now_utc)
    resolved_ledger_expected = (
        expected_spendable_balance
        if expected_ledger_balance is None
        else expected_ledger_balance
    )

    with create_session_factory(engine)() as session:
        tx_rows = session.execute(select(WalletTransaction)).scalars().all()
        lot_rows = session.execute(select(CreditLot)).scalars().all()

    tx_sum = 0
    for tx in tx_rows:
        assert tx.amount_seconds != 0
        if tx.transaction_type == "earn":
            assert tx.amount_seconds > 0
        elif tx.transaction_type in {"spend", "expire"}:
            assert tx.amount_seconds < 0
        tx_sum += tx.amount_seconds

    spendable_unexpired_sum = 0
    overdue_unmaterialized_sum = 0
    for lot in lot_rows:
        assert lot.initial_seconds > 0
        assert 0 <= lot.remaining_seconds <= lot.initial_seconds
        if lot.status == "active":
            assert lot.remaining_seconds > 0
            if coerce_utc(lot.expires_at) > resolved_now:
                spendable_unexpired_sum += lot.remaining_seconds
            else:
                overdue_unmaterialized_sum += lot.remaining_seconds
        elif lot.status == "expired":
            assert lot.remaining_seconds == 0

    assert expected_spendable_balance >= 0
    assert resolved_ledger_expected >= 0
    assert spendable_unexpired_sum == expected_spendable_balance
    assert tx_sum == resolved_ledger_expected
    assert spendable_unexpired_sum + overdue_unmaterialized_sum == tx_sum
    assert overdue_unmaterialized_sum == tx_sum - spendable_unexpired_sum


class TestMilestone2CrossStageIntegration:
    """Cross-stage HTTP + lifespan + SQLite integration scenarios for Milestone 2."""

    def test_focus_to_reward_to_wallet_and_idempotent_http_reads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _install_fake_clock(
            monkeypatch, datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
        )
        db_url = _setup_migrated_db(tmp_path, "m2_focus_wallet.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            policy_resp = client.get("/api/v1/policy", headers=_SAFE_HEADERS)
            assert policy_resp.status_code == 200
            policy_body = policy_resp.json()
            assert policy_body["earn_ratio_numerator"] == 2
            assert policy_body["earn_ratio_denominator"] == 1
            assert policy_body["max_balance_seconds"] == 10800
            assert policy_body["credit_expiry_seconds"] == 172800
            assert policy_body["min_earning_interval_seconds"] == 60

            start_key = str(uuid4())
            start_payload = {
                "title": "Architecture Review",
                "category": "engineering",
                "notes": "Cross-stage E2E test",
            }
            s1 = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(idempotency_key=start_key),
                json=start_payload,
            )
            assert s1.status_code == 201
            session_id = s1.json()["id"]

            # Replay start -> identical 201 response; altered payload -> 409 conflict.
            s1_replay = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(idempotency_key=start_key),
                json=start_payload,
            )
            assert s1_replay.status_code == 201
            assert s1_replay.json()["id"] == session_id

            s1_conflict = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(idempotency_key=start_key),
                json={"title": "Different Title", "category": "engineering"},
            )
            assert s1_conflict.status_code == 409
            assert s1_conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Pause after 35s, wait 300s while paused, resume, work 35s more -> 70s active.
            clock.advance(35)
            p1 = client.post(
                f"/api/v1/sessions/{session_id}/pause", headers=_mutation_headers()
            )
            assert p1.status_code == 200
            assert p1.json()["total_active_seconds"] == 35

            clock.advance(300)
            r1 = client.post(
                f"/api/v1/sessions/{session_id}/resume", headers=_mutation_headers()
            )
            assert r1.status_code == 200
            assert r1.json()["status"] == "active"

            clock.advance(35)
            complete_key = str(uuid4())
            c1 = client.post(
                f"/api/v1/sessions/{session_id}/complete",
                headers=_mutation_headers(idempotency_key=complete_key),
            )
            assert c1.status_code == 200
            c1_body = c1.json()
            assert c1_body["focus_session"]["total_active_seconds"] == 70
            assert c1_body["reward"]["raw_reward_seconds"] == 140
            assert c1_body["reward"]["credited_seconds"] == 140
            assert c1_body["reward"]["forfeited_seconds"] == 0
            assert c1_body["reward"]["available_balance_seconds"] == 140

            # Replay completion -> identical response and no double credit.
            c1_replay = client.post(
                f"/api/v1/sessions/{session_id}/complete",
                headers=_mutation_headers(idempotency_key=complete_key),
            )
            assert c1_replay.status_code == 200
            assert c1_replay.json() == c1_body

            # Read-only GET endpoints must not mutate any database table.
            snap_before_gets = _snapshot_all_tables(engine)
            wallet_resp = client.get("/api/v1/wallet", headers=_SAFE_HEADERS)
            assert wallet_resp.status_code == 200
            wallet_body = wallet_resp.json()
            assert wallet_body["available_balance_seconds"] == 140
            assert len(wallet_body["active_lots"]) == 1
            assert wallet_body["active_lots"][0]["remaining_seconds"] == 140

            tx_resp = client.get("/api/v1/wallet/transactions", headers=_SAFE_HEADERS)
            assert tx_resp.status_code == 200
            tx_body = tx_resp.json()
            assert tx_body["total"] == 1
            assert tx_body["items"][0]["transaction_type"] == "earn"
            assert tx_body["items"][0]["amount_seconds"] == 140
            assert "idempotency_key" not in tx_body["items"][0]

            assert client.get("/api/v1/sessions/current", headers=_SAFE_HEADERS).json()[
                "session"
            ] is None
            assert _snapshot_all_tables(engine) == snap_before_gets
            _assert_wallet_accounting_invariants(
                engine,
                now_utc=clock.current,
                expected_spendable_balance=140,
            )

    def test_policy_update_reassigns_active_sessions_and_governs_completion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _install_fake_clock(
            monkeypatch, datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
        )
        db_url = _setup_migrated_db(tmp_path, "m2_policy_focus.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            # Start session A and pause at 30s.
            s_a = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Policy Migration Work", "category": "coding"},
            ).json()
            a_id = s_a["id"]
            old_policy_id = s_a["policy_id"]

            clock.advance(30)
            assert (
                client.post(
                    f"/api/v1/sessions/{a_id}/pause", headers=_mutation_headers()
                ).status_code
                == 200
            )

            # Update active policy -> 3:1 ratio, 120s cap, 300s expiry, 60s min interval.
            clock.advance(10)
            put_1 = client.put(
                "/api/v1/policy",
                headers=_mutation_headers(),
                json={
                    "earn_ratio_numerator": 3,
                    "earn_ratio_denominator": 1,
                    "max_balance_seconds": 120,
                    "credit_expiry_seconds": 300,
                    "min_earning_interval_seconds": 60,
                },
            )
            assert put_1.status_code == 200
            new_policy_id = put_1.json()["id"]
            assert new_policy_id != old_policy_id

            # Session A was immediately reassigned with monotonic audit #1.
            detail_a = client.get(f"/api/v1/sessions/{a_id}", headers=_SAFE_HEADERS).json()
            assert detail_a["policy_id"] == new_policy_id
            assert len(detail_a["policy_audits"]) == 1
            assert detail_a["policy_audits"][0]["sequence_number"] == 1
            assert detail_a["policy_audits"][0]["previous_policy_id"] == old_policy_id
            assert detail_a["policy_audits"][0]["new_policy_id"] == new_policy_id

            # Resume and complete 30s later (60s total * 3 = 180s raw -> clamped to 120s cap).
            assert (
                client.post(
                    f"/api/v1/sessions/{a_id}/resume", headers=_mutation_headers()
                ).status_code
                == 200
            )
            clock.advance(30)
            comp_a = client.post(
                f"/api/v1/sessions/{a_id}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )
            assert comp_a.status_code == 200
            reward_a = comp_a.json()["reward"]
            assert reward_a["raw_reward_seconds"] == 180
            assert reward_a["credited_seconds"] == 120
            assert reward_a["forfeited_seconds"] == 60
            assert reward_a["available_balance_seconds"] == 120

            # Start session B and lower cap to 60s (below existing 120s balance, Q2).
            s_b = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Post-Cap Reduction", "category": "coding"},
            ).json()
            b_id = s_b["id"]
            clock.advance(60)

            put_2 = client.put(
                "/api/v1/policy",
                headers=_mutation_headers(),
                json={
                    "earn_ratio_numerator": 2,
                    "earn_ratio_denominator": 1,
                    "max_balance_seconds": 60,
                    "credit_expiry_seconds": 300,
                    "min_earning_interval_seconds": 60,
                },
            )
            assert put_2.status_code == 200

            # Existing wallet balance (120s) remains untouched (cap reduction does not confiscate).
            wallet_mid = client.get("/api/v1/wallet", headers=_SAFE_HEADERS).json()
            assert wallet_mid["available_balance_seconds"] == 120
            assert wallet_mid["max_balance_seconds"] == 60

            # Completing session B grants 0 credits (forfeits all 120s) with no zero-value rows.
            comp_b = client.post(
                f"/api/v1/sessions/{b_id}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )
            assert comp_b.status_code == 200
            reward_b = comp_b.json()["reward"]
            assert reward_b["raw_reward_seconds"] == 120
            assert reward_b["credited_seconds"] == 0
            assert reward_b["forfeited_seconds"] == 120
            assert reward_b["transaction_id"] is None
            assert reward_b["credit_lot_id"] is None
            assert reward_b["available_balance_seconds"] == 120

            _assert_wallet_accounting_invariants(
                engine,
                now_utc=clock.current,
                expected_spendable_balance=120,
            )

    def test_startup_recovery_review_policy_reassignment_and_post_7d_guard(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _install_fake_clock(
            monkeypatch, datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
        )
        db_url = _setup_migrated_db(tmp_path, "m2_recovery_review.db")

        # Boot 1: start an active focus session, advance 90s, and shut down without pausing.
        app1 = main_module.create_app(_make_settings(db_url))
        with TestClient(app1, base_url="http://127.0.0.1:8000") as client1:
            started = client1.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Interrupted Coding", "category": "coding"},
            )
            assert started.status_code == 201
            session_id = started.json()["id"]
            clock.advance(90)

        # Boot 2: lifespan recovery transitions active session to needs_review.
        clock.advance(15)
        app2 = main_module.create_app(_make_settings(db_url))
        with TestClient(app2, base_url="http://127.0.0.1:8000") as client2:
            engine2 = app2.state.db_engine
            current = client2.get("/api/v1/sessions/current", headers=_SAFE_HEADERS).json()
            assert current["session"]["id"] == session_id
            assert current["session"]["status"] == "needs_review"
            assert (
                current["session"]["interruption_reason"]
                == "server_restart_open_segment"
            )

            # Policy update while needs_review still reassigns policy_id cleanly (Q1).
            put_resp = client2.put(
                "/api/v1/policy",
                headers=_mutation_headers(),
                json={
                    "earn_ratio_numerator": 2,
                    "earn_ratio_denominator": 1,
                    "max_balance_seconds": 5000,
                    "credit_expiry_seconds": 3600,
                    "min_earning_interval_seconds": 60,
                },
            )
            assert put_resp.status_code == 200

            # Resolve via /review with adjust_and_complete -> 90s approved -> 180s earned.
            review_key = str(uuid4())
            review_payload = {
                "action": "adjust_and_complete",
                "approved_active_seconds": 90,
                "review_note": "Confirmed 90 seconds active before restart",
            }
            reviewed = client2.post(
                f"/api/v1/sessions/{session_id}/review",
                headers=_mutation_headers(idempotency_key=review_key),
                json=review_payload,
            )
            assert reviewed.status_code == 200
            review_body = reviewed.json()
            assert review_body["focus_session"]["status"] == "completed"
            assert review_body["focus_session"]["policy_id"] == put_resp.json()["id"]
            assert len(review_body["focus_session"]["policy_audits"]) == 1
            assert review_body["review_audit"]["approved_active_seconds"] == 90
            assert review_body["reward"]["credited_seconds"] == 180

            # Replay review within 7d window -> identical response.
            review_replay = client2.post(
                f"/api/v1/sessions/{session_id}/review",
                headers=_mutation_headers(idempotency_key=review_key),
                json=review_payload,
            )
            assert review_replay.status_code == 200
            assert review_replay.json() == review_body

            # Advance >7 days and delete expired idempotency records via another operation:
            # terminal state protects completed session against duplicate completion/review.
            clock.advance(8 * 86400)
            with immediate_transaction(engine2) as db_sess:
                db_sess.query(IdempotencyRecord).delete()

            post_expiry_complete = client2.post(
                f"/api/v1/sessions/{session_id}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )
            assert post_expiry_complete.status_code == 409
            assert post_expiry_complete.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            post_expiry_review = client2.post(
                f"/api/v1/sessions/{session_id}/review",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
                json=review_payload,
            )
            assert post_expiry_review.status_code == 409
            assert post_expiry_review.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Start and pause session P, then restart app -> paused survives restart (ADR-008).
            paused_start = client2.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Paused Across Restart", "category": "reading"},
            ).json()
            paused_id = paused_start["id"]
            clock.advance(45)
            assert (
                client2.post(
                    f"/api/v1/sessions/{paused_id}/pause", headers=_mutation_headers()
                ).status_code
                == 200
            )

        app3 = main_module.create_app(_make_settings(db_url))
        with TestClient(app3, base_url="http://127.0.0.1:8000") as client3:
            engine3 = app3.state.db_engine
            paused_curr = client3.get("/api/v1/sessions/current", headers=_SAFE_HEADERS).json()
            assert paused_curr["session"]["id"] == paused_id
            assert paused_curr["session"]["status"] == "paused"

            cancelled = client3.post(
                f"/api/v1/sessions/{paused_id}/cancel", headers=_mutation_headers()
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "cancelled"
            assert cancelled.json()["reward_seconds_granted"] == 0

            # Wallet GET reports 0 spendable while overdue lot remains unmaterialized (180s ledger gap).
            wallet_overdue = client3.get("/api/v1/wallet", headers=_SAFE_HEADERS).json()
            assert wallet_overdue["available_balance_seconds"] == 0
            assert wallet_overdue["active_lots"] == []
            _assert_wallet_accounting_invariants(
                engine3,
                now_utc=clock.current,
                expected_spendable_balance=0,
                expected_ledger_balance=180,
            )

            # Start an interrupted second session to exercise discard_session recovery flow.
            discard_start = client3.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Accidental Restart Session", "category": "admin"},
            )
            assert discard_start.status_code == 201
            discard_id = discard_start.json()["id"]
            clock.advance(40)

        # Boot 4: recover interrupted second session to needs_review and resolve with discard_session.
        clock.advance(15)
        app4 = main_module.create_app(_make_settings(db_url))
        with TestClient(app4, base_url="http://127.0.0.1:8000") as client4:
            engine4 = app4.state.db_engine
            curr_discard = client4.get("/api/v1/sessions/current", headers=_SAFE_HEADERS).json()
            assert curr_discard["session"]["id"] == discard_id
            assert curr_discard["session"]["status"] == "needs_review"
            assert (
                curr_discard["session"]["interruption_reason"]
                == "server_restart_open_segment"
            )

            snap_before_discard = _snapshot_all_tables(engine4)
            discard_key = str(uuid4())
            discard_payload = {
                "action": "discard_session",
                "review_note": "Discarded accidental session after restart",
            }
            discarded = client4.post(
                f"/api/v1/sessions/{discard_id}/review",
                headers=_mutation_headers(idempotency_key=discard_key),
                json=discard_payload,
            )
            assert discarded.status_code == 200
            discard_body = discarded.json()
            assert discard_body["focus_session"]["status"] == "cancelled"
            assert discard_body["focus_session"]["reward_seconds_granted"] == 0
            assert discard_body["review_audit"]["action"] == "discard_session"
            assert discard_body["review_audit"]["approved_active_seconds"] == 0
            assert (
                discard_body["review_audit"]["review_note"]
                == "Discarded accidental session after restart"
            )
            assert discard_body["reward"] is None

            # Idempotent replay of discard_session returns identical response without extra writes.
            discard_replay = client4.post(
                f"/api/v1/sessions/{discard_id}/review",
                headers=_mutation_headers(idempotency_key=discard_key),
                json=discard_payload,
            )
            assert discard_replay.status_code == 200
            assert discard_replay.json() == discard_body

            # Confirm persisted review audit and zero wallet/lot additions.
            detail_discard = client4.get(
                f"/api/v1/sessions/{discard_id}", headers=_SAFE_HEADERS
            ).json()
            assert detail_discard["status"] == "cancelled"
            assert len(detail_discard["review_audits"]) == 1
            assert detail_discard["review_audits"][0]["action"] == "discard_session"

            snap_after_discard = _snapshot_all_tables(engine4)
            assert snap_after_discard["wallet_transactions"] == snap_before_discard["wallet_transactions"]
            assert snap_after_discard["credit_lots"] == snap_before_discard["credit_lots"]
            _assert_wallet_accounting_invariants(
                engine4,
                now_utc=clock.current,
                expected_spendable_balance=0,
                expected_ledger_balance=180,
            )

    def test_wallet_expiry_materialization_and_accounting_reconciliation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _install_fake_clock(
            monkeypatch, datetime(2026, 12, 19, 11, 0, 0, tzinfo=timezone.utc)
        )
        db_url = _setup_migrated_db(tmp_path, "m2_expiry_reconcile.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            # Lot 1: 60s focus -> 120s credit expiring in 172,800s.
            s1 = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Long Lot Work", "category": "coding"},
            ).json()
            clock.advance(60)
            client.post(
                f"/api/v1/sessions/{s1['id']}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )

            # Switch to short expiry policy (600s) and earn Lot 2: 90s focus -> 180s credit.
            assert (
                client.put(
                    "/api/v1/policy",
                    headers=_mutation_headers(),
                    json={
                        "earn_ratio_numerator": 2,
                        "earn_ratio_denominator": 1,
                        "max_balance_seconds": 10800,
                        "credit_expiry_seconds": 600,
                        "min_earning_interval_seconds": 60,
                    },
                ).status_code
                == 200
            )
            s2 = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Short Lot Work", "category": "coding"},
            ).json()
            clock.advance(90)
            client.post(
                f"/api/v1/sessions/{s2['id']}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )

            # Advance 700s: Lot 2 is overdue, Lot 1 is still active.
            clock.advance(700)
            snap_before_wallet_get = _snapshot_all_tables(engine)
            wallet_view = client.get("/api/v1/wallet", headers=_SAFE_HEADERS).json()
            assert wallet_view["available_balance_seconds"] == 120
            assert len(wallet_view["active_lots"]) == 1
            assert wallet_view["active_lots"][0]["remaining_seconds"] == 120
            # GET /wallet must remain strictly read-only without materializing Lot 2 expiry.
            assert _snapshot_all_tables(engine) == snap_before_wallet_get

            # Next earning write materializes Lot 2 expiry (-180s) and adds +120s -> 240s.
            s3 = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Materialize Trigger", "category": "coding"},
            ).json()
            clock.advance(60)
            c3 = client.post(
                f"/api/v1/sessions/{s3['id']}/complete",
                headers=_mutation_headers(idempotency_key=str(uuid4())),
            )
            assert c3.status_code == 200
            assert c3.json()["reward"]["available_balance_seconds"] == 240

            with engine.connect() as conn:
                expire_txs = conn.execute(
                    text(
                        "SELECT amount_seconds FROM wallet_transactions WHERE transaction_type = 'expire'"
                    )
                ).scalars().all()
                alloc_count = conn.execute(
                    text("SELECT COUNT(*) FROM wallet_allocations")
                ).scalar_one()
            assert expire_txs == [-180]
            assert alloc_count == 1
            _assert_wallet_accounting_invariants(
                engine,
                now_utc=clock.current,
                expected_spendable_balance=240,
            )

    def test_adr010_mutual_exclusion_on_start_and_resume(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _install_fake_clock(
            monkeypatch, datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        )
        db_url = _setup_migrated_db(tmp_path, "m2_adr010.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            # Seed active entertainment session -> focus start must return 409 without DB changes.
            ent_id = _seed_active_entertainment(engine, clock.current)
            snap_with_ent = _snapshot_all_tables(engine)
            blocked_start = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Blocked Focus", "category": "coding"},
            )
            assert blocked_start.status_code == 409
            assert blocked_start.json()["error"]["code"] == "CONFLICTING_ACTIVE_SESSION"
            assert _snapshot_all_tables(engine) == snap_with_ent

            # Complete entertainment session and close its open segment -> focus start + pause succeeds.
            clock.advance(10)
            with immediate_transaction(engine) as db_sess:
                ent = db_sess.get(EntertainmentSession, ent_id)
                assert ent is not None
                open_seg = db_sess.execute(
                    select(EntertainmentSessionSegment).where(
                        EntertainmentSessionSegment.entertainment_session_id == ent_id,
                        EntertainmentSessionSegment.ended_at.is_(None),
                    )
                ).scalar_one()
                open_seg.ended_at = clock.current
                open_seg.duration_seconds = 10
                ent.status = "completed"
                ent.ended_at = clock.current
                ent.total_active_seconds = 10

            started = client.post(
                "/api/v1/sessions",
                headers=_mutation_headers(),
                json={"title": "Resumable Focus", "category": "coding"},
            )
            assert started.status_code == 201
            focus_id = started.json()["id"]
            clock.advance(20)
            assert (
                client.post(
                    f"/api/v1/sessions/{focus_id}/pause", headers=_mutation_headers()
                ).status_code
                == 200
            )

            # Seed new active entertainment session -> focus resume must fail 409, staying paused.
            _seed_active_entertainment(engine, clock.current)
            snap_before_resume = _snapshot_all_tables(engine)
            blocked_resume = client.post(
                f"/api/v1/sessions/{focus_id}/resume", headers=_mutation_headers()
            )
            assert blocked_resume.status_code == 409
            assert blocked_resume.json()["error"]["code"] == "CONFLICTING_ACTIVE_SESSION"
            assert _snapshot_all_tables(engine) == snap_before_resume

    def test_security_middleware_enforced_across_all_milestone2_mutation_routes(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "m2_security_routes.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine
            dummy_id = str(uuid4())
            snap_initial = _snapshot_all_tables(engine)

            mutation_routes: list[tuple[str, str, dict[str, object] | None]] = [
                (
                    "PUT",
                    "/api/v1/policy",
                    {
                        "earn_ratio_numerator": 2,
                        "earn_ratio_denominator": 1,
                        "max_balance_seconds": 10800,
                        "credit_expiry_seconds": 172800,
                        "min_earning_interval_seconds": 60,
                    },
                ),
                (
                    "POST",
                    "/api/v1/sessions",
                    {"title": "Security Check", "category": "coding"},
                ),
                ("POST", f"/api/v1/sessions/{dummy_id}/pause", None),
                ("POST", f"/api/v1/sessions/{dummy_id}/resume", None),
                ("POST", f"/api/v1/sessions/{dummy_id}/complete", None),
                ("POST", f"/api/v1/sessions/{dummy_id}/cancel", None),
                (
                    "POST",
                    f"/api/v1/sessions/{dummy_id}/review",
                    {"action": "discard_session", "review_note": "Security probe"},
                ),
            ]

            for method, path, body in mutation_routes:
                # 1. Invalid Host -> 403 INVALID_HOST
                r_host = client.request(
                    method,
                    path,
                    headers={
                        "Host": "evil.example:8000",
                        "Origin": "http://127.0.0.1:5173",
                        "Sec-Fetch-Site": "same-origin",
                        REQUIRED_CUSTOM_HEADER: "1",
                    },
                    json=body,
                )
                assert r_host.status_code == 403
                assert r_host.json()["error"]["code"] == "INVALID_HOST"

                # 2. Missing X-Tymora-Request header -> 403 CSRF_FAILED
                r_no_hdr = client.request(
                    method,
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://127.0.0.1:5173",
                        "Sec-Fetch-Site": "same-origin",
                    },
                    json=body,
                )
                assert r_no_hdr.status_code == 403
                assert r_no_hdr.json()["error"]["code"] == "CSRF_FAILED"

                # 3. Disallowed Origin -> 403 ORIGIN_NOT_ALLOWED
                r_origin = client.request(
                    method,
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://evil.example",
                        "Sec-Fetch-Site": "same-origin",
                        REQUIRED_CUSTOM_HEADER: "1",
                    },
                    json=body,
                )
                assert r_origin.status_code == 403
                assert r_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

                # 4. Cross-site Sec-Fetch-Site -> 403 CSRF_FAILED
                r_fetch = client.request(
                    method,
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://127.0.0.1:5173",
                        "Sec-Fetch-Site": "cross-site",
                        REQUIRED_CUSTOM_HEADER: "1",
                    },
                    json=body,
                )
                assert r_fetch.status_code == 403
                assert r_fetch.json()["error"]["code"] == "CSRF_FAILED"

                # 5. Non-browser mutation without trusted local services enabled -> 403
                r_non_browser = client.request(
                    method,
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        REQUIRED_CUSTOM_HEADER: "1",
                    },
                    json=body,
                )
                assert r_non_browser.status_code == 403
                assert r_non_browser.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

            assert _snapshot_all_tables(engine) == snap_initial
