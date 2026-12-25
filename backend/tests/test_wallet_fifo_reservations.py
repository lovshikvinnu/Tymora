"""Tests for Milestone 3 Stage 3.1 wallet FIFO spending, reservations, and cap invariants."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine, select, text

from app import main as main_module
from app.core.config import Settings
from app.core.exceptions import ConflictError, ValidationError
from app.database.session import build_engine, create_session_factory, immediate_transaction
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
)
from app.models.focus import FocusSession
from app.models.wallet import (
    CreditLot,
    CreditLotReservation,
    WalletAllocation,
    WalletTransaction,
)
from app.repositories import wallet_repository
from app.services import policy_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _setup_migrated_db(tmp_path: Path, filename: str = "fifo_wallet.db") -> str:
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
        cors_allowed_origins=(),
    )


def _seed_focus_session(session, *, policy_id: UUID, reward_seconds: int = 600) -> FocusSession:
    fs = FocusSession(
        policy_id=policy_id,
        title="Deep Work",
        category="engineering",
        session_mode="manual_online",
        status="completed",
        total_active_seconds=max(60, reward_seconds // 2),
        reward_seconds_granted=reward_seconds,
    )
    session.add(fs)
    session.flush()
    return fs


def _seed_entertainment_session(
    session, *, label: str = "Video Stream", status: str = "completed"
) -> EntertainmentSession:
    ent = EntertainmentSession(
        activity_label=label,
        status=status,
        total_active_seconds=0,
        credits_deducted_seconds=0,
        overdraft_seconds=0,
    )
    session.add(ent)
    session.flush()
    return ent


def _snapshot_all_wallet_and_lease_tables(engine: Engine) -> dict[str, list[tuple]]:
    tables = (
        "wallet_transactions",
        "credit_lots",
        "wallet_allocations",
        "entertainment_session_leases",
        "credit_lot_reservations",
        "entertainment_lease_reports",
        "idempotency_records",
    )
    with engine.connect() as conn:
        return {
            table: [
                tuple(row)
                for row in conn.execute(text(f"SELECT * FROM {table} ORDER BY rowid")).fetchall()
            ]
            for table in tables
        }


class TestFIFOSpendingAndDeterministicTieBreaking:
    def test_multi_lot_fifo_partial_consumption_and_depletion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path)
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1 = _seed_focus_session(session, policy_id=policy_id).id
                fs2 = _seed_focus_session(session, policy_id=policy_id).id
                fs3 = _seed_focus_session(session, policy_id=policy_id).id
                ent_id = _seed_entertainment_session(session).id

            # Lot A (later expiry: t0 + 49h) vs Lot B (earlier expiry: t0 + 48h) vs Lot C (t0 + 50h)
            lot_a = wallet_service.earn_credits(
                engine, fs1, policy_id, 50, str(uuid4()), now_utc=t0 + timedelta(hours=1)
            )
            lot_b = wallet_service.earn_credits(
                engine, fs2, policy_id, 12, str(uuid4()), now_utc=t0
            )
            lot_c = wallet_service.earn_credits(
                engine, fs3, policy_id, 40, str(uuid4()), now_utc=t0 + timedelta(hours=2)
            )

            reserve_t = t0 + timedelta(hours=3)
            monkeypatch.setattr(wallet_service, "utc_now", lambda: reserve_t)
            res_result = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=25,
                idempotency_key=str(uuid4()),
            )
            assert res_result.authorized_seconds == 25
            assert [s.credit_lot_id for s in res_result.reservations] == [
                lot_b.credit_lot_id,
                lot_a.credit_lot_id,
            ]
            assert [s.reserved_seconds for s in res_result.reservations] == [12, 13]
            assert res_result.available_balance_seconds == 77
            assert res_result.reserved_balance_seconds == 25

            settle_t = reserve_t + timedelta(seconds=20)
            settlement = wallet_service.settle_lease_reservation(
                engine,
                lease_id=res_result.lease_id,
                reported_active_seconds=20,
                idempotency_key=str(uuid4()),
                now_utc=settle_t,
            )
            assert settlement.settlement_outcome == "settled_spend"
            assert settlement.reported_active_seconds == 20
            assert settlement.released_seconds == 5
            assert settlement.transaction_id is not None
            assert settlement.available_balance_seconds == 82
            assert settlement.reserved_balance_seconds == 0

            with create_session_factory(engine)() as ro:
                db_lot_b = ro.get(CreditLot, lot_b.credit_lot_id)
                db_lot_a = ro.get(CreditLot, lot_a.credit_lot_id)
                db_lot_c = ro.get(CreditLot, lot_c.credit_lot_id)
                assert db_lot_b.remaining_seconds == 0
                assert db_lot_b.status == "depleted"
                assert db_lot_a.remaining_seconds == 42  # 50 - 8 consumed
                assert db_lot_a.status == "active"
                assert db_lot_c.remaining_seconds == 40
                assert db_lot_c.status == "active"

                allocs = list(
                    ro.execute(
                        select(WalletAllocation)
                        .where(WalletAllocation.transaction_id == settlement.transaction_id)
                        .order_by(WalletAllocation.seconds_deducted.desc())
                    ).scalars()
                )
                assert len(allocs) == 2
                assert allocs[0].credit_lot_id == lot_b.credit_lot_id
                assert allocs[0].seconds_deducted == 12
                assert allocs[1].credit_lot_id == lot_a.credit_lot_id
                assert allocs[1].seconds_deducted == 8

                res_rows = wallet_repository.list_reservations_for_lease(ro, res_result.lease_id)
                assert len(res_rows) == 2
                by_lot = {r.credit_lot_id: r for r in res_rows}
                assert by_lot[lot_b.credit_lot_id].status == "consumed"
                assert by_lot[lot_b.credit_lot_id].consumed_seconds == 12
                assert by_lot[lot_b.credit_lot_id].released_seconds == 0
                assert by_lot[lot_a.credit_lot_id].status == "partially_consumed"
                assert by_lot[lot_a.credit_lot_id].consumed_seconds == 8
                assert by_lot[lot_a.credit_lot_id].released_seconds == 5

                reconcile = wallet_service.reconcile_wallet_state(ro, now_utc=settle_t)
                assert reconcile.ledger_balance_seconds == 82
                assert reconcile.spendable_unexpired_seconds == 82
                assert reconcile.active_reserved_seconds == 0
                assert reconcile.overdue_unreserved_seconds == 0
        finally:
            engine.dispose()

    def test_deterministic_fifo_tie_breaking_by_created_at_and_uuid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "tiebreak.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
            shared_expiry = t0 + timedelta(hours=48)
            earlier_created = t0
            same_created = t0 + timedelta(minutes=5)

            low_lot_id = UUID("11111111-1111-4111-8111-111111111111")
            high_lot_id = UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
            earliest_lot_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")

            with immediate_transaction(engine) as session:
                ent_id = _seed_entertainment_session(session).id
                for lot_uuid, created in (
                    (high_lot_id, same_created),
                    (earliest_lot_id, earlier_created),
                    (low_lot_id, same_created),
                ):
                    fs = _seed_focus_session(session, policy_id=policy_id)
                    tx = WalletTransaction(
                        focus_session_id=fs.id,
                        policy_id=policy_id,
                        transaction_type="earn",
                        amount_seconds=10,
                        idempotency_key=str(uuid4()),
                        created_at=created,
                    )
                    session.add(tx)
                    session.flush()
                    session.add(
                        CreditLot(
                            id=lot_uuid,
                            earn_transaction_id=tx.id,
                            initial_seconds=10,
                            remaining_seconds=10,
                            expires_at=shared_expiry,
                            status="active",
                            created_at=created,
                            updated_at=created,
                        )
                    )

            monkeypatch.setattr(wallet_service, "utc_now", lambda: t0 + timedelta(hours=1))
            res = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=25,
                idempotency_key=str(uuid4()),
            )
            # Same expires_at: earliest created_at comes first, then UUID ASC (low_lot_id before high_lot_id)
            assert [s.credit_lot_id for s in res.reservations] == [
                earliest_lot_id,
                low_lot_id,
                high_lot_id,
            ]
            assert [s.reserved_seconds for s in res.reservations] == [10, 10, 5]
        finally:
            engine.dispose()

    def test_exact_expiry_boundary_and_lease_crossing_lot_expiry_rejected_without_clamping(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "expiry_bounds.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id
                ent_id = _seed_entertainment_session(session).id

            earned = wallet_service.earn_credits(
                engine, fs_id, policy_id, 100, str(uuid4()), now_utc=t0
            )
            lot_expiry = earned.expires_at
            assert lot_expiry == t0 + timedelta(hours=48)

            # Request 30s at 20s before lot expiry: MUST BE REJECTED, never silently clamped to 20s.
            t_twenty_left = lot_expiry - timedelta(seconds=20)
            monkeypatch.setattr(wallet_service, "utc_now", lambda: t_twenty_left)
            with pytest.raises(ConflictError) as exc_info:
                wallet_service.reserve_credits_for_lease(
                    engine,
                    entertainment_session_id=ent_id,
                    sequence_number=1,
                    requested_seconds=30,
                    idempotency_key=str(uuid4()),
                )
            assert exc_info.value.code == "INSUFFICIENT_CREDITS"

            with create_session_factory(engine)() as ro:
                assert ro.execute(select(EntertainmentSessionLease)).scalars().all() == []
                assert ro.execute(select(CreditLotReservation)).scalars().all() == []

            # Shorter duration (20s) fits exact boundary (lease.expires_at == lot_expiry) and succeeds.
            ok_res = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=20,
                idempotency_key=str(uuid4()),
            )
            assert ok_res.authorized_seconds == 20
            assert ok_res.expires_at == lot_expiry

            # Exact lot expiry boundary (now == expires_at): cannot reserve against expired lot.
            with immediate_transaction(engine) as session:
                ent2_id = _seed_entertainment_session(session).id
            monkeypatch.setattr(wallet_service, "utc_now", lambda: lot_expiry)
            with pytest.raises(ConflictError) as exc_exact:
                wallet_service.reserve_credits_for_lease(
                    engine,
                    entertainment_session_id=ent2_id,
                    sequence_number=1,
                    requested_seconds=10,
                    idempotency_key=str(uuid4()),
                )
            assert exc_exact.value.code == "INSUFFICIENT_CREDITS"
        finally:
            engine.dispose()

    def test_expired_lot_cannot_be_reserved_via_backdated_timestamp_and_uses_single_trusted_clock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "trusted_clock.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1 = _seed_focus_session(session, policy_id=policy_id).id
                fs2 = _seed_focus_session(session, policy_id=policy_id).id
                ent1 = _seed_entertainment_session(session, label="BackdateAttempt").id
                ent2 = _seed_entertainment_session(session, label="SingleClockAttempt").id

            # Earn Lot 1 (100s, expires t0 + 48h)
            lot1 = wallet_service.earn_credits(
                engine, fs1, policy_id, 100, str(uuid4()), now_utc=t0
            )
            assert lot1.expires_at is not None

            # Real server clock advances past lot1 expiry: caller cannot supply historical issued_at.
            after_expiry = lot1.expires_at + timedelta(minutes=5)
            monkeypatch.setattr(wallet_service, "utc_now", lambda: after_expiry)

            with pytest.raises(TypeError):
                wallet_service.reserve_credits_for_lease(  # type: ignore[call-arg]
                    engine,
                    entertainment_session_id=ent1,
                    sequence_number=1,
                    requested_seconds=30,
                    idempotency_key=str(uuid4()),
                    issued_at=t0 + timedelta(hours=1),
                )

            with pytest.raises(TypeError):
                with immediate_transaction(engine) as session:
                    wallet_service.reserve_credits_for_lease_in_tx(  # type: ignore[call-arg]
                        session,
                        entertainment_session_id=ent1,
                        sequence_number=1,
                        requested_seconds=30,
                        idempotency_key=str(uuid4()),
                        issued_at=t0 + timedelta(hours=1),
                    )

            # At real server time (after_expiry), reserving fails cleanly with INSUFFICIENT_CREDITS.
            with pytest.raises(ConflictError) as exc_expired:
                wallet_service.reserve_credits_for_lease(
                    engine,
                    entertainment_session_id=ent1,
                    sequence_number=1,
                    requested_seconds=30,
                    idempotency_key=str(uuid4()),
                )
            assert exc_expired.value.code == "INSUFFICIENT_CREDITS"

            with create_session_factory(engine)() as ro:
                assert ro.execute(select(EntertainmentSessionLease)).scalars().all() == []
                assert ro.execute(select(CreditLotReservation)).scalars().all() == []

            # Earn Lot 2 at after_expiry + 10s, then prove single utc_now() read is reused identically
            # across expiry materialization, eligibility check, lease creation, and reservation row.
            base_clock = after_expiry + timedelta(seconds=10)
            wallet_service.earn_credits(
                engine, fs2, policy_id, 60, str(uuid4()), now_utc=base_clock
            )
            clock_calls = 0

            def _ticking_clock() -> datetime:
                nonlocal clock_calls
                ts = base_clock + timedelta(seconds=5 + clock_calls * 100)
                clock_calls += 1
                return ts

            monkeypatch.setattr(wallet_service, "utc_now", _ticking_clock)
            res = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent2,
                sequence_number=1,
                requested_seconds=20,
                idempotency_key=str(uuid4()),
            )
            assert clock_calls == 1
            expected_ts = base_clock + timedelta(seconds=5)
            assert res.issued_at == expected_ts
            assert res.expires_at == expected_ts + timedelta(seconds=20)
            with create_session_factory(engine)() as ro:
                db_lease = ro.get(EntertainmentSessionLease, res.lease_id)
                db_res = ro.get(CreditLotReservation, res.reservations[0].reservation_id)
                assert db_lease is not None and db_res is not None
                assert db_lease.issued_at.replace(tzinfo=timezone.utc) == expected_ts
                assert db_lease.expires_at.replace(tzinfo=timezone.utc) == expected_ts + timedelta(seconds=20)
                assert db_res.created_at.replace(tzinfo=timezone.utc) == expected_ts
        finally:
            engine.dispose()


class TestReservationsConcurrencyAndIdempotency:
    def test_reservation_exclusivity_concurrency_and_multi_lease_spend_per_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_res.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id
                ent_ids = [_seed_entertainment_session(session, label=f"S{i}").id for i in range(4)]

            wallet_service.earn_credits(engine, fs_id, policy_id, 40, str(uuid4()), now_utc=t0)

            monkeypatch.setattr(wallet_service, "utc_now", lambda: t0 + timedelta(seconds=10))
            barrier = threading.Barrier(4)
            results: list[tuple[str, object]] = []
            lock = threading.Lock()

            def _worker(ent_id: UUID) -> None:
                barrier.wait()
                try:
                    res = wallet_service.reserve_credits_for_lease(
                        engine,
                        entertainment_session_id=ent_id,
                        sequence_number=1,
                        requested_seconds=30,
                        idempotency_key=str(uuid4()),
                    )
                    with lock:
                        results.append(("ok", res))
                except ConflictError as exc:
                    with lock:
                        results.append(("err", exc.code))

            threads = [threading.Thread(target=_worker, args=(eid,)) for eid in ent_ids]
            for th in threads:
                th.start()
            for th in threads:
                th.join()

            ok_items = [r[1] for r in results if r[0] == "ok"]
            err_items = [r[1] for r in results if r[0] == "err"]
            assert len(ok_items) == 1
            assert err_items == ["INSUFFICIENT_CREDITS"] * 3

            winner: wallet_service.LeaseReservationResult = ok_items[0]  # type: ignore[assignment]
            settle_key = str(uuid4())
            settle_barrier = threading.Barrier(4)
            settle_results: list[wallet_service.LeaseSettlementResult] = []

            def _settle_worker() -> None:
                settle_barrier.wait()
                res = wallet_service.settle_lease_reservation(
                    engine,
                    lease_id=winner.lease_id,
                    reported_active_seconds=25,
                    idempotency_key=settle_key,
                    now_utc=t0 + timedelta(seconds=40),
                )
                with lock:
                    settle_results.append(res)

            s_threads = [threading.Thread(target=_settle_worker) for _ in range(4)]
            for th in s_threads:
                th.start()
            for th in s_threads:
                th.join()

            assert len(settle_results) == 4
            assert len([r for r in settle_results if not r.replayed]) == 1
            assert len([r for r in settle_results if r.replayed]) == 3
            assert len({r.transaction_id for r in settle_results}) == 1
            assert {r.available_balance_seconds for r in settle_results} == {15}

            # Same entertainment session can now obtain lease #2 and produce a 2nd spend transaction.
            monkeypatch.setattr(wallet_service, "utc_now", lambda: t0 + timedelta(seconds=41))
            lease2 = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=winner.entertainment_session_id,
                sequence_number=2,
                requested_seconds=15,
                idempotency_key=str(uuid4()),
            )
            settle2 = wallet_service.settle_lease_reservation(
                engine,
                lease_id=lease2.lease_id,
                reported_active_seconds=10,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=51),
            )
            assert settle2.transaction_id != settle_results[0].transaction_id
            with create_session_factory(engine)() as ro:
                spends = list(
                    ro.execute(
                        select(WalletTransaction).where(
                            WalletTransaction.entertainment_session_id == winner.entertainment_session_id
                        )
                    ).scalars()
                )
                assert len(spends) == 2
                assert sum(tx.amount_seconds for tx in spends) == -35
        finally:
            engine.dispose()

    def test_reservation_and_zero_use_settlement_idempotency_conflicts_and_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "idem_zero.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs_id = _seed_focus_session(session, policy_id=policy_id).id
                ent_id = _seed_entertainment_session(session).id

            wallet_service.earn_credits(engine, fs_id, policy_id, 100, str(uuid4()), now_utc=t0)

            monkeypatch.setattr(wallet_service, "utc_now", lambda: t0)
            res_key = str(uuid4())
            first_res = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=30,
                idempotency_key=res_key,
            )
            assert first_res.replayed is False

            # Replay exact reservation returns existing lease without creating duplicates.
            replay_res = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=30,
                idempotency_key=res_key,
            )
            assert replay_res.replayed is True
            assert replay_res.lease_id == first_res.lease_id

            # Same idempotency key with different requested_seconds raises ConflictError.
            with pytest.raises(ConflictError) as res_conflict:
                wallet_service.reserve_credits_for_lease(
                    engine,
                    entertainment_session_id=ent_id,
                    sequence_number=1,
                    requested_seconds=20,
                    idempotency_key=res_key,
                )
            assert res_conflict.value.code == "IDEMPOTENCY_KEY_CONFLICT"

            # Reported > authorized fails validation without mutating reservation.
            with pytest.raises(ValidationError):
                wallet_service.settle_lease_reservation(
                    engine,
                    lease_id=first_res.lease_id,
                    reported_active_seconds=31,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(seconds=31),
                )

            # Atomic rollback leaves state unchanged.
            snap_before = _snapshot_all_wallet_and_lease_tables(engine)
            with pytest.raises(RuntimeError, match="forced"):
                with immediate_transaction(engine) as session:
                    wallet_service.settle_lease_reservation_in_tx(
                        session,
                        lease_id=first_res.lease_id,
                        reported_active_seconds=0,
                        idempotency_key=str(uuid4()),
                        now_utc=t0 + timedelta(seconds=5),
                    )
                    raise RuntimeError("forced")
            assert _snapshot_all_wallet_and_lease_tables(engine) == snap_before

            # Zero-use durable settlement: no spend tx/allocation, creates EntertainmentLeaseReport.
            zero_key = str(uuid4())
            zero_settle = wallet_service.settle_lease_reservation(
                engine,
                lease_id=first_res.lease_id,
                reported_active_seconds=0,
                idempotency_key=zero_key,
                now_utc=t0 + timedelta(seconds=10),
            )
            assert zero_settle.settlement_outcome == "settled_zero"
            assert zero_settle.transaction_id is None
            assert zero_settle.released_seconds == 30
            assert zero_settle.available_balance_seconds == 100
            assert zero_settle.reserved_balance_seconds == 0

            with create_session_factory(engine)() as ro:
                spends = list(
                    ro.execute(
                        select(WalletTransaction).where(
                            WalletTransaction.transaction_type == "spend"
                        )
                    ).scalars()
                )
                assert spends == []
                assert list(ro.execute(select(WalletAllocation)).scalars()) == []
                report = ro.get(EntertainmentLeaseReport, zero_settle.report_id)
                assert report is not None
                assert report.settlement_outcome == "settled_zero"
                assert report.reported_active_seconds == 0
                assert report.wallet_transaction_id is None

            # Delete 7-day idempotency cache (if any) and replay zero-use report.
            with immediate_transaction(engine) as session:
                session.execute(text("DELETE FROM idempotency_records"))

            replay_zero = wallet_service.settle_lease_reservation(
                engine,
                lease_id=first_res.lease_id,
                reported_active_seconds=0,
                idempotency_key=zero_key,
                now_utc=t0 + timedelta(days=30),
            )
            assert replay_zero.replayed is True
            assert replay_zero.report_id == zero_settle.report_id
            assert replay_zero.settlement_outcome == "settled_zero"
            assert replay_zero.transaction_id is None

            # Reusing zero-use key with nonzero usage conflicts; new key on settled lease conflicts.
            with pytest.raises(ConflictError) as key_conflict:
                wallet_service.settle_lease_reservation(
                    engine,
                    lease_id=first_res.lease_id,
                    reported_active_seconds=10,
                    idempotency_key=zero_key,
                    now_utc=t0 + timedelta(seconds=20),
                )
            assert key_conflict.value.code == "IDEMPOTENCY_KEY_CONFLICT"

            with pytest.raises(ConflictError) as state_conflict:
                wallet_service.settle_lease_reservation(
                    engine,
                    lease_id=first_res.lease_id,
                    reported_active_seconds=0,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(seconds=20),
                )
            assert state_conflict.value.code == "INVALID_STATE_TRANSITION"
        finally:
            engine.dispose()


class TestOverdueReservationsAndWalletCapHeadroom:
    def _seed_overdue_partial_reservation(
        self,
        engine: Engine,
        monkeypatch: pytest.MonkeyPatch,
        *,
        initial_seconds: int = 100,
        reserved_seconds: int = 30,
    ) -> tuple[UUID, UUID, UUID, datetime, datetime]:
        policy_id = policy_service.initialize_default_policy(engine)
        t0 = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
        with immediate_transaction(engine) as session:
            fs_id = _seed_focus_session(session, policy_id=policy_id).id
            ent_id = _seed_entertainment_session(session).id

        earned = wallet_service.earn_credits(
            engine, fs_id, policy_id, initial_seconds, str(uuid4()), now_utc=t0
        )
        lot_expiry = earned.expires_at
        assert lot_expiry is not None
        monkeypatch.setattr(wallet_service, "utc_now", lambda: lot_expiry - timedelta(seconds=35))
        res = wallet_service.reserve_credits_for_lease(
            engine,
            entertainment_session_id=ent_id,
            sequence_number=1,
            requested_seconds=reserved_seconds,
            idempotency_key=str(uuid4()),
        )
        overdue_now = lot_expiry + timedelta(seconds=10)
        return res.lease_id, earned.credit_lot_id, ent_id, lot_expiry, overdue_now

    @pytest.mark.parametrize(
        ("reported_seconds", "expected_spend", "expected_release", "expected_expire"),
        [
            (0, 0, 30, 100),
            (20, 20, 10, 80),
            (30, 30, 0, 70),
        ],
    )
    def test_overdue_partially_reserved_lot_cases_1_to_3(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reported_seconds: int,
        expected_spend: int,
        expected_release: int,
        expected_expire: int,
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, f"overdue_{reported_seconds}.db")
        engine = build_engine(db_url)
        try:
            lease_id, lot_id, _, _, overdue_now = self._seed_overdue_partial_reservation(
                engine, monkeypatch
            )

            # Before settlement: 30s active_reserved, 70s overdue_unreserved, 0s spendable.
            # Direct materialization must not expire the unsettled lot while reservation is active.
            with immediate_transaction(engine) as session:
                pre_mat = wallet_service.materialize_expired_lots(session, now_utc=overdue_now)
                assert pre_mat.expired_seconds == 0
                pre_rec = wallet_service.reconcile_wallet_state(session, now_utc=overdue_now)
                assert pre_rec.spendable_unexpired_seconds == 0
                assert pre_rec.active_reserved_seconds == 30
                assert pre_rec.overdue_unreserved_seconds == 70
                assert pre_rec.total_lot_remaining_seconds == 100
                assert pre_rec.ledger_balance_seconds == 100

            settlement = wallet_service.settle_lease_reservation(
                engine,
                lease_id=lease_id,
                reported_active_seconds=reported_seconds,
                idempotency_key=str(uuid4()),
                now_utc=overdue_now,
            )
            assert settlement.reported_active_seconds == expected_spend
            assert settlement.released_seconds == expected_release
            assert settlement.available_balance_seconds == 0
            assert settlement.reserved_balance_seconds == 0

            with create_session_factory(engine)() as ro:
                lot = ro.get(CreditLot, lot_id)
                assert lot is not None
                assert lot.status == "expired"
                assert lot.remaining_seconds == 0

                expire_txs = list(
                    ro.execute(
                        select(WalletTransaction).where(
                            WalletTransaction.transaction_type == "expire"
                        )
                    ).scalars()
                )
                assert len(expire_txs) == 1
                assert expire_txs[0].amount_seconds == -expected_expire

                # Reservation history row is retained (never deleted).
                res_rows = wallet_repository.list_reservations_for_lease(ro, lease_id)
                assert len(res_rows) == 1
                assert res_rows[0].consumed_seconds == expected_spend
                assert res_rows[0].released_seconds == expected_release

                post_rec = wallet_service.reconcile_wallet_state(ro, now_utc=overdue_now)
                assert post_rec.ledger_balance_seconds == 0
                assert post_rec.spendable_unexpired_seconds == 0
                assert post_rec.active_reserved_seconds == 0
                assert post_rec.overdue_unreserved_seconds == 0
                assert post_rec.total_lot_remaining_seconds == 0
        finally:
            engine.dispose()

    def test_case_4_unsettled_missing_fails_closed_until_late_valid_report(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "missing_late.db")
        engine = build_engine(db_url)
        try:
            lease_id, lot_id, ent_id, _, overdue_now = self._seed_overdue_partial_reservation(
                engine, monkeypatch
            )

            missing_lease = wallet_service.mark_lease_unsettled_missing(
                engine, lease_id=lease_id, now_utc=overdue_now
            )
            assert missing_lease.status == "unsettled_missing"

            # New reservation for the session fails closed while lease is unsettled_missing.
            monkeypatch.setattr(wallet_service, "utc_now", lambda: overdue_now)
            with pytest.raises(ConflictError) as exc_info:
                wallet_service.reserve_credits_for_lease(
                    engine,
                    entertainment_session_id=ent_id,
                    sequence_number=2,
                    requested_seconds=10,
                    idempotency_key=str(uuid4()),
                )
            assert exc_info.value.code == "LEASE_UNRECONCILED"

            # Reservation remains unreleased and overdue lot un-expired.
            with create_session_factory(engine)() as ro:
                rec = wallet_service.reconcile_wallet_state(ro, now_utc=overdue_now)
                assert rec.active_reserved_seconds == 30
                assert rec.overdue_unreserved_seconds == 70
                assert ro.get(CreditLot, lot_id).status == "active"

            # Late valid report settles unsettled_missing -> settled and materializes remaining 80s expiry.
            late_t = overdue_now + timedelta(minutes=2)
            settled = wallet_service.settle_lease_reservation(
                engine,
                lease_id=lease_id,
                reported_active_seconds=20,
                idempotency_key=str(uuid4()),
                now_utc=late_t,
            )
            assert settled.settlement_outcome == "settled_spend"
            assert settled.released_seconds == 10
            assert settled.reserved_balance_seconds == 0

            with create_session_factory(engine)() as ro:
                assert ro.get(EntertainmentSessionLease, lease_id).status == "settled"
                assert ro.get(CreditLot, lot_id).status == "expired"
                assert wallet_service.reconcile_wallet_state(ro, now_utc=late_t).ledger_balance_seconds == 0
        finally:
            engine.dispose()

    def test_cap_headroom_uses_s_plus_a_plus_o_unreserved_and_blocks_artificial_headroom(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "cap_headroom.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs1 = _seed_focus_session(session, policy_id=policy_id).id
                fs2 = _seed_focus_session(session, policy_id=policy_id).id
                fs3 = _seed_focus_session(session, policy_id=policy_id).id
                fs4 = _seed_focus_session(session, policy_id=policy_id).id
                ent_id = _seed_entertainment_session(session).id

            # Fill exact 10,800s cap: Lot B (100s, expires earlier) + Lot A (10,700s, expires +2h).
            lot_b = wallet_service.earn_credits(
                engine, fs1, policy_id, 100, str(uuid4()), now_utc=t0
            )
            wallet_service.earn_credits(
                engine, fs2, policy_id, 10700, str(uuid4()), now_utc=t0 + timedelta(hours=2)
            )

            # Reserve 30s from earliest-expiring Lot B, then let Lot B go overdue (30s reserved, 70s overdue_unreserved).
            lot_b_expiry = lot_b.expires_at
            assert lot_b_expiry is not None
            monkeypatch.setattr(wallet_service, "utc_now", lambda: lot_b_expiry - timedelta(seconds=35))
            lease = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent_id,
                sequence_number=1,
                requested_seconds=30,
                idempotency_key=str(uuid4()),
            )
            overdue_now = lot_b_expiry + timedelta(seconds=10)

            # Transition to unsettled_missing too and confirm NO artificial headroom is created.
            wallet_service.mark_lease_unsettled_missing(
                engine, lease_id=lease.lease_id, now_utc=overdue_now
            )

            attempt1 = wallet_service.earn_credits(
                engine,
                fs3,
                policy_id,
                requested_reward_seconds=100,
                idempotency_key=str(uuid4()),
                now_utc=overdue_now,
            )
            assert attempt1.credited_seconds == 0
            assert attempt1.forfeited_seconds == 100
            with create_session_factory(engine)() as ro:
                rec = wallet_service.reconcile_wallet_state(ro, now_utc=overdue_now)
                assert rec.spendable_unexpired_seconds == 10700
                assert rec.active_reserved_seconds == 30
                assert rec.overdue_unreserved_seconds == 70
                assert rec.ledger_balance_seconds == 10800  # S + A + O_unreserved == cap

            # Settle the late report for 20s -> releases 10s and materializes 80s expiry on Lot B.
            settle_t = overdue_now + timedelta(seconds=30)
            wallet_service.settle_lease_reservation(
                engine,
                lease_id=lease.lease_id,
                reported_active_seconds=20,
                idempotency_key=str(uuid4()),
                now_utc=settle_t,
            )

            # Now S=10,700, A=0, O_unreserved=0 -> 100s headroom is legitimately available, never exceeding 10,800s.
            attempt2 = wallet_service.earn_credits(
                engine,
                fs4,
                policy_id,
                requested_reward_seconds=250,
                idempotency_key=str(uuid4()),
                now_utc=settle_t + timedelta(seconds=1),
            )
            assert attempt2.credited_seconds == 100
            assert attempt2.forfeited_seconds == 150
            with create_session_factory(engine)() as ro:
                final_rec = wallet_service.reconcile_wallet_state(
                    ro, now_utc=settle_t + timedelta(seconds=1)
                )
                assert final_rec.ledger_balance_seconds == 10800
                assert final_rec.spendable_unexpired_seconds == 10800
                assert final_rec.active_reserved_seconds == 0
                assert final_rec.overdue_unreserved_seconds == 0
        finally:
            engine.dispose()

    def test_get_wallet_api_exposes_reserved_and_spendable_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import json
        import secrets
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from app.core.crypto import create_key_revocation_list, create_signing_certificate
        from app.models.enforcement import EnforcementDevice
        from app.models.entertainment import EntertainmentSession, EntertainmentSessionLease
        from app.services.device_service import EMPTY_TARGETS_SHA256

        db_url = _setup_migrated_db(tmp_path, "api_reserved.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 20, 8, 0, 0, tzinfo=timezone.utc)
            dev1_id, dev2_id = uuid4(), uuid4()
            with immediate_transaction(engine) as session:
                for dev_id, name in ((dev1_id, "Dev1"), (dev2_id, "Dev2")):
                    session.add(
                        EnforcementDevice(
                            id=dev_id,
                            display_name=name,
                            status="active",
                            credential_ciphertext=b"cipher",
                            credential_key_id="master-v1",
                            credential_version=1,
                            target_version=0,
                            target_hash=EMPTY_TARGETS_SHA256,
                            created_at=t0,
                        )
                    )
                session.flush()
                fs1 = _seed_focus_session(session, policy_id=policy_id).id
                fs2 = _seed_focus_session(session, policy_id=policy_id).id
                ent1 = _seed_entertainment_session(session, label="OverdueLease").id
                ent2 = _seed_entertainment_session(session, label="ActiveLease").id
                session.get(EntertainmentSession, ent1).device_id = dev1_id  # type: ignore[union-attr]
                session.get(EntertainmentSession, ent2).device_id = dev2_id  # type: ignore[union-attr]
                session.flush()

            # Lot 1 (100s, expires t0+48h) -> overdue at t_check, 15s active reserved.
            lot1 = wallet_service.earn_credits(
                engine, fs1, policy_id, 100, str(uuid4()), now_utc=t0
            )
            # Lot 2 (200s, expires t0+50h) -> unexpired at t_check, 25s active reserved.
            lot2 = wallet_service.earn_credits(
                engine, fs2, policy_id, 200, str(uuid4()), now_utc=t0 + timedelta(hours=2)
            )
            monkeypatch.setattr(wallet_service, "utc_now", lambda: lot1.expires_at - timedelta(seconds=20))
            res1 = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent1,
                sequence_number=1,
                requested_seconds=15,
                idempotency_key=str(uuid4()),
            )
            t_check = lot1.expires_at + timedelta(seconds=10)
            monkeypatch.setattr(wallet_service, "utc_now", lambda: t_check)
            res2 = wallet_service.reserve_credits_for_lease(
                engine,
                entertainment_session_id=ent2,
                sequence_number=1,
                requested_seconds=25,
                idempotency_key=str(uuid4()),
            )
            # Populate valid Stage 3.3 lease contract metadata so strict startup scan passes.
            with immediate_transaction(engine) as session:
                for lease_id, dev_id in ((res1.lease_id, dev1_id), (res2.lease_id, dev2_id)):
                    lease_row = session.get(EntertainmentSessionLease, lease_id)
                    assert lease_row is not None
                    lease_row.device_id = dev_id
                    lease_row.target_snapshot_hash = EMPTY_TARGETS_SHA256
                    lease_row.signing_key_id = "signing-v1"
                    lease_row.contract_version = 1
                session.flush()
            snapshot_before = _snapshot_all_wallet_and_lease_tables(engine)
        finally:
            engine.dispose()

        master_key = secrets.token_bytes(32)
        root_priv = Ed25519PrivateKey.generate()
        online_priv = Ed25519PrivateKey.generate()
        hmac_path = tmp_path / "hmac.key"
        hmac_path.write_bytes(master_key)
        sign_path = tmp_path / "sign.pem"
        sign_path.write_bytes(
            online_priv.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        root_path = tmp_path / "root_pub.pem"
        root_path.write_bytes(
            root_priv.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        cert_now = datetime.now(timezone.utc).replace(microsecond=0)
        cert, cert_sig = create_signing_certificate(
            root_private_key=root_priv,
            kid="signing-v1",
            online_public_key=online_priv.public_key(),
            not_before=cert_now - timedelta(hours=1),
            not_after=cert_now + timedelta(days=30),
        )
        cert_path = tmp_path / "cert.json"
        cert_path.write_text(
            json.dumps({"certificate": cert, "root_signature": cert_sig}),
            encoding="utf-8",
        )
        rev_list, rev_sig = create_key_revocation_list(
            root_private_key=root_priv,
            list_version=1,
            issued_at=cert_now - timedelta(hours=1),
            expires_at=cert_now + timedelta(days=30),
            revoked_kids=[],
        )
        rev_path = tmp_path / "revocation.json"
        rev_path.write_text(
            json.dumps({"revocation_list": rev_list, "root_signature": rev_sig}),
            encoding="utf-8",
        )
        settings = Settings(
            _env_file=None,
            env="test",
            database_url=db_url,
            hmac_master_key_id="master-v1",
            hmac_master_key_file=str(hmac_path),
            signing_key_id="signing-v1",
            signing_private_key_file=str(sign_path),
            signing_certificate_file=str(cert_path),
            root_public_key_file=str(root_path),
            key_revocation_list_file=str(rev_path),
        )

        monkeypatch.setattr(wallet_service, "utc_now", lambda: t_check)
        application = main_module.create_app(settings)
        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            resp = client.get("/api/v1/wallet", headers={"Host": "127.0.0.1:8000"})
            assert resp.status_code == 200
            body = resp.json()

            assert body["available_balance_seconds"] == 175
            assert body["reserved_balance_seconds"] == 40  # 15s overdue + 25s unexpired
            assert "overdue_unmaterialized_seconds" not in body
            assert len(body["active_lots"]) == 1
            lot_json = body["active_lots"][0]
            assert lot_json["id"] == str(lot2.credit_lot_id)
            assert lot_json["remaining_seconds"] == 200
            assert lot_json["reserved_seconds"] == 25
            assert lot_json["spendable_seconds"] == 175

        verify_engine = build_engine(db_url)
        try:
            assert _snapshot_all_wallet_and_lease_tables(verify_engine) == snapshot_before
            with create_session_factory(verify_engine)() as ro:
                rec = wallet_service.reconcile_wallet_state(ro, now_utc=t_check)
                assert rec.spendable_unexpired_seconds == 175
                assert rec.active_reserved_seconds == 40
                assert rec.overdue_unreserved_seconds == 85
                assert rec.ledger_balance_seconds == 300
        finally:
            verify_engine.dispose()
