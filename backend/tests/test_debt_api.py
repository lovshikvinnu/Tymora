"""Focused T5 HTTP API, schema validation, read-only snapshot, and security tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.core.config import Settings
from app.core.constants import POSTGRES_INT32_MAX
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.database.session import build_engine, immediate_transaction
import app.main as main_module
from app.models import EntertainmentPolicy, EntertainmentSession
from app.services import debt_service, focus_service, policy_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]

_SAFE_HEADERS = {"Host": "127.0.0.1:8000"}
_MUTATION_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    REQUIRED_CUSTOM_HEADER: "1",
}

_ALL_TABLES = (
    "reward_policies",
    "entertainment_policies",
    "focus_sessions",
    "focus_session_segments",
    "focus_session_review_audits",
    "focus_session_policy_audits",
    "entertainment_sessions",
    "entertainment_session_segments",
    "entertainment_session_leases",
    "credit_lot_reservations",
    "entertainment_lease_reports",
    "entertainment_extension_requests",
    "extension_authorizations",
    "debt_lots",
    "focus_reward_settlements",
    "debt_repayment_allocations",
    "wallet_transactions",
    "credit_lots",
    "wallet_allocations",
    "idempotency_records",
)


def _setup_migrated_db(tmp_path: Path, filename: str = "t5_api.db") -> str:
    db_path = tmp_path / filename
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


def _make_settings(db_url: str) -> Settings:
    return Settings(
        _env_file=None,
        env="test",
        database_url=db_url,
        host="127.0.0.1",
        port=8000,
        cors_allowed_origins=("http://127.0.0.1:5173",),
    )


def _snapshot_all_tables(engine) -> dict[str, list[tuple]]:
    snapshot: dict[str, list[tuple]] = {}
    with engine.connect() as conn:
        for table in _ALL_TABLES:
            rows = conn.execute(text(f'SELECT * FROM "{table}"')).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
    return snapshot


def _seed_entertainment_session(engine, *, status: str = "active", now: datetime) -> UUID:
    with immediate_transaction(engine) as s:
        ent = EntertainmentSession(
            activity_label="YouTube",
            status=status,
            started_at=now,
            paused_at=now if status == "paused" else None,
            ended_at=now if status == "completed" else None,
            total_active_seconds=0,
            credits_deducted_seconds=0,
            overdraft_seconds=0,
        )
        s.add(ent)
        s.flush()
        return ent.id


class TestExtensionQuoteAndConfirmRoutes:
    def test_extension_quote_validation_idempotency_and_conflicts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "ext_quote_api.db")
        app = main_module.create_app(_make_settings(db_url))
        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine
            es_id = _seed_entertainment_session(engine, status="active", now=t0)

            # Missing Idempotency-Key -> 400 MISSING_IDEMPOTENCY_KEY
            r_missing = client.post(
                "/api/v1/extension-requests",
                headers=_MUTATION_HEADERS,
                json={"entertainment_session_id": str(es_id), "requested_seconds": 300},
            )
            assert r_missing.status_code == 400
            assert r_missing.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            # Malformed Idempotency-Key -> 422 VALIDATION_ERROR
            r_bad_key = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": "not-a-uuid"},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 300},
            )
            assert r_bad_key.status_code == 422

            # Invalid UUID, bool/float/string/non-positive/overflow durations, extra fields -> 422
            bad_payloads = [
                {"entertainment_session_id": "bad-uuid", "requested_seconds": 300},
                {"entertainment_session_id": str(uuid4()).replace("-", "")[:12] + "1" + "0" * 19, "requested_seconds": 300},
                {"entertainment_session_id": str(es_id), "requested_seconds": True},
                {"entertainment_session_id": str(es_id), "requested_seconds": 300.5},
                {"entertainment_session_id": str(es_id), "requested_seconds": "300"},
                {"entertainment_session_id": str(es_id), "requested_seconds": 0},
                {"entertainment_session_id": str(es_id), "requested_seconds": -10},
                {"entertainment_session_id": str(es_id), "requested_seconds": POSTGRES_INT32_MAX + 1},
                {"entertainment_session_id": str(es_id), "requested_seconds": 300, "extra": 1},
            ]
            for payload in bad_payloads:
                resp = client.post(
                    "/api/v1/extension-requests",
                    headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                    json=payload,
                )
                assert resp.status_code == 422, f"Expected 422 for {payload!r}, got {resp.status_code}"

            # Valid quote creation -> 201 Created, exact schema, no idempotency_key
            quote_key = str(uuid4())
            r_ok = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": quote_key},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 900},
            )
            assert r_ok.status_code == 201
            body = r_ok.json()
            assert "idempotency_key" not in r_ok.text
            assert set(body.keys()) == {
                "request_id",
                "entertainment_session_id",
                "policy_id",
                "reward_policy_id",
                "requested_seconds",
                "quoted_outstanding_debt_seconds",
                "quoted_productive_repayment_seconds",
                "max_extension_seconds",
                "max_outstanding_debt_seconds",
                "created_at",
                "expires_at",
                "replayed",
            }
            assert body["entertainment_session_id"] == str(es_id)
            assert body["requested_seconds"] == 900
            assert body["quoted_outstanding_debt_seconds"] == 900
            assert body["quoted_productive_repayment_seconds"] == 450
            assert body["max_extension_seconds"] == 900
            assert body["max_outstanding_debt_seconds"] == 3600
            assert body["replayed"] is False
            assert body["created_at"].endswith("Z")
            assert body["expires_at"].endswith("Z")

            # Idempotent replay -> identical quote fields with replayed=True
            r_replay = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": quote_key},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 900},
            )
            assert r_replay.status_code == 201
            replay_body = r_replay.json()
            assert replay_body["request_id"] == body["request_id"]
            assert replay_body["replayed"] is True

            # Same Idempotency-Key + different payload -> 409 IDEMPOTENCY_KEY_CONFLICT
            r_conflict = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": quote_key},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 600},
            )
            assert r_conflict.status_code == 409
            assert r_conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Over max_extension_seconds -> 409 DEBT_LIMIT_EXCEEDED
            r_over = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 901},
            )
            assert r_over.status_code == 409
            assert r_over.json()["error"]["code"] == "DEBT_LIMIT_EXCEEDED"

            # Unknown session -> 404 ENTERTAINMENT_SESSION_NOT_FOUND
            r_404 = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(uuid4()), "requested_seconds": 300},
            )
            assert r_404.status_code == 404
            assert r_404.json()["error"]["code"] == "ENTERTAINMENT_SESSION_NOT_FOUND"

    def test_extension_confirm_empty_body_replay_expiry_policy_drift_and_paused_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "ext_confirm_api.db")
        app = main_module.create_app(_make_settings(db_url))
        t0 = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine
            es_id = _seed_entertainment_session(engine, status="paused", now=t0)

            q1_resp = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 300},
            )
            assert q1_resp.status_code == 201
            q1_id = q1_resp.json()["request_id"]

            # Missing Idempotency-Key -> 400
            r_no_key = client.post(
                f"/api/v1/extension-requests/{q1_id}/confirm",
                headers=_MUTATION_HEADERS,
                json={},
            )
            assert r_no_key.status_code == 400
            assert r_no_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            # Non-empty payload rejected -> 422
            r_non_empty = client.post(
                f"/api/v1/extension-requests/{q1_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"requested_seconds": 100},
            )
            assert r_non_empty.status_code == 422

            # Invalid request UUID -> 422
            r_bad_uuid = client.post(
                "/api/v1/extension-requests/not-a-uuid/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert r_bad_uuid.status_code == 422

            # Valid confirm on paused session -> 201 Created, stays paused, zero leases
            confirm_key = str(uuid4())
            r_confirm = client.post(
                f"/api/v1/extension-requests/{q1_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": confirm_key},
                json={},
            )
            assert r_confirm.status_code == 201
            assert "idempotency_key" not in r_confirm.text
            c_body = r_confirm.json()
            assert set(c_body.keys()) == {
                "authorization_id",
                "request_id",
                "entertainment_session_id",
                "policy_id",
                "approved_seconds",
                "consumed_seconds",
                "released_seconds",
                "remaining_exposure_seconds",
                "status",
                "confirmed_at",
                "released_at",
                "resolved_at",
                "revocation_reason",
                "replayed",
            }
            assert c_body["approved_seconds"] == 300
            assert c_body["remaining_exposure_seconds"] == 300
            assert c_body["status"] == "active"
            assert c_body["replayed"] is False

            with engine.connect() as conn:
                status_val = conn.execute(
                    text("SELECT status FROM entertainment_sessions WHERE id = :id"),
                    {"id": UUID(str(es_id)).hex},
                ).scalar_one()
                lease_count = conn.execute(
                    text("SELECT COUNT(*) FROM entertainment_session_leases")
                ).scalar_one()
            assert status_val == "paused"
            assert lease_count == 0

            # Replay confirmation -> 200 OK with replayed=True
            r_replay = client.post(
                f"/api/v1/extension-requests/{q1_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": confirm_key},
                json={},
            )
            assert r_replay.status_code == 200
            assert r_replay.json()["authorization_id"] == c_body["authorization_id"]
            assert r_replay.json()["replayed"] is True

            # Different key on same confirmed request -> 409 INVALID_STATE_TRANSITION
            r_diff_key = client.post(
                f"/api/v1/extension-requests/{q1_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert r_diff_key.status_code == 409
            assert r_diff_key.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Release q1 authorization so we can test quote expiry & policy drift
            debt_service.release_extension_authorization(
                engine, authorization_id=c_body["authorization_id"]
            )

            # Quote q2, let 300s expire -> 409 EXTENSION_QUOTE_EXPIRED
            q2_id = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 300},
            ).json()["request_id"]
            monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(seconds=300))
            r_exp = client.post(
                f"/api/v1/extension-requests/{q2_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert r_exp.status_code == 409
            assert r_exp.json()["error"]["code"] == "EXTENSION_QUOTE_EXPIRED"

            # Reused confirm_key on q2 -> 409 IDEMPOTENCY_KEY_CONFLICT
            r_reuse = client.post(
                f"/api/v1/extension-requests/{q2_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": confirm_key},
                json={},
            )
            assert r_reuse.status_code == 409
            assert r_reuse.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Quote q3, update RewardPolicy -> 409 POLICY_CHANGED
            q3_id = client.post(
                "/api/v1/extension-requests",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 300},
            ).json()["request_id"]
            policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=3,
                earn_ratio_denominator=1,
                max_balance_seconds=10800,
                credit_expiry_seconds=172800,
                min_earning_interval_seconds=60,
                now_utc=t0 + timedelta(seconds=305),
            )
            r_drift = client.post(
                f"/api/v1/extension-requests/{q3_id}/confirm",
                headers={**_MUTATION_HEADERS, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert r_drift.status_code == 409
            assert r_drift.json()["error"]["code"] == "POLICY_CHANGED"


class TestReadOnlyDebtRoutes:
    def test_get_debt_summary_fifo_exposure_capacity_policy_error_and_zero_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "debt_summary_api.db")
        app = main_module.create_app(_make_settings(db_url))
        t0 = datetime(2026, 12, 22, 11, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine
            es_id = _seed_entertainment_session(engine, status="active", now=t0)

            # Empty summary
            snap_before_empty = _snapshot_all_tables(engine)
            r_empty = client.get("/api/v1/debt", headers=_SAFE_HEADERS)
            assert r_empty.status_code == 200
            assert _snapshot_all_tables(engine) == snap_before_empty
            assert r_empty.json()["outstanding_debt_seconds"] == 0
            assert r_empty.json()["active_extension_exposure_seconds"] == 0
            assert r_empty.json()["max_outstanding_debt_seconds"] == 3600
            assert r_empty.json()["remaining_debt_capacity_seconds"] == 3600
            assert r_empty.json()["open_debt_lots"] == []

            # Create 200s authorization -> consume 25s at t0, 15s at t0+10s -> 40s debt, 160s exposure
            q = debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=200,
                idempotency_key=str(uuid4()),
            )
            auth = debt_service.confirm_extension_request(
                engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
            )
            l1 = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=1,
                requested_seconds=30,
                idempotency_key=str(uuid4()),
            )
            s1 = debt_service.settle_extension_lease_report(
                engine,
                lease_id=l1.lease_id,
                reported_active_seconds=25,
                idempotency_key=str(uuid4()),
            )
            monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(seconds=10))
            l2 = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=2,
                requested_seconds=20,
                idempotency_key=str(uuid4()),
            )
            s2 = debt_service.settle_extension_lease_report(
                engine,
                lease_id=l2.lease_id,
                reported_active_seconds=15,
                idempotency_key=str(uuid4()),
            )

            # Pause entertainment session first (ADR-010) and seed an unmaterialized
            # overdue focus credit lot to verify GET /api/v1/debt NEVER writes or expires lots.
            with immediate_transaction(engine) as s:
                s.execute(
                    text("UPDATE entertainment_sessions SET status = 'paused' WHERE id = :id"),
                    {"id": es_id.hex},
                )
            fs_id = focus_service.start_focus_session(
                engine,
                title="Overdue Lot",
                category="coding",
                now_utc=t0 - timedelta(hours=60),
            ).id
            focus_service.pause_focus_session(engine, fs_id, now_utc=t0 - timedelta(hours=59))
            snap_before = _snapshot_all_tables(engine)
            r_debt = client.get("/api/v1/debt", headers=_SAFE_HEADERS)
            assert r_debt.status_code == 200
            assert _snapshot_all_tables(engine) == snap_before

            d = r_debt.json()
            assert d["outstanding_debt_seconds"] == 40
            assert d["active_extension_exposure_seconds"] == 160
            assert d["total_debt_and_exposure_seconds"] == 200
            assert d["max_outstanding_debt_seconds"] == 3600
            assert d["remaining_debt_capacity_seconds"] == 3400
            assert d["as_of"].endswith("Z")
            assert [lot["debt_lot_id"] for lot in d["open_debt_lots"]] == [
                str(s1.debt_lot_id),
                str(s2.debt_lot_id),
            ]
            assert d["open_debt_lots"][0]["amount_seconds"] == 25
            assert d["open_debt_lots"][0]["repaid_seconds"] == 0
            assert d["open_debt_lots"][0]["remaining_seconds"] == 25

            # Missing active EntertainmentPolicy fails closed with 500 INTERNAL_ERROR
            with immediate_transaction(engine) as s:
                s.execute(text("UPDATE entertainment_policies SET is_active = 0"))
            r_500 = client.get("/api/v1/debt", headers=_SAFE_HEADERS)
            assert r_500.status_code == 500
            assert r_500.json()["error"]["code"] == "INTERNAL_ERROR"

    def test_get_debt_transactions_union_ordering_filters_pagination_and_zero_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "debt_tx_api.db")
        app = main_module.create_app(_make_settings(db_url))
        t0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            # Empty history
            snap_empty = _snapshot_all_tables(engine)
            r_empty = client.get("/api/v1/debt/transactions", headers=_SAFE_HEADERS)
            assert r_empty.status_code == 200
            assert r_empty.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}
            assert _snapshot_all_tables(engine) == snap_empty

            # Create 2 grants at EXACT same timestamp t0 (to test deterministic id DESC tie-break)
            es_id = _seed_entertainment_session(engine, status="active", now=t0)
            q = debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=200,
                idempotency_key=str(uuid4()),
            )
            auth = debt_service.confirm_extension_request(
                engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
            )
            l1 = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=1,
                requested_seconds=30,
                idempotency_key=str(uuid4()),
            )
            g1 = debt_service.settle_extension_lease_report(
                engine, lease_id=l1.lease_id, reported_active_seconds=20, idempotency_key=str(uuid4())
            )
            l2 = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=2,
                requested_seconds=30,
                idempotency_key=str(uuid4()),
            )
            g2 = debt_service.settle_extension_lease_report(
                engine, lease_id=l2.lease_id, reported_active_seconds=25, idempotency_key=str(uuid4())
            )
            debt_service.release_extension_authorization(
                engine, authorization_id=auth.authorization_id
            )
            with immediate_transaction(engine) as s:
                s.execute(
                    text("UPDATE entertainment_sessions SET status = 'completed' WHERE id = :id"),
                    {"id": es_id.hex},
                )

            # Complete a 60s focus session at t0 + 120s -> gross 120s repays BOTH lots (20s + 25s) -> 2 repay entries
            fs = focus_service.start_focus_session(
                engine, title="Repay Focus", category="coding", now_utc=t0 + timedelta(seconds=60)
            )
            focus_service.complete_focus_session(
                engine, fs.id, idempotency_key=str(uuid4()), now_utc=t0 + timedelta(seconds=120)
            )

            # Verify zero wallet spend/debt tx created for debt itself (only focus earn for remaining 75s)
            snap_before = _snapshot_all_tables(engine)

            # Unfiltered combined history (2 repays at t0+120s, 2 grants at t0) -> total 4
            r_all = client.get("/api/v1/debt/transactions", headers=_SAFE_HEADERS)
            assert r_all.status_code == 200
            assert "idempotency_key" not in r_all.text
            assert _snapshot_all_tables(engine) == snap_before

            all_body = r_all.json()
            assert all_body["total"] == 4
            assert all_body["limit"] == 20
            assert all_body["offset"] == 0
            items = all_body["items"]
            assert [i["transaction_type"] for i in items] == ["repay", "repay", "grant", "grant"]

            # Tie-breaking on equal timestamps: id DESC
            assert UUID(items[0]["id"]) > UUID(items[1]["id"])
            assert UUID(items[2]["id"]) > UUID(items[3]["id"])

            # Verify negative amounts & source FKs for repay items, positive amounts & source FKs for grant items
            for item in items[:2]:
                assert item["amount_seconds"] < 0
                assert item["repayment_allocation_id"] == item["id"]
                assert item["settlement_id"] is not None
                assert item["focus_session_id"] == str(fs.id)
                assert item["debt_lot_id"] in {str(g1.debt_lot_id), str(g2.debt_lot_id)}
                assert item["extension_authorization_id"] is None
                assert item["lease_report_id"] is None
                assert item["created_at"].endswith("Z")

            for item in items[2:]:
                assert item["amount_seconds"] > 0
                assert item["debt_lot_id"] == item["id"]
                assert item["extension_authorization_id"] == str(auth.authorization_id)
                assert item["lease_report_id"] in {str(g1.report_id), str(g2.report_id)}
                assert item["repayment_allocation_id"] is None
                assert item["settlement_id"] is None
                assert item["focus_session_id"] is None
                assert item["created_at"].endswith("Z")

            # Filters: grant-only and repay-only
            r_grants = client.get(
                "/api/v1/debt/transactions?transaction_type=grant", headers=_SAFE_HEADERS
            )
            assert r_grants.status_code == 200
            assert r_grants.json()["total"] == 2
            assert {i["amount_seconds"] for i in r_grants.json()["items"]} == {20, 25}

            r_repays = client.get(
                "/api/v1/debt/transactions?transaction_type=repay", headers=_SAFE_HEADERS
            )
            assert r_repays.status_code == 200
            assert r_repays.json()["total"] == 2
            assert {i["amount_seconds"] for i in r_repays.json()["items"]} == {-20, -25}

            # Pagination slice
            r_page = client.get(
                "/api/v1/debt/transactions?limit=2&offset=1", headers=_SAFE_HEADERS
            )
            assert r_page.status_code == 200
            page_body = r_page.json()
            assert page_body["total"] == 4
            assert page_body["limit"] == 2
            assert page_body["offset"] == 1
            assert page_body["items"] == items[1:3]

            # Invalid query parameters -> 422
            for bad_qs in ("transaction_type=other", "limit=0", "limit=101", "offset=-1"):
                assert (
                    client.get(f"/api/v1/debt/transactions?{bad_qs}", headers=_SAFE_HEADERS).status_code
                    == 422
                )

            assert _snapshot_all_tables(engine) == snap_before


class TestT5SecurityAndScopeBoundaries:
    def test_security_middleware_enforces_host_origin_and_csrf_on_new_routes(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "t5_security.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            # GET routes allow safe access with valid Host without X-Tymora-Request, reject invalid Host
            assert client.get("/api/v1/debt", headers=_SAFE_HEADERS).status_code == 200
            assert client.get("/api/v1/debt/transactions", headers=_SAFE_HEADERS).status_code == 200
            assert client.get("/api/v1/debt", headers={"Host": "evil.example"}).status_code == 403
            assert (
                client.get("/api/v1/debt/transactions", headers={"Host": "evil.example"}).status_code
                == 403
            )

            # Mutating routes reject missing Host, bad Origin, cross-site Sec-Fetch-Site, missing X-Tymora-Request
            for path, body in (
                (
                    "/api/v1/extension-requests",
                    {"entertainment_session_id": str(uuid4()), "requested_seconds": 60},
                ),
                (f"/api/v1/extension-requests/{uuid4()}/confirm", {}),
            ):
                assert (
                    client.post(
                        path,
                        headers={**_MUTATION_HEADERS, "Host": "evil.example"},
                        json=body,
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        path,
                        headers={**_MUTATION_HEADERS, "Origin": "http://evil.example"},
                        json=body,
                    ).status_code
                    == 403
                )
                assert (
                    client.post(
                        path,
                        headers={**_MUTATION_HEADERS, "Sec-Fetch-Site": "cross-site"},
                        json=body,
                    ).status_code
                    == 403
                )
                headers_no_csrf = {
                    k: v for k, v in _MUTATION_HEADERS.items() if k != REQUIRED_CUSTOM_HEADER
                }
                assert client.post(path, headers=headers_no_csrf, json=body).status_code == 403

            # Confirm strictly T5 routes only (no Stage 3.3 or entertainment-policy routes)
            route_paths = set(app.openapi()["paths"].keys())
            assert "/api/v1/extension-requests" in route_paths
            assert "/api/v1/extension-requests/{request_id}/confirm" in route_paths
            assert "/api/v1/debt" in route_paths
            assert "/api/v1/debt/transactions" in route_paths
            assert all("entertainment-policy" not in p for p in route_paths)
            assert {p for p in route_paths if "/targets" in p} == {
                "/api/v1/devices/{device_id}/targets"
            }
            assert {p for p in route_paths if "entertainment-sessions" in p} == {
                "/api/v1/entertainment-sessions",
                "/api/v1/entertainment-sessions/current",
                "/api/v1/entertainment-sessions/{session_id}",
                "/api/v1/entertainment-sessions/{session_id}/resume",
                "/api/v1/entertainment-sessions/{session_id}/pause",
                "/api/v1/entertainment-sessions/{session_id}/stop",
                "/api/v1/entertainment-sessions/{session_id}/recovery/waive",
            }
            assert {p for p in route_paths if "/agent/" in p} == {
                "/api/v1/agent/enrollments",
                "/api/v1/agent/enforcement-preferences",
                "/api/v1/agent/heartbeat",
                "/api/v1/agent/state",
                "/api/v1/agent/leases/renew",
                "/api/v1/agent/leases/{lease_id}/report",
                "/api/v1/agent/commands/next",
                "/api/v1/agent/commands/{command_id}/ack",
                "/api/v1/agent/commands/{command_id}/complete",
            }
