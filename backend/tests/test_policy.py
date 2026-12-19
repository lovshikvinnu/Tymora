"""Tests for Stage 4 policy APIs, bounds, immediate reassignment, chronological audit, rollback, and concurrency."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import BadRequestError, InternalError, ValidationError
from app.database.session import build_engine, create_session_factory, immediate_transaction
import app.main as main_module
from app.models.focus import FocusSession, FocusSessionPolicyAudit
from app.models.policy import RewardPolicy
from app.models.wallet import CreditLot
from app.repositories import policy_repository, wallet_repository
from app.services import idempotency_service, policy_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]

_BROWSER_MUTATION_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    "X-Tymora-Request": "1",
}


def _setup_migrated_db(tmp_path: Path, name: str = "policy.db") -> str:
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
    tables = (
        "reward_policies",
        "focus_sessions",
        "focus_session_policy_audits",
        "wallet_transactions",
        "credit_lots",
        "wallet_allocations",
        "idempotency_records",
    )
    snapshot: dict[str, list[tuple[object, ...]]] = {}
    with engine.connect() as conn:
        for table in tables:
            rows = conn.execute(text(f"SELECT * FROM {table} ORDER BY id ASC")).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
    return snapshot


def _seed_focus_session(
    engine: Engine,
    *,
    policy_id: UUID,
    status: str = "active",
    title: str = "Deep Work",
    started_at: datetime | None = None,
) -> UUID:
    ts = started_at or datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
    with immediate_transaction(engine) as session:
        fs = FocusSession(
            policy_id=policy_id,
            title=title,
            category="coding",
            session_mode="manual_online",
            status=status,
            started_at=ts,
            ended_at=ts + timedelta(minutes=20) if status in {"completed", "cancelled"} else None,
            total_active_seconds=1200,
        )
        session.add(fs)
        session.flush()
        return fs.id


class TestPolicyReadAndValidation:
    def test_get_policy_returns_active_policy_and_never_writes(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "get_policy.db")
        engine = build_engine(db_url)
        try:
            default_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                idempotency_service.store_cached_response(
                    session,
                    operation="focus_complete",
                    idempotency_key=str(uuid4()),
                    request_hash="b" * 64,
                    response_status=200,
                    response_body="{}",
                    now_utc=t0 - timedelta(days=10),
                )
            snapshot_before = _snapshot_all_tables(engine)
        finally:
            engine.dispose()

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.get("/api/v1/policy", headers={"Host": "127.0.0.1:8000"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["id"] == str(default_id)
            assert body["earn_ratio_numerator"] == 2
            assert body["earn_ratio_denominator"] == 1
            assert body["max_balance_seconds"] == 10800
            assert body["credit_expiry_seconds"] == 172800
            assert body["min_earning_interval_seconds"] == 60
            assert body["is_active"] is True
            assert body["created_at"].endswith("Z")

        verify_engine = build_engine(db_url)
        try:
            assert _snapshot_all_tables(verify_engine) == snapshot_before
        finally:
            verify_engine.dispose()

    def test_get_policy_returns_500_when_missing_or_multiple_active_policies(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "corrupt_policy.db")
        application = main_module.create_app(_make_settings(db_url))

        logged_errors: list[str] = []
        real_error = policy_service.logger.error

        def _capture_error(msg: object, *args: object, **kwargs: object) -> None:
            logged_errors.append(str(msg) % args if args else str(msg))
            real_error(msg, *args, **kwargs)

        monkeypatch.setattr(policy_service.logger, "error", _capture_error)

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            # 0 active policies -> 500 INTERNAL_ERROR
            with immediate_transaction(application.state.db_engine) as session:
                session.execute(text("UPDATE reward_policies SET is_active = 0"))

            resp_missing = client.get("/api/v1/policy", headers={"Host": "127.0.0.1:8000"})
            assert resp_missing.status_code == 500
            assert resp_missing.json()["error"]["code"] == "INTERNAL_ERROR"

            # >1 active policies (simulate corrupted index-dropped state) -> 500 INTERNAL_ERROR
            with immediate_transaction(application.state.db_engine) as session:
                session.execute(text("DROP INDEX uq_reward_policies_single_active;"))
                session.add(RewardPolicy(is_active=True))
                session.add(RewardPolicy(is_active=True))

            resp_multi = client.get("/api/v1/policy", headers={"Host": "127.0.0.1:8000"})
            assert resp_multi.status_code == 500
            assert resp_multi.json()["error"]["code"] == "INTERNAL_ERROR"

        assert len(logged_errors) >= 2

    def test_put_policy_accepts_portable_min_and_int32_max_bounds(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "bounds_ok.db")
        application = main_module.create_app(_make_settings(db_url))

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            max_payload = {
                "earn_ratio_numerator": POSTGRES_INT32_MAX,
                "earn_ratio_denominator": POSTGRES_INT32_MAX,
                "max_balance_seconds": POSTGRES_INT32_MAX,
                "credit_expiry_seconds": POSTGRES_INT32_MAX,
                "min_earning_interval_seconds": POSTGRES_INT32_MAX,
            }
            resp_max = client.put(
                "/api/v1/policy", json=max_payload, headers=_BROWSER_MUTATION_HEADERS
            )
            assert resp_max.status_code == 200
            assert resp_max.json()["max_balance_seconds"] == POSTGRES_INT32_MAX

            min_payload = {
                "earn_ratio_numerator": 1,
                "earn_ratio_denominator": 1,
                "max_balance_seconds": 60,
                "credit_expiry_seconds": 60,
                "min_earning_interval_seconds": 1,
            }
            resp_min = client.put(
                "/api/v1/policy", json=min_payload, headers=_BROWSER_MUTATION_HEADERS
            )
            assert resp_min.status_code == 200
            assert resp_min.json()["max_balance_seconds"] == 60

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"earn_ratio_numerator": 0, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 0, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": 59, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 59, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 0},
            {"earn_ratio_numerator": POSTGRES_INT32_MAX + 1, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": POSTGRES_INT32_MAX + 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": POSTGRES_INT32_MAX + 1, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": POSTGRES_INT32_MAX + 1, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": POSTGRES_INT32_MAX + 1},
            {"earn_ratio_numerator": True, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 1, "earn_ratio_denominator": False, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 2.5, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": "2", "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1},
            {"earn_ratio_numerator": 2, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60},
            {"earn_ratio_numerator": 2, "earn_ratio_denominator": 1, "max_balance_seconds": 60, "credit_expiry_seconds": 60, "min_earning_interval_seconds": 1, "extra_field": 1},
        ],
    )
    def test_put_policy_rejects_out_of_range_booleans_missing_and_extra_fields(
        self, tmp_path: Path, bad_payload: dict[str, object]
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "bounds_bad.db")
        application = main_module.create_app(_make_settings(db_url))

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.put(
                "/api/v1/policy", json=bad_payload, headers=_BROWSER_MUTATION_HEADERS
            )
            assert resp.status_code == 422
            assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    @pytest.mark.parametrize(
        ("field", "bad_value"),
        [
            ("earn_ratio_numerator", True),
            ("earn_ratio_denominator", False),
            ("max_balance_seconds", POSTGRES_INT32_MAX + 1),
            ("credit_expiry_seconds", 59),
            ("min_earning_interval_seconds", 0),
        ],
    )
    def test_update_active_policy_validates_before_opening_transaction(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        field: str,
        bad_value: object,
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "service_pre_tx.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)

            def _forbid_tx(_engine: Engine) -> object:
                raise AssertionError("immediate_transaction must not be entered on invalid inputs.")

            monkeypatch.setattr(policy_service, "immediate_transaction", _forbid_tx)
            kwargs: dict[str, object] = {
                "earn_ratio_numerator": 2,
                "earn_ratio_denominator": 1,
                "max_balance_seconds": 10800,
                "credit_expiry_seconds": 172800,
                "min_earning_interval_seconds": 60,
            }
            kwargs[field] = bad_value
            with pytest.raises(ValidationError) as exc_info:
                policy_service.update_active_policy(engine, **kwargs)  # type: ignore[arg-type]
            assert exc_info.value.status_code == 422
            assert exc_info.value.code == "VALIDATION_ERROR"
        finally:
            engine.dispose()


class TestPolicyVersioningReassignmentAuditAndCapLowering:
    def test_identical_policy_submission_is_zero_write_noop(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "noop.db")
        engine = build_engine(db_url)
        try:
            p_id = policy_service.initialize_default_policy(engine)
            # Paused sessions remain intact across lifespan startup recovery (ADR-008).
            _seed_focus_session(engine, policy_id=p_id, status="paused")
            snapshot_before = _snapshot_all_tables(engine)
        finally:
            engine.dispose()

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.put(
                "/api/v1/policy",
                json={
                    "earn_ratio_numerator": 2,
                    "earn_ratio_denominator": 1,
                    "max_balance_seconds": 10800,
                    "credit_expiry_seconds": 172800,
                    "min_earning_interval_seconds": 60,
                },
                headers=_BROWSER_MUTATION_HEADERS,
            )
            assert resp.status_code == 200
            assert resp.json()["id"] == str(p_id)

        verify_engine = build_engine(db_url)
        try:
            assert _snapshot_all_tables(verify_engine) == snapshot_before
        finally:
            verify_engine.dispose()

    def test_lowering_cap_below_live_balance_preserves_wallet_lots_and_clamps_future_earns(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "cap_lower.db")
        engine = build_engine(db_url)
        try:
            p1_id = policy_service.initialize_default_policy(engine)
            t_live = datetime.now(timezone.utc)
            t_old = t_live - timedelta(days=3)
            fs_done_1 = _seed_focus_session(engine, policy_id=p1_id, status="completed", started_at=t_old)
            fs_done_2 = _seed_focus_session(engine, policy_id=p1_id, status="completed", started_at=t_live - timedelta(minutes=30))

            # Earn 7,200s live lot first, then earn 1,000s at t_old so it remains overdue-but-unmaterialized
            e_live = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_done_2,
                policy_id=p1_id,
                requested_reward_seconds=7200,
                idempotency_key=str(uuid4()),
                now_utc=t_live,
            )
            e_overdue = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_done_1,
                policy_id=p1_id,
                requested_reward_seconds=1000,
                idempotency_key=str(uuid4()),
                now_utc=t_old,
            )

            with create_session_factory(engine)() as ro_session:
                tx_before = wallet_repository.count_transactions(ro_session)
                lot_overdue_before = ro_session.get(CreditLot, e_overdue.credit_lot_id)
                lot_live_before = ro_session.get(CreditLot, e_live.credit_lot_id)
                assert lot_overdue_before is not None and lot_overdue_before.status == "active"
                assert lot_live_before is not None
                live_expires_before = lot_live_before.expires_at
        finally:
            engine.dispose()

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.put(
                "/api/v1/policy",
                json={
                    "earn_ratio_numerator": 2,
                    "earn_ratio_denominator": 1,
                    "max_balance_seconds": 3600,
                    "credit_expiry_seconds": 3600,
                    "min_earning_interval_seconds": 60,
                },
                headers=_BROWSER_MUTATION_HEADERS,
            )
            assert resp.status_code == 200
            p2_id = UUID(resp.json()["id"])

            wallet_resp = client.get("/api/v1/wallet", headers={"Host": "127.0.0.1:8000"})
            assert wallet_resp.status_code == 200
            assert wallet_resp.json()["available_balance_seconds"] == 7200
            assert wallet_resp.json()["max_balance_seconds"] == 3600

        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                # PUT /policy never materialized overdue lots or touched existing lot expiries
                assert wallet_repository.count_transactions(ro_session) == tx_before
                lot_overdue_after = ro_session.get(CreditLot, e_overdue.credit_lot_id)
                lot_live_after = ro_session.get(CreditLot, e_live.credit_lot_id)
                assert lot_overdue_after is not None and lot_overdue_after.status == "active"
                assert lot_live_after is not None
                assert lot_live_after.remaining_seconds == 7200
                assert lot_live_after.expires_at == live_expires_before

            # New earn under P2 clamps to 0 headroom cleanly without destroying existing 7,200s
            fs_new = _seed_focus_session(verify_engine, policy_id=p2_id, status="completed")
            earn_clamped = wallet_service.earn_credits(
                verify_engine,
                focus_session_id=fs_new,
                policy_id=p2_id,
                requested_reward_seconds=500,
                idempotency_key=str(uuid4()),
                now_utc=t_live + timedelta(hours=1),
            )
            assert earn_clamped.credited_seconds == 0
            assert earn_clamped.forfeited_seconds == 500
            assert earn_clamped.available_balance_seconds == 7200
        finally:
            verify_engine.dispose()

    @pytest.mark.parametrize("open_status", ["active", "paused", "needs_review"])
    def test_immediate_reassignment_across_non_terminal_statuses_preserves_terminal_and_wallet(
        self, tmp_path: Path, open_status: str
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, f"reassign_{open_status}.db")
        engine = build_engine(db_url)
        try:
            p1_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)

            fs_completed = _seed_focus_session(engine, policy_id=p1_id, status="completed", started_at=t0 - timedelta(hours=2))
            fs_cancelled = _seed_focus_session(engine, policy_id=p1_id, status="cancelled", started_at=t0 - timedelta(hours=1))
            fs_open = _seed_focus_session(engine, policy_id=p1_id, status=open_status, started_at=t0)

            e_hist = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_completed,
                policy_id=p1_id,
                requested_reward_seconds=600,
                idempotency_key=str(uuid4()),
                now_utc=t0 - timedelta(hours=1, minutes=30),
            )

            p2 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=3,
                earn_ratio_denominator=1,
                max_balance_seconds=5000,
                credit_expiry_seconds=7200,
                min_earning_interval_seconds=30,
                now_utc=t0 + timedelta(minutes=10),
            )

            with create_session_factory(engine)() as ro_session:
                old_p = ro_session.get(RewardPolicy, p1_id)
                new_p = ro_session.get(RewardPolicy, p2.id)
                assert old_p is not None and old_p.is_active is False
                assert old_p.earn_ratio_numerator == 2 and old_p.max_balance_seconds == 10800
                assert new_p is not None and new_p.is_active is True

                open_row = ro_session.get(FocusSession, fs_open)
                comp_row = ro_session.get(FocusSession, fs_completed)
                canc_row = ro_session.get(FocusSession, fs_cancelled)
                assert open_row is not None and open_row.policy_id == p2.id
                assert comp_row is not None and comp_row.policy_id == p1_id
                assert canc_row is not None and canc_row.policy_id == p1_id

                open_audits = policy_repository.list_policy_reassignment_audits(ro_session, fs_open)
                assert len(open_audits) == 1
                assert open_audits[0].sequence_number == 1
                assert open_audits[0].previous_policy_id == p1_id
                assert open_audits[0].new_policy_id == p2.id
                assert open_audits[0].reason == "policy_updated_immediate_application"

                assert policy_repository.list_policy_reassignment_audits(ro_session, fs_completed) == []
                assert policy_repository.list_policy_reassignment_audits(ro_session, fs_cancelled) == []

                lot_hist = ro_session.get(CreditLot, e_hist.credit_lot_id)
                assert lot_hist is not None
                assert lot_hist.expires_at.replace(tzinfo=timezone.utc) == (
                    t0 - timedelta(hours=1, minutes=30) + timedelta(seconds=172800)
                )

            # Stage 3 provenance integration: open session rejects P1 and settles under P2
            with pytest.raises(BadRequestError) as exc_mismatch:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs_open,
                    policy_id=p1_id,
                    requested_reward_seconds=300,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(minutes=20),
                )
            assert exc_mismatch.value.code == "INVALID_REQUEST"

            open_earn = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_open,
                policy_id=p2.id,
                requested_reward_seconds=300,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(minutes=20),
            )
            assert open_earn.credited_seconds == 300
            assert open_earn.expires_at == t0 + timedelta(minutes=20, seconds=7200)
        finally:
            engine.dispose()

    def test_multi_hop_chronological_audit_with_identical_timestamps_and_independent_sessions(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "multi_hop.db")
        engine = build_engine(db_url)
        try:
            p1_id = policy_service.initialize_default_policy(engine)
            fixed_now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)

            fs1 = _seed_focus_session(engine, policy_id=p1_id, status="active", started_at=fixed_now)

            # P1 -> P2 -> P3 -> P4 all with identical timestamps
            p2 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=3,
                earn_ratio_denominator=1,
                max_balance_seconds=10800,
                credit_expiry_seconds=172800,
                min_earning_interval_seconds=60,
                now_utc=fixed_now,
            )
            p3 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=4,
                earn_ratio_denominator=1,
                max_balance_seconds=10800,
                credit_expiry_seconds=172800,
                min_earning_interval_seconds=60,
                now_utc=fixed_now,
            )
            p4 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=5,
                earn_ratio_denominator=1,
                max_balance_seconds=10800,
                credit_expiry_seconds=172800,
                min_earning_interval_seconds=60,
                now_utc=fixed_now,
            )

            # Close fs1 and create a second session fs2; fs2 starts its own sequence at 1
            with immediate_transaction(engine) as session:
                row1 = session.get(FocusSession, fs1)
                assert row1 is not None
                row1.status = "completed"
                row1.ended_at = fixed_now + timedelta(minutes=10)
            fs2 = _seed_focus_session(engine, policy_id=p4.id, status="paused", started_at=fixed_now + timedelta(minutes=15))

            p5 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=6,
                earn_ratio_denominator=1,
                max_balance_seconds=10800,
                credit_expiry_seconds=172800,
                min_earning_interval_seconds=60,
                now_utc=fixed_now + timedelta(minutes=20),
            )

            with create_session_factory(engine)() as ro_session:
                audits_1 = policy_repository.list_policy_reassignment_audits(ro_session, fs1)
                assert [(a.sequence_number, a.previous_policy_id, a.new_policy_id) for a in audits_1] == [
                    (1, p1_id, p2.id),
                    (2, p2.id, p3.id),
                    (3, p3.id, p4.id),
                ]
                audits_2 = policy_repository.list_policy_reassignment_audits(ro_session, fs2)
                assert [(a.sequence_number, a.previous_policy_id, a.new_policy_id) for a in audits_2] == [
                    (1, p4.id, p5.id),
                ]
                # Deleting audited FocusSession is blocked by FK
                with pytest.raises(IntegrityError):
                    with immediate_transaction(engine) as del_session:
                        del_session.execute(
                            text("DELETE FROM focus_sessions WHERE id = :fid"),
                            {"fid": fs1.hex},
                        )
        finally:
            engine.dispose()

    def test_atomic_rollback_on_reassignment_or_audit_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "policy_rollback.db")
        engine = build_engine(db_url)
        try:
            p1_id = policy_service.initialize_default_policy(engine)
            _seed_focus_session(engine, policy_id=p1_id, status="active")
            before = _snapshot_all_tables(engine)

            def _failing_audit(*_args: object, **_kwargs: object) -> FocusSessionPolicyAudit:
                raise RuntimeError("simulated audit failure")

            monkeypatch.setattr(
                policy_repository, "create_policy_reassignment_audit", _failing_audit
            )

            with pytest.raises(RuntimeError, match="simulated audit failure"):
                policy_service.update_active_policy(
                    engine,
                    earn_ratio_numerator=4,
                    earn_ratio_denominator=1,
                    max_balance_seconds=7200,
                    credit_expiry_seconds=86400,
                    min_earning_interval_seconds=30,
                )

            assert _snapshot_all_tables(engine) == before
        finally:
            engine.dispose()


class TestPolicyConcurrencyAndSecurity:
    def test_concurrent_policy_updates_serialize_and_maintain_contiguous_audit_chain(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_policy.db")
        engine = build_engine(db_url)
        try:
            p0_id = policy_service.initialize_default_policy(engine)
            open_fs_id = _seed_focus_session(engine, policy_id=p0_id, status="active")
            closed_fs_id = _seed_focus_session(engine, policy_id=p0_id, status="completed")
        finally:
            engine.dispose()

        barrier = Barrier(4)

        def _worker(idx: int) -> UUID:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                updated = policy_service.update_active_policy(
                    worker_engine,
                    earn_ratio_numerator=2 + idx,
                    earn_ratio_denominator=1,
                    max_balance_seconds=10800 + (idx * 60),
                    credit_expiry_seconds=172800,
                    min_earning_interval_seconds=60,
                )
                return updated.id
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_worker, i) for i in range(1, 5)]
            created_ids = [future.result() for future in futures]

        assert len(set(created_ids)) == 4

        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                active = policy_repository.list_active_policies(ro_session)
                assert len(active) == 1
                winner_id = active[0].id

                open_row = ro_session.get(FocusSession, open_fs_id)
                closed_row = ro_session.get(FocusSession, closed_fs_id)
                assert open_row is not None and open_row.policy_id == winner_id
                assert closed_row is not None and closed_row.policy_id == p0_id

                audits = policy_repository.list_policy_reassignment_audits(ro_session, open_fs_id)
                assert [a.sequence_number for a in audits] == [1, 2, 3, 4]
                assert audits[0].previous_policy_id == p0_id
                for idx in range(1, len(audits)):
                    assert audits[idx].previous_policy_id == audits[idx - 1].new_policy_id
                assert audits[-1].new_policy_id == winner_id
                assert policy_repository.list_policy_reassignment_audits(ro_session, closed_fs_id) == []
        finally:
            verify_engine.dispose()

    def test_concurrent_policy_update_and_wallet_earn_serialize_safely(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_policy_earn.db")
        engine = build_engine(db_url)
        try:
            p0_id = policy_service.initialize_default_policy(engine)
            open_fs_id = _seed_focus_session(engine, policy_id=p0_id, status="active")
        finally:
            engine.dispose()

        barrier = Barrier(2)

        def _policy_worker() -> UUID:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                return policy_service.update_active_policy(
                    worker_engine,
                    earn_ratio_numerator=3,
                    earn_ratio_denominator=1,
                    max_balance_seconds=9000,
                    credit_expiry_seconds=86400,
                    min_earning_interval_seconds=60,
                ).id
            finally:
                worker_engine.dispose()

        def _earn_worker() -> str:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                try:
                    res = wallet_service.earn_credits(
                        worker_engine,
                        focus_session_id=open_fs_id,
                        policy_id=p0_id,
                        requested_reward_seconds=300,
                        idempotency_key=str(uuid4()),
                    )
                    assert res.credited_seconds == 300
                    return "earned_under_p0"
                except BadRequestError as exc:
                    assert exc.code == "INVALID_REQUEST"
                    return "rejected_reassigned_to_p1"
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_policy = pool.submit(_policy_worker)
            f_earn = pool.submit(_earn_worker)
            new_policy_id = f_policy.result()
            earn_outcome = f_earn.result()

        assert earn_outcome in {"earned_under_p0", "rejected_reassigned_to_p1"}
        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                active = policy_repository.list_active_policies(ro_session)
                assert len(active) == 1 and active[0].id == new_policy_id
                tx = wallet_repository.get_transaction_by_focus_session(ro_session, open_fs_id)
                if earn_outcome == "earned_under_p0":
                    assert tx is not None and tx.policy_id == p0_id
                else:
                    assert tx is None
        finally:
            verify_engine.dispose()

    def test_security_middleware_protects_policy_endpoints(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "security_policy.db")
        application = main_module.create_app(_make_settings(db_url))

        valid_body = {
            "earn_ratio_numerator": 3,
            "earn_ratio_denominator": 2,
            "max_balance_seconds": 14400,
            "credit_expiry_seconds": 86400,
            "min_earning_interval_seconds": 120,
        }

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            # Spoofed Host rejected on both GET and PUT
            bad_get = client.get("/api/v1/policy", headers={"Host": "evil.example:8000"})
            assert bad_get.status_code == 403
            assert bad_get.json()["error"]["code"] == "INVALID_HOST"

            bad_put_host = client.put(
                "/api/v1/policy",
                json=valid_body,
                headers={**_BROWSER_MUTATION_HEADERS, "Host": "evil.example:8000"},
            )
            assert bad_put_host.status_code == 403
            assert bad_put_host.json()["error"]["code"] == "INVALID_HOST"

            # Missing X-Tymora-Request rejected
            missing_csrf = client.put(
                "/api/v1/policy",
                json=valid_body,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            assert missing_csrf.status_code == 403
            assert missing_csrf.json()["error"]["code"] == "CSRF_FAILED"

            # Disallowed Origin rejected
            bad_origin = client.put(
                "/api/v1/policy",
                json=valid_body,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://attacker.local:5173",
                    "X-Tymora-Request": "1",
                },
            )
            assert bad_origin.status_code == 403
            assert bad_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

            # Non-browser PUT rejected in v0.1 default mode
            non_browser = client.put(
                "/api/v1/policy",
                json=valid_body,
                headers={"Host": "127.0.0.1:8000", "X-Tymora-Request": "1"},
            )
            assert non_browser.status_code == 403
            assert non_browser.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

            # Unsupported POST with valid browser CSRF headers -> 405; unknown method PROPFIND -> 405 METHOD_NOT_ALLOWED
            bad_post = client.post(
                "/api/v1/policy",
                json=valid_body,
                headers=_BROWSER_MUTATION_HEADERS,
            )
            assert bad_post.status_code == 405

            unknown_method = client.request(
                "PROPFIND",
                "/api/v1/policy",
                headers=_BROWSER_MUTATION_HEADERS,
            )
            assert unknown_method.status_code == 405
            assert unknown_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"

            # Valid browser PUT succeeds
            ok_put = client.put(
                "/api/v1/policy",
                json=valid_body,
                headers=_BROWSER_MUTATION_HEADERS,
            )
            assert ok_put.status_code == 200
            assert ok_put.json()["earn_ratio_numerator"] == 3
            assert ok_put.json()["is_active"] is True
