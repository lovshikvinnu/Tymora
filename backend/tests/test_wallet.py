"""Comprehensive tests for Stage 3 wallet repository, earning, expiry, reconciliation, and read-only APIs."""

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
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError, ValidationError
from app.database.session import build_engine, create_session_factory, immediate_transaction, read_session
import app.main as main_module
from app.models.entertainment import EntertainmentSession
from app.models.focus import FocusSession
from app.models.policy import RewardPolicy
from app.models.wallet import CreditLot, IdempotencyRecord, WalletAllocation, WalletTransaction
from app.repositories import policy_repository, wallet_repository
from app.services import idempotency_service, policy_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _setup_migrated_db(tmp_path: Path, name: str = "wallet.db") -> str:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


def _make_settings(db_url: str) -> Settings:
    return Settings(_env_file=None, env="test", database_url=db_url)


def _seed_focus_session(
    session: Session,
    *,
    policy_id: UUID,
    title: str = "Deep Work",
    category: str = "coding",
    status: str = "completed",
    started_at: datetime | None = None,
) -> FocusSession:
    ts = started_at or datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
    fs = FocusSession(
        policy_id=policy_id,
        title=title,
        category=category,
        session_mode="manual_online",
        status=status,
        started_at=ts,
        ended_at=ts + timedelta(minutes=30) if status in {"completed", "cancelled"} else None,
        total_active_seconds=1800,
    )
    session.add(fs)
    session.flush()
    return fs


def _snapshot_wallet_tables(engine: Engine) -> dict[str, list[tuple[object, ...]]]:
    tables = (
        "wallet_transactions",
        "credit_lots",
        "wallet_allocations",
        "idempotency_records",
        "reward_policies",
    )
    snapshot: dict[str, list[tuple[object, ...]]] = {}
    with engine.connect() as conn:
        for table in tables:
            rows = conn.execute(text(f"SELECT * FROM {table} ORDER BY id ASC")).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
    return snapshot


class TestWalletEarningAndCap:
    def test_successful_earning_creates_transaction_and_credit_lot(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "earn_ok.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            key = str(uuid4()).upper()

            with immediate_transaction(engine) as session:
                fs = _seed_focus_session(session, policy_id=policy_id, started_at=t0 - timedelta(minutes=30))
                fs_id = fs.id

            result = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_id,
                policy_id=policy_id,
                requested_reward_seconds=3600,
                idempotency_key=key,
                description="Focus reward",
                now_utc=t0,
            )

            assert result.focus_session_id == fs_id
            assert result.policy_id == policy_id
            assert result.requested_reward_seconds == 3600
            assert result.credited_seconds == 3600
            assert result.forfeited_seconds == 0
            assert result.transaction_id is not None
            assert result.credit_lot_id is not None
            assert result.idempotency_key == key.lower()
            assert result.available_balance_seconds == 3600
            assert result.created_at == t0
            assert result.expires_at == t0 + timedelta(seconds=172800)
            assert result.replayed is False

            with create_session_factory(engine)() as ro_session:
                tx = wallet_repository.get_transaction_by_focus_session(ro_session, fs_id)
                assert tx is not None
                assert tx.id == result.transaction_id
                assert tx.transaction_type == "earn"
                assert tx.amount_seconds == 3600
                assert tx.policy_id == policy_id
                assert tx.description == "Focus reward"
                assert tx.idempotency_key == key.lower()

                lot = wallet_repository.get_credit_lot_by_earn_transaction(ro_session, tx.id)
                assert lot is not None
                assert lot.id == result.credit_lot_id
                assert lot.initial_seconds == 3600
                assert lot.remaining_seconds == 3600
                assert lot.status == "active"
                assert wallet_repository.sum_ledger_balance(ro_session) == 3600
                assert wallet_repository.sum_available_balance(ro_session, now_utc=t0) == 3600
        finally:
            engine.dispose()

    def test_respects_assigned_policy_provenance_and_clamps_partial_and_full_cap(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "cap_provenance.db")
        engine = build_engine(db_url)
        try:
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                hist_policy = RewardPolicy(
                    max_balance_seconds=1000,
                    credit_expiry_seconds=3600,
                    is_active=False,
                )
                active_policy = RewardPolicy(
                    max_balance_seconds=5000,
                    credit_expiry_seconds=7200,
                    is_active=True,
                )
                session.add_all([hist_policy, active_policy])
                session.flush()
                fs1 = _seed_focus_session(session, policy_id=hist_policy.id)
                fs2 = _seed_focus_session(session, policy_id=hist_policy.id)
                fs3 = _seed_focus_session(session, policy_id=hist_policy.id)
                hist_id, active_id = hist_policy.id, active_policy.id
                fs1_id, fs2_id, fs3_id = fs1.id, fs2.id, fs3.id

            # Policy mismatch rejected before granting
            with pytest.raises(BadRequestError) as exc_mismatch:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs1_id,
                    policy_id=active_id,
                    requested_reward_seconds=500,
                    idempotency_key=str(uuid4()),
                    now_utc=t0,
                )
            assert exc_mismatch.value.status_code == 400
            assert exc_mismatch.value.code == "INVALID_REQUEST"

            # Grant 700 under historical policy (cap 1000, expiry 3600)
            r1 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=hist_id,
                requested_reward_seconds=700,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            assert r1.credited_seconds == 700
            assert r1.forfeited_seconds == 0
            assert r1.expires_at == t0 + timedelta(seconds=3600)

            # Partial cap clamping: headroom is 300, requested 800 -> 300 credited, 500 forfeited
            r2 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=hist_id,
                requested_reward_seconds=800,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=10),
            )
            assert r2.credited_seconds == 300
            assert r2.forfeited_seconds == 500
            assert r2.available_balance_seconds == 1000

            # Full cap: headroom is 0 -> 0 credited, 400 forfeited, no tx or lot created
            r3 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs3_id,
                policy_id=hist_id,
                requested_reward_seconds=400,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=20),
            )
            assert r3.credited_seconds == 0
            assert r3.forfeited_seconds == 400
            assert r3.transaction_id is None
            assert r3.credit_lot_id is None
            assert r3.expires_at is None
            assert r3.available_balance_seconds == 1000

            with create_session_factory(engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session) == 2
                assert wallet_repository.sum_ledger_balance(ro_session) == 1000
        finally:
            engine.dispose()

    def test_zero_requested_reward_materializes_overdue_expiry_without_ledger_inserts(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "zero_earn.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_old = _seed_focus_session(session, policy_id=policy_id)
                fs_zero = _seed_focus_session(session, policy_id=policy_id)
                fs_old_id, fs_zero_id = fs_old.id, fs_zero.id

            wallet_service.earn_credits(
                engine,
                focus_session_id=fs_old_id,
                policy_id=policy_id,
                requested_reward_seconds=600,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )

            t_overdue = t0 + timedelta(seconds=172800)
            zero_res = wallet_service.earn_credits(
                engine,
                focus_session_id=fs_zero_id,
                policy_id=policy_id,
                requested_reward_seconds=0,
                idempotency_key=str(uuid4()),
                now_utc=t_overdue,
            )
            assert zero_res.credited_seconds == 0
            assert zero_res.forfeited_seconds == 0
            assert zero_res.transaction_id is None
            assert zero_res.credit_lot_id is None
            assert zero_res.available_balance_seconds == 0

            with create_session_factory(engine)() as ro_session:
                # Only original earn (+600) and materialized expire (-600) exist; no zero-value row.
                assert wallet_repository.count_transactions(ro_session) == 2
                assert wallet_repository.get_transaction_by_focus_session(ro_session, fs_zero_id) is None
                assert wallet_repository.sum_ledger_balance(ro_session) == 0
        finally:
            engine.dispose()

    @pytest.mark.parametrize("bad_reward", [-1, -500, True, False])
    def test_rejects_negative_and_boolean_reward_amounts(
        self, tmp_path: Path, bad_reward: int | bool
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "bad_reward.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            with immediate_transaction(engine) as session:
                fs = _seed_focus_session(session, policy_id=policy_id)
                fs_id = fs.id

            with pytest.raises(ValidationError) as exc_info:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs_id,
                    policy_id=policy_id,
                    requested_reward_seconds=bad_reward,  # type: ignore[arg-type]
                    idempotency_key=str(uuid4()),
                )
            assert exc_info.value.status_code == 422
            assert exc_info.value.code == "VALIDATION_ERROR"
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        "bad_uuid",
        [
            "not-a-uuid",
            "",
            "   ",
            f" {uuid4()}",
            f"{{{uuid4()}}}",
            f"urn:uuid:{uuid4()}",
            "550e8400-e29b-11d4-a716-446655440000",  # UUID v1 string
            UUID("550e8400-e29b-11d4-a716-446655440000"),  # UUID v1 object
            12345,
            None,
        ],
    )
    def test_rejects_malformed_and_non_v4_focus_session_and_policy_ids_before_db_access(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_uuid: object
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "bad_uuids.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id

            def _forbid_transaction(_engine: Engine) -> object:
                raise AssertionError(
                    "immediate_transaction should not be entered for invalid UUID inputs."
                )

            with monkeypatch.context() as mp:
                mp.setattr(wallet_service, "immediate_transaction", _forbid_transaction)
                with pytest.raises(ValidationError) as exc_fs:
                    wallet_service.earn_credits(
                        engine,
                        focus_session_id=bad_uuid,  # type: ignore[arg-type]
                        policy_id=policy_id,
                        requested_reward_seconds=120,
                        idempotency_key=str(uuid4()),
                    )
                assert exc_fs.value.status_code == 422
                assert exc_fs.value.code == "VALIDATION_ERROR"

                with pytest.raises(ValidationError) as exc_pol:
                    wallet_service.earn_credits(
                        engine,
                        focus_session_id=fs_id,
                        policy_id=bad_uuid,  # type: ignore[arg-type]
                        requested_reward_seconds=120,
                        idempotency_key=str(uuid4()),
                    )
                assert exc_pol.value.status_code == 422
                assert exc_pol.value.code == "VALIDATION_ERROR"
        finally:
            engine.dispose()

    def test_earn_credits_in_tx_validates_ids_before_repository_lookups(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "bad_uuids_in_tx.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id

            def _forbid_repo_lookup(*_args: object, **_kwargs: object) -> None:
                raise AssertionError(
                    "Repository lookup should not execute for invalid UUID inputs."
                )

            with immediate_transaction(engine) as session:
                with monkeypatch.context() as mp:
                    mp.setattr(wallet_repository, "get_focus_session_by_id", _forbid_repo_lookup)
                    mp.setattr(policy_repository, "get_policy_by_id", _forbid_repo_lookup)

                    for bad_id in ("not-a-uuid", "550e8400-e29b-11d4-a716-446655440000"):
                        with pytest.raises(ValidationError) as exc_fs:
                            wallet_service.earn_credits_in_tx(
                                session,
                                focus_session_id=bad_id,
                                policy_id=policy_id,
                                requested_reward_seconds=120,
                                idempotency_key=str(uuid4()),
                            )
                        assert exc_fs.value.status_code == 422
                        assert exc_fs.value.code == "VALIDATION_ERROR"

                        with pytest.raises(ValidationError) as exc_pol:
                            wallet_service.earn_credits_in_tx(
                                session,
                                focus_session_id=fs_id,
                                policy_id=bad_id,
                                requested_reward_seconds=120,
                                idempotency_key=str(uuid4()),
                            )
                        assert exc_pol.value.status_code == 422
                        assert exc_pol.value.code == "VALIDATION_ERROR"
        finally:
            engine.dispose()

    def test_missing_focus_session_or_policy_raises_404(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "missing_records.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            with immediate_transaction(engine) as session:
                fs = _seed_focus_session(session, policy_id=policy_id)
                fs_id = fs.id

            with pytest.raises(NotFoundError) as exc_fs:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=str(uuid4()),
                    policy_id=policy_id,
                    requested_reward_seconds=120,
                    idempotency_key=str(uuid4()),
                )
            assert exc_fs.value.status_code == 404
            assert exc_fs.value.code == "SESSION_NOT_FOUND"

            with pytest.raises(NotFoundError) as exc_pol:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs_id,
                    policy_id=str(uuid4()),
                    requested_reward_seconds=120,
                    idempotency_key=str(uuid4()),
                )
            assert exc_pol.value.status_code == 404
            assert exc_pol.value.code == "POLICY_NOT_FOUND"
        finally:
            engine.dispose()

    def test_earn_atomic_rollback_leaves_no_partial_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "earn_rollback.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_old = _seed_focus_session(session, policy_id=policy_id)
                fs_new = _seed_focus_session(session, policy_id=policy_id)
                fs_old_id, fs_new_id = fs_old.id, fs_new.id

            wallet_service.earn_credits(
                engine,
                focus_session_id=fs_old_id,
                policy_id=policy_id,
                requested_reward_seconds=300,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            before = _snapshot_wallet_tables(engine)

            def _failing_lot(_session: Session, _lot: CreditLot) -> CreditLot:
                raise RuntimeError("simulated lot persistence failure")

            monkeypatch.setattr(wallet_repository, "create_credit_lot", _failing_lot)

            with pytest.raises(RuntimeError, match="simulated lot persistence failure"):
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs_new_id,
                    policy_id=policy_id,
                    requested_reward_seconds=500,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(seconds=172800),
                )

            # Even the overdue expiry materialization inside the failed transaction rolled back cleanly.
            assert _snapshot_wallet_tables(engine) == before
        finally:
            engine.dispose()


class TestPermanentEarningIdempotencyAndConcurrency:
    def test_replay_conflicts_and_survival_after_seven_day_cache_pruning(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "perm_idem.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            key1 = str(uuid4())
            key2 = str(uuid4())

            with immediate_transaction(engine) as session:
                fs1 = _seed_focus_session(session, policy_id=policy_id)
                fs2 = _seed_focus_session(session, policy_id=policy_id)
                fs1_id, fs2_id = fs1.id, fs2.id

            # Grant earning and also store a 7-day cached response to simulate Stage 5 HTTP cache.
            req_hash = idempotency_service.compute_request_hash(
                operation="focus_complete",
                target_resource_id=fs1_id,
                payload={"requested_reward_seconds": 600},
            )
            with immediate_transaction(engine) as session:
                first = wallet_service.earn_credits_in_tx(
                    session,
                    focus_session_id=fs1_id,
                    policy_id=policy_id,
                    requested_reward_seconds=600,
                    idempotency_key=key1,
                    now_utc=t0,
                )
                idempotency_service.store_cached_response(
                    session,
                    operation="focus_complete",
                    idempotency_key=key1,
                    request_hash=req_hash,
                    response_status=200,
                    response_body='{"credited_seconds":600}',
                    now_utc=t0,
                )

            # Prune 7-day idempotency_records cache after retention window expires
            t_after_prune = t0 + timedelta(days=8)
            with immediate_transaction(engine) as session:
                pruned = idempotency_service.prune_expired_records(session, now_utc=t_after_prune)
                assert pruned == 1

            # 1) Same session + same key (uppercase) still replays from permanent ledger
            # Even with a different requested_reward_seconds after cache expiry, replay stays consistent
            # and marks original requested/forfeited values as unknown (None) instead of inventing them.
            replay = wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=300,
                idempotency_key=key1.upper(),
                now_utc=t_after_prune,
            )
            assert replay.replayed is True
            assert replay.transaction_id == first.transaction_id
            assert replay.credit_lot_id == first.credit_lot_id
            assert replay.credited_seconds == 600
            assert replay.requested_reward_seconds is None
            assert replay.forfeited_seconds is None

            # 2) Same key + different focus session -> 409 IDEMPOTENCY_KEY_CONFLICT
            with pytest.raises(ConflictError) as exc_key_conflict:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs2_id,
                    policy_id=policy_id,
                    requested_reward_seconds=600,
                    idempotency_key=key1,
                    now_utc=t_after_prune,
                )
            assert exc_key_conflict.value.status_code == 409
            assert exc_key_conflict.value.code == "IDEMPOTENCY_KEY_CONFLICT"

            # 3) Same focus session + different key -> 409 INVALID_STATE_TRANSITION
            with pytest.raises(ConflictError) as exc_state_conflict:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs1_id,
                    policy_id=policy_id,
                    requested_reward_seconds=600,
                    idempotency_key=key2,
                    now_utc=t_after_prune,
                )
            assert exc_state_conflict.value.status_code == 409
            assert exc_state_conflict.value.code == "INVALID_STATE_TRANSITION"

            with create_session_factory(engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session) == 1
        finally:
            engine.dispose()

    def test_concurrent_duplicate_earn_attempts_create_single_transaction_and_lot(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_dup_earn.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id
        finally:
            engine.dispose()

        shared_key = str(uuid4())
        barrier = Barrier(4)

        def _worker() -> tuple[UUID | None, UUID | None, int, bool]:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                res = wallet_service.earn_credits(
                    worker_engine,
                    focus_session_id=fs_id,
                    policy_id=policy_id,
                    requested_reward_seconds=900,
                    idempotency_key=shared_key,
                    now_utc=t0,
                )
                return (res.transaction_id, res.credit_lot_id, res.credited_seconds, res.replayed)
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_worker) for _ in range(4)]
            outcomes = [future.result() for future in futures]

        assert len({(o[0], o[1], o[2]) for o in outcomes}) == 1
        assert outcomes[0][0] is not None
        assert outcomes[0][1] is not None
        assert outcomes[0][2] == 900
        assert sum(1 for o in outcomes if o[3] is False) == 1
        assert sum(1 for o in outcomes if o[3] is True) == 3

        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session) == 1
                assert len(wallet_repository.list_active_lots(ro_session)) == 1
                assert wallet_repository.sum_ledger_balance(ro_session) == 900
        finally:
            verify_engine.dispose()

    def test_concurrent_same_key_different_focus_sessions_allows_exactly_one(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_key_conflict.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                session_ids = [
                    _seed_focus_session(session, policy_id=policy_id).id for _ in range(4)
                ]
        finally:
            engine.dispose()

        shared_key = str(uuid4())
        barrier = Barrier(4)

        def _worker(target_session_id: UUID) -> str:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                try:
                    wallet_service.earn_credits(
                        worker_engine,
                        focus_session_id=target_session_id,
                        policy_id=policy_id,
                        requested_reward_seconds=500,
                        idempotency_key=shared_key,
                        now_utc=t0,
                    )
                    return "success"
                except ConflictError as exc:
                    assert exc.code == "IDEMPOTENCY_KEY_CONFLICT"
                    return exc.code
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_worker, sid) for sid in session_ids]
            outcomes = [future.result() for future in futures]

        assert outcomes.count("success") == 1
        assert outcomes.count("IDEMPOTENCY_KEY_CONFLICT") == 3

        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session) == 1
                assert wallet_repository.sum_ledger_balance(ro_session) == 500
        finally:
            verify_engine.dispose()

    def test_selective_integrity_error_translation_and_unrelated_propagation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "selective_integrity.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id
                fs3_id = _seed_focus_session(session, policy_id=policy_id).id

            def _raise_focus_unique(_session: Session, _tx: WalletTransaction) -> WalletTransaction:
                raise IntegrityError(
                    "INSERT INTO wallet_transactions ...",
                    {},
                    Exception("UNIQUE constraint failed: wallet_transactions.focus_session_id"),
                )

            monkeypatch.setattr(wallet_repository, "create_transaction", _raise_focus_unique)
            with pytest.raises(ConflictError) as exc_focus:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs1_id,
                    policy_id=policy_id,
                    requested_reward_seconds=300,
                    idempotency_key=str(uuid4()),
                    now_utc=t0,
                )
            assert exc_focus.value.code == "INVALID_STATE_TRANSITION"

            def _raise_idem_unique(_session: Session, _tx: WalletTransaction) -> WalletTransaction:
                raise IntegrityError(
                    "INSERT INTO wallet_transactions ...",
                    {},
                    Exception(
                        "UNIQUE constraint failed: wallet_transactions.transaction_type, wallet_transactions.idempotency_key"
                    ),
                )

            monkeypatch.setattr(wallet_repository, "create_transaction", _raise_idem_unique)
            with pytest.raises(ConflictError) as exc_idem:
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs2_id,
                    policy_id=policy_id,
                    requested_reward_seconds=300,
                    idempotency_key=str(uuid4()),
                    now_utc=t0,
                )
            assert exc_idem.value.code == "IDEMPOTENCY_KEY_CONFLICT"

            # Unrelated FK / CHECK IntegrityError MUST propagate untouched and roll back.
            def _raise_unrelated_fk(_session: Session, _tx: WalletTransaction) -> WalletTransaction:
                raise IntegrityError(
                    "INSERT INTO wallet_transactions ...",
                    {},
                    Exception("FOREIGN KEY constraint failed"),
                )

            monkeypatch.setattr(wallet_repository, "create_transaction", _raise_unrelated_fk)
            with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
                wallet_service.earn_credits(
                    engine,
                    focus_session_id=fs3_id,
                    policy_id=policy_id,
                    requested_reward_seconds=300,
                    idempotency_key=str(uuid4()),
                    now_utc=t0,
                )

            with create_session_factory(engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session) == 0
        finally:
            engine.dispose()


class TestExpiryMaterializationAndReconciliation:
    def test_expiry_boundaries_before_exact_and_after(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "expiry_bounds.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id

            res1 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=400,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            lot1_expiry = t0 + timedelta(seconds=172800)

            res2 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=policy_id,
                requested_reward_seconds=500,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=10),
            )
            lot2_expiry = t0 + timedelta(seconds=172810)

            # 1 second before lot1 expiry: nothing expires
            with immediate_transaction(engine) as session:
                m_before = wallet_service.materialize_expired_lots(
                    session, now_utc=lot1_expiry - timedelta(seconds=1)
                )
            assert m_before.expired_lot_count == 0
            assert m_before.expired_seconds == 0

            # Exact lot1 expiry boundary: lot1 expires, lot2 remains active
            mat_time_1 = lot1_expiry
            with immediate_transaction(engine) as session:
                m_exact = wallet_service.materialize_expired_lots(session, now_utc=mat_time_1)
            assert m_exact.expired_lot_count == 1
            assert m_exact.expired_seconds == 400
            assert len(m_exact.expire_transaction_ids) == 1

            # 1 second after lot2 expiry: lot2 expires with distinct timestamps
            mat_time_2 = lot2_expiry + timedelta(seconds=1)
            with immediate_transaction(engine) as session:
                m_after = wallet_service.materialize_expired_lots(session, now_utc=mat_time_2)
            assert m_after.expired_lot_count == 1
            assert m_after.expired_seconds == 500

            with create_session_factory(engine)() as ro_session:
                lot1 = ro_session.get(CreditLot, res1.credit_lot_id)
                lot2 = ro_session.get(CreditLot, res2.credit_lot_id)
                assert lot1 is not None and lot1.status == "expired" and lot1.remaining_seconds == 0
                assert lot2 is not None and lot2.status == "expired" and lot2.remaining_seconds == 0

                exp_tx_2 = ro_session.get(WalletTransaction, m_after.expire_transaction_ids[0])
                assert exp_tx_2 is not None
                assert exp_tx_2.transaction_type == "expire"
                assert exp_tx_2.amount_seconds == -500
                # Transaction created_at == original lot expiry; allocation created_at == actual materialization time
                assert exp_tx_2.created_at.replace(tzinfo=timezone.utc) == lot2_expiry

                allocs_2 = wallet_repository.list_allocations_by_transaction(ro_session, exp_tx_2.id)
                assert len(allocs_2) == 1
                assert allocs_2[0].credit_lot_id == lot2.id
                assert allocs_2[0].seconds_deducted == 500
                assert allocs_2[0].created_at.replace(tzinfo=timezone.utc) == mat_time_2
        finally:
            engine.dispose()

    def test_partially_consumed_and_zero_remaining_lots_and_repeated_materialization(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "partial_and_zero_lots.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)

            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id
                ent_partial = EntertainmentSession(
                    activity_label="Video",
                    status="completed",
                    started_at=t0 + timedelta(hours=1),
                    ended_at=t0 + timedelta(hours=1, minutes=5),
                    total_active_seconds=350,
                    credits_deducted_seconds=350,
                    overdraft_seconds=0,
                )
                ent_full = EntertainmentSession(
                    activity_label="Music",
                    status="completed",
                    started_at=t0 + timedelta(hours=2),
                    ended_at=t0 + timedelta(hours=2, minutes=10),
                    total_active_seconds=500,
                    credits_deducted_seconds=500,
                    overdraft_seconds=0,
                )
                session.add_all([ent_partial, ent_full])
                session.flush()
                ent_partial_id, ent_full_id = ent_partial.id, ent_full.id

            # Earn two lots: 600s and 500s
            lot1_res = wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=600,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            lot2_res = wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=policy_id,
                requested_reward_seconds=500,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=5),
            )

            # Simulate prior spend consuming 350 from lot1 (leaving 250) and 500 from lot2 (leaving 0, still active)
            with immediate_transaction(engine) as session:
                spend_tx_1 = WalletTransaction(
                    entertainment_session_id=ent_partial_id,
                    transaction_type="spend",
                    amount_seconds=-350,
                    created_at=t0 + timedelta(hours=1, minutes=5),
                )
                spend_tx_2 = WalletTransaction(
                    entertainment_session_id=ent_full_id,
                    transaction_type="spend",
                    amount_seconds=-500,
                    created_at=t0 + timedelta(hours=2, minutes=10),
                )
                session.add_all([spend_tx_1, spend_tx_2])
                session.flush()

                lot1 = session.get(CreditLot, lot1_res.credit_lot_id)
                lot2 = session.get(CreditLot, lot2_res.credit_lot_id)
                assert lot1 is not None and lot2 is not None
                lot1.remaining_seconds = 250
                lot2.remaining_seconds = 0
                session.add_all(
                    [
                        WalletAllocation(
                            transaction_id=spend_tx_1.id,
                            credit_lot_id=lot1.id,
                            seconds_deducted=350,
                            created_at=t0 + timedelta(hours=1, minutes=5),
                        ),
                        WalletAllocation(
                            transaction_id=spend_tx_2.id,
                            credit_lot_id=lot2.id,
                            seconds_deducted=500,
                            created_at=t0 + timedelta(hours=2, minutes=10),
                        ),
                    ]
                )

            t_materialize = t0 + timedelta(seconds=172800 + 60)

            # Reconciliation BEFORE materialization:
            # ledger = (600 + 500) - (350 + 500) = 250; available = 0 -> difference == overdue remaining (250)
            with create_session_factory(engine)() as ro_session:
                ledger_before = wallet_repository.sum_ledger_balance(ro_session)
                avail_before = wallet_repository.sum_available_balance(
                    ro_session, now_utc=t_materialize
                )
                assert ledger_before - avail_before == 250
                assert ledger_before == wallet_repository.sum_all_lot_remaining_seconds(ro_session)

            with immediate_transaction(engine) as session:
                mat_res = wallet_service.materialize_expired_lots(session, now_utc=t_materialize)

            assert mat_res.expired_lot_count == 2
            assert mat_res.expired_seconds == 250
            assert len(mat_res.expire_transaction_ids) == 1

            # Repeated materialization creates zero duplicates
            with immediate_transaction(engine) as session:
                mat_repeat = wallet_service.materialize_expired_lots(
                    session, now_utc=t_materialize + timedelta(hours=1)
                )
            assert mat_repeat.expired_lot_count == 0
            assert mat_repeat.expired_seconds == 0
            assert mat_repeat.expire_transaction_ids == ()

            with create_session_factory(engine)() as ro_session:
                lot1 = ro_session.get(CreditLot, lot1_res.credit_lot_id)
                lot2 = ro_session.get(CreditLot, lot2_res.credit_lot_id)
                assert lot1 is not None and lot1.status == "expired" and lot1.remaining_seconds == 0
                assert lot1.initial_seconds == 600
                assert lot2 is not None and lot2.status == "expired" and lot2.remaining_seconds == 0

                # Zero-remaining lot2 got NO expire allocation
                lot2_allocs = wallet_repository.list_allocations_by_lot(ro_session, lot2.id)
                assert len(lot2_allocs) == 1  # only the spend allocation

                # Reconciliation AFTER materialization: difference == 0 and ledger == sum(all lots remaining)
                ledger_after = wallet_repository.sum_ledger_balance(ro_session)
                avail_after = wallet_repository.sum_available_balance(
                    ro_session, now_utc=t_materialize
                )
                assert ledger_after == 0
                assert avail_after == 0
                assert ledger_after - avail_after == 0
                assert ledger_after == wallet_repository.sum_all_lot_remaining_seconds(ro_session)
        finally:
            engine.dispose()

    def test_concurrent_materialization_creates_no_duplicate_expiry_entries(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_expiry.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs_id,
                policy_id=policy_id,
                requested_reward_seconds=750,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
        finally:
            engine.dispose()

        t_exp = t0 + timedelta(seconds=172800 + 30)
        barrier = Barrier(4)

        def _worker() -> tuple[int, int]:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                with immediate_transaction(worker_engine) as session:
                    res = wallet_service.materialize_expired_lots(session, now_utc=t_exp)
                    return (res.expired_lot_count, res.expired_seconds)
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_worker) for _ in range(4)]
            outcomes = [future.result() for future in futures]

        assert outcomes.count((1, 750)) == 1
        assert outcomes.count((0, 0)) == 3

        verify_engine = build_engine(db_url)
        try:
            with create_session_factory(verify_engine)() as ro_session:
                assert wallet_repository.count_transactions(ro_session, transaction_type="expire") == 1
                assert wallet_repository.sum_ledger_balance(ro_session) == 0
        finally:
            verify_engine.dispose()

    def test_materialization_atomic_rollback_and_expiry_frees_cap_headroom(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "expiry_rollback_and_cap.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id
                fs3_id = _seed_focus_session(session, policy_id=policy_id).id

            # Fill wallet to full 10,800s cap across two lots (3,600s at t0, 7,200s at t0 + 1h)
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=3600,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=policy_id,
                requested_reward_seconds=7200,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(hours=1),
            )

            # Simulate failure mid-materialization after marking first lot
            before_rollback = _snapshot_wallet_tables(engine)
            real_mark = wallet_repository.mark_lot_expired
            calls = {"n": 0}

            def _fail_on_call(session: Session, lot: CreditLot, *, updated_at: datetime) -> CreditLot:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("mid-materialization failure")
                return real_mark(session, lot, updated_at=updated_at)

            with monkeypatch.context() as mp:
                mp.setattr(wallet_repository, "mark_lot_expired", _fail_on_call)
                with pytest.raises(RuntimeError, match="mid-materialization failure"):
                    with immediate_transaction(engine) as session:
                        wallet_service.materialize_expired_lots(
                            session, now_utc=t0 + timedelta(hours=49, seconds=1)
                        )
            assert _snapshot_wallet_tables(engine) == before_rollback

            # Now at t0 + 48h (lot1 expired, lot2 still has 1h remaining), earn_credits frees 3,600s headroom first!
            t_earn_3 = t0 + timedelta(seconds=172800)
            res3 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs3_id,
                policy_id=policy_id,
                requested_reward_seconds=4000,
                idempotency_key=str(uuid4()),
                now_utc=t_earn_3,
            )
            assert res3.credited_seconds == 3600
            assert res3.forfeited_seconds == 400
            assert res3.available_balance_seconds == 10800

            with create_session_factory(engine)() as ro_session:
                assert wallet_repository.sum_ledger_balance(ro_session) == 10800
                assert wallet_repository.sum_available_balance(ro_session, now_utc=t_earn_3) == 10800
                assert wallet_repository.sum_all_lot_remaining_seconds(ro_session) == 10800
        finally:
            engine.dispose()


class TestReadOnlyWalletAPIs:
    def test_get_wallet_excludes_overdue_lots_sorts_deterministically_and_never_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "api_wallet.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id
                fs3_id = _seed_focus_session(session, policy_id=policy_id).id
                fs4_id = _seed_focus_session(session, policy_id=policy_id).id

            # Lot A: expires at t0 + 48h (will be overdue at t_check)
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=300,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )
            # Lot B: expires at t0 + 48h + 2h (valid at t_check)
            lot_b = wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=policy_id,
                requested_reward_seconds=400,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(hours=2),
            )
            # Lot C: expires at t0 + 48h + 1h (earlier expiry than Lot B -> should come first!)
            lot_c = wallet_service.earn_credits(
                engine,
                focus_session_id=fs3_id,
                policy_id=policy_id,
                requested_reward_seconds=250,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(hours=1),
            )
            # Lot D: expires at t0 + 48h (exact boundary at t_check -> excluded!)
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs4_id,
                policy_id=policy_id,
                requested_reward_seconds=150,
                idempotency_key=str(uuid4()),
                now_utc=t0,
            )

            # Insert an expired 7-day IdempotencyRecord to verify GET never prunes it
            t_check = t0 + timedelta(seconds=172800)  # exactly 48h after t0
            with immediate_transaction(engine) as session:
                idempotency_service.store_cached_response(
                    session,
                    operation="focus_complete",
                    idempotency_key=str(uuid4()),
                    request_hash="a" * 64,
                    response_status=200,
                    response_body="{}",
                    now_utc=t0 - timedelta(days=10),
                )

            snapshot_before = _snapshot_wallet_tables(engine)
        finally:
            engine.dispose()

        monkeypatch.setattr(wallet_service, "utc_now", lambda: t_check)
        application = main_module.create_app(_make_settings(db_url))

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.get("/api/v1/wallet", headers={"Host": "127.0.0.1:8000"})
            assert resp.status_code == 200
            body = resp.json()

            assert body["available_balance_seconds"] == 650
            assert body["reserved_balance_seconds"] == 0
            assert body["max_balance_seconds"] == 10800
            assert body["as_of"] == "2026-12-21T08:00:00Z"
            assert "expiring_soon_seconds" not in body

            lots = body["active_lots"]
            assert len(lots) == 2
            expected_lot_keys = {
                "id",
                "earn_transaction_id",
                "initial_seconds",
                "remaining_seconds",
                "reserved_seconds",
                "spendable_seconds",
                "expires_at",
                "created_at",
            }
            for lot in lots:
                assert "status" not in lot
                assert set(lot.keys()) == expected_lot_keys
                assert lot["reserved_seconds"] == 0
                assert lot["spendable_seconds"] == lot["remaining_seconds"]
            # Lot C expires at 09:00Z before Lot B at 10:00Z
            assert lots[0]["id"] == str(lot_c.credit_lot_id)
            assert lots[0]["remaining_seconds"] == 250
            assert lots[0]["expires_at"] == "2026-12-21T09:00:00Z"
            assert lots[1]["id"] == str(lot_b.credit_lot_id)
            assert lots[1]["remaining_seconds"] == 400
            assert lots[1]["expires_at"] == "2026-12-21T10:00:00Z"

            # Also call transactions endpoint before verifying zero writes
            tx_resp = client.get(
                "/api/v1/wallet/transactions", headers={"Host": "127.0.0.1:8000"}
            )
            assert tx_resp.status_code == 200

        verify_engine = build_engine(db_url)
        try:
            assert _snapshot_wallet_tables(verify_engine) == snapshot_before
            # Reconciliation check: overdue active lots (300 + 150 = 450) account for exact difference
            with create_session_factory(verify_engine)() as ro_session:
                ledger = wallet_repository.sum_ledger_balance(ro_session)
                avail = wallet_repository.sum_available_balance(ro_session, now_utc=t_check)
                assert ledger == 1100
                assert avail == 650
                assert ledger - avail == 450
        finally:
            verify_engine.dispose()

    def test_transactions_pagination_filtering_ordering_and_no_idempotency_key_leak(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "api_txs.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
            same_ts = t0 + timedelta(minutes=10)
            secret_keys: list[str] = []

            with immediate_transaction(engine) as session:
                fs1_id = _seed_focus_session(session, policy_id=policy_id).id
                fs2_id = _seed_focus_session(session, policy_id=policy_id).id
                fs3_id = _seed_focus_session(session, policy_id=policy_id).id

            # Earn 1 at t0
            k1 = str(uuid4())
            secret_keys.append(k1)
            wallet_service.earn_credits(
                engine,
                focus_session_id=fs1_id,
                policy_id=policy_id,
                requested_reward_seconds=200,
                idempotency_key=k1,
                now_utc=t0,
            )
            # Earn 2 and Earn 3 at identical timestamp same_ts (tie-breaker: id DESC)
            k2 = str(uuid4())
            k3 = str(uuid4())
            secret_keys.extend([k2, k3])
            e2 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs2_id,
                policy_id=policy_id,
                requested_reward_seconds=300,
                idempotency_key=k2,
                now_utc=same_ts,
            )
            e3 = wallet_service.earn_credits(
                engine,
                focus_session_id=fs3_id,
                policy_id=policy_id,
                requested_reward_seconds=400,
                idempotency_key=k3,
                now_utc=same_ts,
            )

            # Materialize expiry of lot1 (expire tx created_at = t0 + 48h, newest)
            with immediate_transaction(engine) as session:
                mat = wallet_service.materialize_expired_lots(
                    session, now_utc=t0 + timedelta(hours=48, minutes=1)
                )
                assert mat.expired_lot_count == 1

            snapshot_before = _snapshot_wallet_tables(engine)
        finally:
            engine.dispose()

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            # Default pagination (limit=20, offset=0)
            all_resp = client.get("/api/v1/wallet/transactions", headers={"Host": "127.0.0.1:8000"})
            assert all_resp.status_code == 200
            all_body = all_resp.json()
            assert all_body["total"] == 4
            assert all_body["limit"] == 20
            assert all_body["offset"] == 0
            items = all_body["items"]
            assert len(items) == 4

            # Newest first: expire tx (t0+48h), then e2/e3 ordered by id DESC (hex), then e1 (t0)
            assert items[0]["transaction_type"] == "expire"
            assert items[0]["amount_seconds"] == -200
            tie_expected = sorted([str(e2.transaction_id), str(e3.transaction_id)], key=lambda s: UUID(s).hex, reverse=True)
            assert [items[1]["id"], items[2]["id"]] == tie_expected
            assert items[3]["amount_seconds"] == 200

            # Never expose idempotency_key
            raw_text = all_resp.text
            for item in items:
                assert "idempotency_key" not in item
            for key in secret_keys:
                assert key not in raw_text

            # Filtering & pagination (earn, expire, spend)
            earn_page = client.get(
                "/api/v1/wallet/transactions?transaction_type=earn&limit=2&offset=1",
                headers={"Host": "127.0.0.1:8000"},
            )
            assert earn_page.status_code == 200
            earn_body = earn_page.json()
            assert earn_body["total"] == 3
            assert earn_body["limit"] == 2
            assert earn_body["offset"] == 1
            assert len(earn_body["items"]) == 2
            assert all(row["transaction_type"] == "earn" for row in earn_body["items"])

            expire_page = client.get(
                "/api/v1/wallet/transactions?transaction_type=expire",
                headers={"Host": "127.0.0.1:8000"},
            )
            assert expire_page.status_code == 200
            assert expire_page.json()["total"] == 1
            assert expire_page.json()["items"][0]["transaction_type"] == "expire"

            spend_page = client.get(
                "/api/v1/wallet/transactions?transaction_type=spend",
                headers={"Host": "127.0.0.1:8000"},
            )
            assert spend_page.status_code == 200
            assert spend_page.json()["total"] == 0
            assert spend_page.json()["items"] == []

            # Invalid filter & bounds -> 422 VALIDATION_ERROR
            for bad_query in (
                "?transaction_type=bonus",
                "?limit=0",
                "?limit=101",
                "?offset=-1",
            ):
                bad_resp = client.get(
                    f"/api/v1/wallet/transactions{bad_query}",
                    headers={"Host": "127.0.0.1:8000"},
                )
                assert bad_resp.status_code == 422
                assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"

        verify_engine = build_engine(db_url)
        try:
            assert _snapshot_wallet_tables(verify_engine) == snapshot_before
        finally:
            verify_engine.dispose()

    def test_missing_active_policy_returns_500_internal_error_and_logs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "missing_active_policy.db")
        application = main_module.create_app(_make_settings(db_url))

        logged_errors: list[str] = []
        real_error = wallet_service.logger.error

        def _capture_error(msg: object, *args: object, **kwargs: object) -> None:
            logged_errors.append(str(msg) % args if args else str(msg))
            real_error(msg, *args, **kwargs)

        monkeypatch.setattr(wallet_service.logger, "error", _capture_error)

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            # Remove active flag directly in DB after startup to simulate integrity corruption
            with immediate_transaction(application.state.db_engine) as session:
                session.execute(text("UPDATE reward_policies SET is_active = 0"))

            resp = client.get("/api/v1/wallet", headers={"Host": "127.0.0.1:8000"})

            assert resp.status_code == 500
            assert resp.json()["error"]["code"] == "INTERNAL_ERROR"
            assert any("active reward policy" in msg.lower() for msg in logged_errors)

    def test_security_middleware_protects_wallet_routes(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "security_wallet.db")
        application = main_module.create_app(_make_settings(db_url))

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            # Spoofed Host rejected with 403 INVALID_HOST
            bad_host = client.get("/api/v1/wallet", headers={"Host": "evil.example:8000"})
            assert bad_host.status_code == 403
            assert bad_host.json()["error"]["code"] == "INVALID_HOST"

            bad_host_tx = client.get(
                "/api/v1/wallet/transactions", headers={"Host": "evil.example:8000"}
            )
            assert bad_host_tx.status_code == 403
            assert bad_host_tx.json()["error"]["code"] == "INVALID_HOST"

            # Allowed CORS origin gets header; disallowed origin does not
            ok_cors = client.get(
                "/api/v1/wallet",
                headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:5173"},
            )
            assert ok_cors.status_code == 200
            assert ok_cors.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

            denied_cors = client.get(
                "/api/v1/wallet",
                headers={"Host": "127.0.0.1:8000", "Origin": "http://attacker.local:9999"},
            )
            assert denied_cors.status_code == 200
            assert "access-control-allow-origin" not in denied_cors.headers

            # Non-safe POST without CSRF headers is rejected by security middleware (403) before 405
            unauth_post = client.post(
                "/api/v1/wallet",
                headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:5173"},
            )
            assert unauth_post.status_code == 403
            assert unauth_post.json()["error"]["code"] == "CSRF_FAILED"
