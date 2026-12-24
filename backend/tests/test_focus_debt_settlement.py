"""Tests for Milestone 3 Stage 3.2 T4: FIFO debt repayment and atomic focus settlement."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text

from app.core.config import Settings
from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import ConflictError, InternalError, ValidationError
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.database.session import build_engine, create_session_factory, immediate_transaction
import app.main as main_module
from app.models import (
    CreditLot,
    DebtLot,
    DebtRepaymentAllocation,
    EntertainmentSession,
    FocusRewardSettlement,
    FocusSession,
    FocusSessionReviewAudit,
    FocusSessionSegment,
    WalletTransaction,
)
from app.repositories import debt_repository
from app.services import (
    debt_service,
    entertainment_policy_service,
    focus_service,
    policy_service,
    wallet_service,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _setup_migrated_db(tmp_path: Path, filename: str = "t4_focus_debt.db") -> str:
    db_path = tmp_path / filename
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


def _bootstrap_policies(db_url: str) -> tuple[UUID, UUID]:
    engine = build_engine(db_url)
    try:
        rp_id = policy_service.initialize_default_policy(engine)
        ep_id = entertainment_policy_service.initialize_default_entertainment_policy(engine)
        return rp_id, ep_id
    finally:
        engine.dispose()


def _create_debt_lots_via_extensions(
    engine,
    monkeypatch: pytest.MonkeyPatch,
    *,
    lot_specs: list[tuple[int, datetime]],
) -> list[UUID]:
    """Create real DebtLots through quote -> confirm -> lease -> settled report."""
    first_ts = lot_specs[0][1]
    monkeypatch.setattr(debt_service, "utc_now", lambda: first_ts)

    with immediate_transaction(engine) as s:
        ent = EntertainmentSession(
            activity_label="YouTube",
            status="active",
            started_at=first_ts,
            total_active_seconds=0,
            credits_deducted_seconds=0,
            overdraft_seconds=0,
        )
        s.add(ent)
        s.flush()
        es_id = ent.id

    total_needed = sum(amount for amount, _ in lot_specs)
    created_lot_ids: list[UUID] = []
    seq = 1
    remaining_to_authorize = total_needed
    current_auth_id: UUID | None = None
    current_auth_remaining = 0

    for amount, ts in lot_specs:
        monkeypatch.setattr(debt_service, "utc_now", lambda t=ts: t)
        if current_auth_id is None or current_auth_remaining < amount:
            if current_auth_id is not None and current_auth_remaining > 0:
                debt_service.release_extension_authorization(
                    engine, authorization_id=current_auth_id
                )
            auth_amount = min(900, max(amount, remaining_to_authorize))
            q = debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=auth_amount,
                idempotency_key=str(uuid4()),
            )
            auth = debt_service.confirm_extension_request(
                engine,
                request_id=q.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
            current_auth_id = auth.authorization_id
            current_auth_remaining = auth.approved_seconds

        # Issue leases in <=30s chunks (policy max_lease_seconds=30)
        rem = amount
        while rem > 0:
            chunk = min(30, rem)
            lease = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=current_auth_id,
                sequence_number=seq,
                requested_seconds=chunk,
                idempotency_key=str(uuid4()),
            )
            seq += 1
            settled = debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease.lease_id,
                reported_active_seconds=chunk,
                idempotency_key=str(uuid4()),
            )
            assert settled.debt_lot_id is not None
            created_lot_ids.append(settled.debt_lot_id)
            current_auth_remaining -= chunk
            remaining_to_authorize -= chunk
            rem -= chunk

    if current_auth_id is not None and current_auth_remaining > 0:
        debt_service.release_extension_authorization(engine, authorization_id=current_auth_id)

    with immediate_transaction(engine) as s:
        ent_row = s.get(EntertainmentSession, es_id)
        assert ent_row is not None
        ent_row.status = "completed"
        ent_row.ended_at = lot_specs[-1][1]

    return created_lot_ids


class TestFifoRepaymentPlanning:
    def test_plan_fifo_repayment_is_read_only_and_deterministic(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "plan_readonly.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        lot_ids = _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[(20, t0), (30, t0 + timedelta(seconds=10)), (25, t0 + timedelta(seconds=10))],
        )
        assert len(lot_ids) == 3

        with create_session_factory(engine)() as s:
            plan = debt_service.plan_fifo_repayment_in_tx(s, 45)
            assert plan.gross_reward_seconds == 45
            assert plan.debt_repaid_seconds == 45
            assert plan.wallet_requested_seconds == 0
            assert plan.starting_outstanding_debt_seconds == 75
            assert plan.remaining_outstanding_debt_seconds == 30

            # First lot (20s at t0) fully repaid; tie-broken second lot among t0+10s gets 25s
            tie_sorted = sorted(lot_ids[1:])
            assert len(plan.allocations) == 2
            assert plan.allocations[0].debt_lot_id == lot_ids[0]
            assert plan.allocations[0].seconds_repaid == 20
            assert plan.allocations[0].lot_remaining_after == 0
            assert plan.allocations[1].debt_lot_id == tie_sorted[0]
            assert plan.allocations[1].seconds_repaid == 25
            assert plan.allocations[1].lot_remaining_after == (30 if tie_sorted[0] == lot_ids[1] else 25) - 25

            # Confirm ZERO writes were performed
            assert s.execute(select(FocusRewardSettlement)).scalars().all() == []
            assert s.execute(select(DebtRepaymentAllocation)).scalars().all() == []
            assert debt_repository.sum_outstanding_debt(s) == 75
        engine.dispose()


class TestFocusDebtSettlement:
    def test_gross_smaller_than_debt_repays_all_gross_and_writes_no_wallet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A: gross=120s, debt=300s -> repaid=120, wallet_requested=0, credited=0, debt=180."""
        db_url = _setup_migrated_db(tmp_path, "gross_lt_debt.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[(300, t0)],
        )

        # 60s focus * 2:1 = 120s gross reward
        started = focus_service.start_focus_session(
            engine, title="Focus A", category="coding", now_utc=t0 + timedelta(hours=1)
        )
        completed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(hours=1, seconds=60),
        )

        assert completed.focus_session.status == "completed"
        assert completed.focus_session.reward_seconds_granted == 0
        assert completed.reward.raw_reward_seconds == 120
        assert completed.reward.debt_repaid_seconds == 120
        assert completed.reward.requested_reward_seconds == 0
        assert completed.reward.credited_seconds == 0
        assert completed.reward.forfeited_seconds == 0
        assert completed.reward.remaining_outstanding_debt_seconds == 180
        assert completed.reward.transaction_id is None
        assert completed.reward.credit_lot_id is None

        with create_session_factory(engine)() as s:
            assert s.execute(select(WalletTransaction)).scalars().all() == []
            assert s.execute(select(CreditLot)).scalars().all() == []
            settlement = debt_repository.get_settlement_by_focus_session(s, started.id)
            assert settlement is not None
            assert settlement.gross_reward_seconds == 120
            assert settlement.debt_repaid_seconds == 120
            assert settlement.wallet_requested_seconds == 0
            assert settlement.wallet_granted_seconds == 0
            assert settlement.cap_forfeited_seconds == 0
            assert debt_repository.sum_outstanding_debt(s) == 180
        engine.dispose()

    def test_gross_larger_than_debt_repays_debt_and_credits_remainder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """B: gross=300s, debt=100s -> repaid=100, wallet_requested=200, credited=200, debt=0."""
        db_url = _setup_migrated_db(tmp_path, "gross_gt_debt.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(engine, monkeypatch, lot_specs=[(100, t0)])

        # 150s focus * 2:1 = 300s gross reward
        started = focus_service.start_focus_session(
            engine, title="Focus B", category="coding", now_utc=t0 + timedelta(hours=1)
        )
        completed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(hours=1, seconds=150),
        )

        assert completed.focus_session.reward_seconds_granted == 200
        assert completed.reward.raw_reward_seconds == 300
        assert completed.reward.debt_repaid_seconds == 100
        assert completed.reward.requested_reward_seconds == 200
        assert completed.reward.credited_seconds == 200
        assert completed.reward.forfeited_seconds == 0
        assert completed.reward.remaining_outstanding_debt_seconds == 0
        assert completed.reward.transaction_id is not None
        assert completed.reward.credit_lot_id is not None
        assert completed.reward.available_balance_seconds == 200

        with create_session_factory(engine)() as s:
            assert debt_repository.sum_outstanding_debt(s) == 0
            wallet_tx = s.get(WalletTransaction, completed.reward.transaction_id)
            assert wallet_tx is not None and wallet_tx.amount_seconds == 200
        engine.dispose()

    def test_multiple_debt_lots_fifo_partial_and_untouched_later_lots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """C: Oldest lot cleared first, middle partially repaid, newest untouched."""
        db_url = _setup_migrated_db(tmp_path, "fifo_multi.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        lot_ids = _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[
                (30, t0),
                (30, t0 + timedelta(minutes=1)),
                (30, t0 + timedelta(minutes=2)),
            ],
        )

        # 25s? Wait: min_earning_interval=60s; use 60s -> 120s? No, use policy 1:1 with 50s?
        # With default 2:1, 20s? Let's set 1:1 via update_active_policy or use 45s -> wait:
        # With 60s focus at 1:1 = 60s gross? No, even cleaner: make lots (40? split 30+10), or
        # update policy to 1:1 earn ratio!
        policy_service.update_active_policy(
            engine,
            earn_ratio_numerator=1,
            earn_ratio_denominator=1,
            max_balance_seconds=10800,
            credit_expiry_seconds=172800,
            min_earning_interval_seconds=10,
            now_utc=t0 + timedelta(minutes=5),
        )
        started = focus_service.start_focus_session(
            engine, title="FIFO Focus", category="coding", now_utc=t0 + timedelta(minutes=10)
        )
        # 45s * 1:1 = 45s gross -> clears lot[0]=30s, takes 15s from lot[1]=30s, leaves lot[2]=30s untouched
        completed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(minutes=10, seconds=45),
        )
        assert completed.reward.debt_repaid_seconds == 45
        assert completed.reward.remaining_outstanding_debt_seconds == 45

        with create_session_factory(engine)() as s:
            settlement = debt_repository.get_settlement_by_focus_session(s, started.id)
            assert settlement is not None
            allocs = debt_repository.list_repayment_allocations_by_settlement(s, settlement.id)
            assert len(allocs) == 2
            by_lot = {a.debt_lot_id: a.seconds_repaid for a in allocs}
            assert by_lot == {lot_ids[0]: 30, lot_ids[1]: 15}
            assert sum(by_lot.values()) == settlement.debt_repaid_seconds == 45

            open_lots = debt_service.list_open_debt_lots_fifo(s)
            assert [(l.debt_lot_id, l.remaining_seconds) for l in open_lots] == [
                (lot_ids[1], 15),
                (lot_ids[2], 30),
            ]
        engine.dispose()

    def test_debt_repayment_occurs_before_wallet_cap_clamping(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """D: gross=120, debt=50, cap=100, existing_wallet=70 -> wallet_req=70, granted=30, forfeit=40."""
        db_url = _setup_migrated_db(tmp_path, "cap_clamp.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        policy_service.update_active_policy(
            engine,
            earn_ratio_numerator=2,
            earn_ratio_denominator=1,
            max_balance_seconds=100,
            credit_expiry_seconds=172800,
            min_earning_interval_seconds=10,
            now_utc=t0,
        )

        # Seed 50s debt first (when wallet is 0)
        _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[(30, t0 + timedelta(seconds=10)), (20, t0 + timedelta(seconds=20))],
        )

        # Complete session #1: 60s * 2:1 = 120s gross -> repays 50s debt, requests 70s, credits 70s!
        s1 = focus_service.start_focus_session(
            engine, title="Fill Wallet", category="coding", now_utc=t0 + timedelta(minutes=1)
        )
        c1 = focus_service.complete_focus_session(
            engine,
            s1.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(minutes=2),
        )
        assert c1.reward.credited_seconds == 70
        assert c1.reward.remaining_outstanding_debt_seconds == 0

        # Wait: to have BOTH wallet=70 AND new debt=50, let's check:
        # We can't quote extension when wallet > 0, UNLESS wallet=70 was earned AFTER debt or
        # we earn 70s after confirming! Actually, even simpler: in a clean test, use
        # max_balance=100: create 50s debt, then complete s1 earning 70s (wallet=70).
        # Wait: if we want debt=50 AND wallet=70 simultaneously at s2 completion:
        # Confirm extension while wallet=0, earn 70s in s1, then issue/settle extension lease for 50s?
        # Even simpler: create 100s debt in 2 lots (50s + 50s): wait, s1 earned 120s -> only 70s wallet if debt was 50s!
        # Let's confirm 200s extension while wallet=0, consume 50s (debt=50), leave auth active,
        # complete s1 with 60s*2=120s gross -> repays 50s debt and puts 70s in wallet (cap=100, wallet=70)!
        # Then consume another 50s from the active auth (debt=50, wallet=70)!
        # Now complete s2 with 60s*2=120s gross -> repays 50s debt, wallet_requested=70, granted=30, forfeited=40!
        db_url2 = _setup_migrated_db(tmp_path, "cap_clamp2.db")
        _bootstrap_policies(db_url2)
        engine2 = build_engine(db_url2)
        policy_service.update_active_policy(
            engine2,
            earn_ratio_numerator=2,
            earn_ratio_denominator=1,
            max_balance_seconds=100,
            credit_expiry_seconds=172800,
            min_earning_interval_seconds=10,
            now_utc=t0,
        )
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(seconds=5))
        with immediate_transaction(engine2) as s:
            ent = EntertainmentSession(activity_label="YT", status="active", started_at=t0)
            s.add(ent)
            s.flush()
            es_id = ent.id
        q = debt_service.create_extension_quote(
            engine2, entertainment_session_id=es_id, requested_seconds=200, idempotency_key=str(uuid4())
        )
        auth = debt_service.confirm_extension_request(
            engine2, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )
        l1 = debt_service.issue_extension_lease(
            engine2,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine2, lease_id=l1.lease_id, reported_active_seconds=30, idempotency_key=str(uuid4())
        )
        l2 = debt_service.issue_extension_lease(
            engine2,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine2, lease_id=l2.lease_id, reported_active_seconds=20, idempotency_key=str(uuid4())
        )

        # Pause entertainment session while focus runs (ADR-010); keeps auth active!
        with immediate_transaction(engine2) as s:
            ent_row = s.get(EntertainmentSession, es_id)
            assert ent_row is not None
            ent_row.status = "paused"
            ent_row.paused_at = t0 + timedelta(seconds=10)

        # Complete s1: gross=120 -> repays 50 debt, grants 70 wallet (cap=100, headroom=30)
        fs1 = focus_service.start_focus_session(
            engine2, title="S1", category="coding", now_utc=t0 + timedelta(minutes=1)
        )
        focus_service.complete_focus_session(
            engine2, fs1.id, idempotency_key=str(uuid4()), now_utc=t0 + timedelta(minutes=2)
        )

        # Create another 50s debt on the existing active authorization
        l3 = debt_service.issue_extension_lease(
            engine2,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=3,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine2, lease_id=l3.lease_id, reported_active_seconds=30, idempotency_key=str(uuid4())
        )
        l4 = debt_service.issue_extension_lease(
            engine2,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=4,
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine2, lease_id=l4.lease_id, reported_active_seconds=20, idempotency_key=str(uuid4())
        )

        # Complete s2: gross=120 -> repays 50 debt FIRST, wallet_req=70 -> granted=30, forfeited=40!
        fs2 = focus_service.start_focus_session(
            engine2, title="S2", category="coding", now_utc=t0 + timedelta(minutes=5)
        )
        c2 = focus_service.complete_focus_session(
            engine2, fs2.id, idempotency_key=str(uuid4()), now_utc=t0 + timedelta(minutes=6)
        )
        assert c2.reward.raw_reward_seconds == 120
        assert c2.reward.debt_repaid_seconds == 50
        assert c2.reward.requested_reward_seconds == 70
        assert c2.reward.credited_seconds == 30
        assert c2.reward.forfeited_seconds == 40
        assert c2.reward.remaining_outstanding_debt_seconds == 0
        assert c2.reward.available_balance_seconds == 100
        assert c2.focus_session.reward_seconds_granted == 30

        with create_session_factory(engine2)() as s:
            st = debt_repository.get_settlement_by_focus_session(s, fs2.id)
            assert st is not None
            assert (
                st.gross_reward_seconds,
                st.debt_repaid_seconds,
                st.wallet_requested_seconds,
                st.wallet_granted_seconds,
                st.cap_forfeited_seconds,
            ) == (120, 50, 70, 30, 40)
        engine.dispose()
        engine2.dispose()

    def test_zero_gross_reward_writes_zero_settlement_and_no_allocations_or_wallet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """E & I: Zero-gross creates 0/0/0/0/0 settlement, zero allocations/wallet, durable replay."""
        db_url = _setup_migrated_db(tmp_path, "zero_gross.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(engine, monkeypatch, lot_specs=[(30, t0)])

        started = focus_service.start_focus_session(
            engine, title="Too Short", category="coding", now_utc=t0 + timedelta(minutes=5)
        )
        # 30s < 60s min_earning_interval -> 0 gross reward
        key = str(uuid4())
        completed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=key,
            now_utc=t0 + timedelta(minutes=5, seconds=30),
        )
        assert completed.focus_session.status == "completed"
        assert completed.focus_session.reward_seconds_granted == 0
        assert completed.reward.raw_reward_seconds == 0
        assert completed.reward.threshold_met is False
        assert completed.reward.debt_repaid_seconds == 0
        assert completed.reward.requested_reward_seconds == 0
        assert completed.reward.credited_seconds == 0
        assert completed.reward.forfeited_seconds == 0
        assert completed.reward.remaining_outstanding_debt_seconds == 30
        assert completed.reward.transaction_id is None
        assert completed.reward.credit_lot_id is None

        with create_session_factory(engine)() as s:
            st = debt_repository.get_settlement_by_focus_session(s, started.id)
            assert st is not None
            assert (
                st.gross_reward_seconds,
                st.debt_repaid_seconds,
                st.wallet_requested_seconds,
                st.wallet_granted_seconds,
                st.cap_forfeited_seconds,
            ) == (0, 0, 0, 0, 0)
            assert s.execute(select(DebtRepaymentAllocation)).scalars().all() == []
            assert s.execute(select(WalletTransaction)).scalars().all() == []
            assert s.execute(select(CreditLot)).scalars().all() == []

        # Retry within 7d cache returns cached response
        replayed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=key,
            now_utc=t0 + timedelta(minutes=6),
        )
        assert replayed == completed

        # After 7d cache pruning, retry with same or different key fails 409 INVALID_STATE_TRANSITION
        with immediate_transaction(engine) as s:
            s.execute(text("DELETE FROM idempotency_records"))
        for retry_key in (key, str(uuid4())):
            with pytest.raises(ConflictError) as exc_info:
                focus_service.complete_focus_session(
                    engine,
                    started.id,
                    idempotency_key=retry_key,
                    now_utc=t0 + timedelta(days=8),
                )
            assert exc_info.value.code == "INVALID_STATE_TRANSITION"
        engine.dispose()

    def test_zero_wallet_remainder_when_gross_equals_debt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """F: gross == debt (120 == 120) -> zero wallet tx/lot, debt cleared to 0."""
        db_url = _setup_migrated_db(tmp_path, "exact_debt.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[(30, t0), (30, t0 + timedelta(seconds=5)), (30, t0 + timedelta(seconds=10)), (30, t0 + timedelta(seconds=15))],
        )

        started = focus_service.start_focus_session(
            engine, title="Exact Clear", category="coding", now_utc=t0 + timedelta(minutes=10)
        )
        completed = focus_service.complete_focus_session(
            engine,
            started.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(minutes=11),
        )
        assert completed.reward.raw_reward_seconds == 120
        assert completed.reward.debt_repaid_seconds == 120
        assert completed.reward.requested_reward_seconds == 0
        assert completed.reward.credited_seconds == 0
        assert completed.reward.remaining_outstanding_debt_seconds == 0
        assert completed.focus_session.reward_seconds_granted == 0

        with create_session_factory(engine)() as s:
            assert s.execute(select(WalletTransaction)).scalars().all() == []
            assert s.execute(select(CreditLot)).scalars().all() == []
            assert debt_repository.sum_outstanding_debt(s) == 0
        engine.dispose()

    def test_review_adjust_and_complete_and_discard_behavior(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """G: Recovery review adjust_and_complete settles debt; discard_session does not."""
        db_url = _setup_migrated_db(tmp_path, "review_debt.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(engine, monkeypatch, lot_specs=[(90, t0)])

        # Session 1 -> needs_review via >4h segment -> discard_session leaves debt at 90s
        s1 = focus_service.start_focus_session(
            engine, title="Discardable", category="coding", now_utc=t0 + timedelta(minutes=10)
        )
        with pytest.raises(ConflictError) as exc_4h:
            focus_service.complete_focus_session(
                engine,
                s1.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(minutes=10, seconds=14_401),
            )
        assert exc_4h.value.code == "SESSION_NEEDS_REVIEW"

        discarded = focus_service.review_focus_session(
            engine,
            s1.id,
            action="discard_session",
            review_note="Accidental timer",
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(hours=5),
        )
        assert discarded.reward is None
        with create_session_factory(engine)() as s:
            assert debt_repository.sum_outstanding_debt(s) == 90
            assert debt_repository.get_settlement_by_focus_session(s, s1.id) is None

        # Session 2 -> needs_review -> adjust_and_complete(approved=100 -> gross=200) -> 90 debt + 110 wallet
        s2 = focus_service.start_focus_session(
            engine, title="Reviewable", category="coding", now_utc=t0 + timedelta(hours=6)
        )
        with pytest.raises(ConflictError):
            focus_service.pause_focus_session(
                engine,
                s2.id,
                now_utc=t0 + timedelta(hours=6, seconds=14_401),
            )
        review_key = str(uuid4())
        reviewed = focus_service.review_focus_session(
            engine,
            s2.id,
            action="adjust_and_complete",
            approved_active_seconds=100,
            review_note="Confirmed 100s work",
            idempotency_key=review_key,
            now_utc=t0 + timedelta(hours=11),
        )
        assert reviewed.focus_session.status == "completed"
        assert reviewed.focus_session.reward_seconds_granted == 110
        assert reviewed.reward is not None
        assert reviewed.reward.raw_reward_seconds == 200
        assert reviewed.reward.debt_repaid_seconds == 90
        assert reviewed.reward.requested_reward_seconds == 110
        assert reviewed.reward.credited_seconds == 110
        assert reviewed.reward.forfeited_seconds == 0
        assert reviewed.reward.remaining_outstanding_debt_seconds == 0

        # Replay via cache returns exact same response; post-pruning rejects with 409
        assert (
            focus_service.review_focus_session(
                engine,
                s2.id,
                action="adjust_and_complete",
                approved_active_seconds=100,
                review_note="Confirmed 100s work",
                idempotency_key=review_key,
                now_utc=t0 + timedelta(hours=12),
            )
            == reviewed
        )
        with immediate_transaction(engine) as s:
            s.execute(text("DELETE FROM idempotency_records"))
        with pytest.raises(ConflictError) as exc_post:
            focus_service.review_focus_session(
                engine,
                s2.id,
                action="adjust_and_complete",
                approved_active_seconds=100,
                review_note="Confirmed 100s work",
                idempotency_key=review_key,
                now_utc=t0 + timedelta(days=8),
            )
        assert exc_post.value.code == "INVALID_STATE_TRANSITION"
        engine.dispose()

    def test_gross_reward_overflow_rolls_back_atomically_on_complete_and_review(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """H: raw_reward_seconds > POSTGRES_INT32_MAX raises 422 ValidationError and rolls back."""
        db_url = _setup_migrated_db(tmp_path, "overflow_rollback.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        _create_debt_lots_via_extensions(engine, monkeypatch, lot_specs=[(30, t0)])

        # Set 2:1 policy so active_seconds = 1_500_000_000 (<= INT32_MAX) yields gross = 3_000_000_000 (> INT32_MAX)
        # 1. Normal complete_focus_session path (paused session with total_active_seconds=1_500_000_000)
        s1 = focus_service.start_focus_session(
            engine, title="Overflow Complete", category="coding", now_utc=t0 + timedelta(minutes=1)
        )
        focus_service.pause_focus_session(
            engine, s1.id, now_utc=t0 + timedelta(minutes=1, seconds=100)
        )
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE focus_sessions SET total_active_seconds = 1500000000 WHERE id = :id"
                ),
                {"id": s1.id.hex},
            )

        with pytest.raises(ValidationError, match="exceeds maximum persisted limit"):
            focus_service.complete_focus_session(
                engine,
                s1.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(minutes=5),
            )

        with create_session_factory(engine)() as s:
            stored = s.get(FocusSession, s1.id)
            assert stored is not None and stored.status == "paused"
            assert stored.reward_seconds_granted is None
            assert s.execute(select(FocusRewardSettlement)).scalars().all() == []
            assert s.execute(select(DebtRepaymentAllocation)).scalars().all() == []
            assert s.execute(select(WalletTransaction)).scalars().all() == []
            assert s.execute(select(CreditLot)).scalars().all() == []
            assert debt_repository.sum_outstanding_debt(s) == 30

        # Cancel s1 so we can test review_focus_session path cleanly (also via HTTP endpoint)
        focus_service.cancel_focus_session(engine, s1.id, now_utc=t0 + timedelta(minutes=6))

        s2 = focus_service.start_focus_session(
            engine, title="Overflow Review", category="coding", now_utc=t0 + timedelta(minutes=10)
        )
        with pytest.raises(ConflictError):
            focus_service.pause_focus_session(
                engine, s2.id, now_utc=t0 + timedelta(minutes=10, seconds=14_401)
            )
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE focus_sessions SET total_active_seconds = 1500000000 WHERE id = :id"
                ),
                {"id": s2.id.hex},
            )

        settings = Settings(
            _env_file=None,
            env="test",
            database_url=db_url,
            host="127.0.0.1",
            port=8000,
            cors_allowed_origins=("http://127.0.0.1:5173",),
        )
        app = main_module.create_app(settings)
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            resp = client.post(
                f"/api/v1/sessions/{s2.id}/review",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "same-origin",
                    "X-Tymora-Request": "1",
                    "Idempotency-Key": str(uuid4()),
                },
                json={
                    "action": "adjust_and_complete",
                    "approved_active_seconds": 1_500_000_000,
                    "review_note": "Overflow test",
                },
            )
            assert resp.status_code == 422
            assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

        with create_session_factory(engine)() as s:
            stored2 = s.get(FocusSession, s2.id)
            assert stored2 is not None and stored2.status == "needs_review"
            assert stored2.total_active_seconds == 1_500_000_000
            assert stored2.reward_seconds_granted is None
            assert s.execute(select(FocusSessionReviewAudit)).scalars().all() == []
            assert s.execute(select(FocusRewardSettlement)).scalars().all() == []
            assert s.execute(select(DebtRepaymentAllocation)).scalars().all() == []
            assert s.execute(select(WalletTransaction)).scalars().all() == []
            assert debt_repository.sum_outstanding_debt(s) == 30
        engine.dispose()

    def test_direct_settlement_guard_and_corruption_atomicity_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """I & J: direct double-settlement guard, over-repaid corruption, and allocation rollback."""
        db_url = _setup_migrated_db(tmp_path, "guard_corrupt_atomic.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        lot_ids = _create_debt_lots_via_extensions(engine, monkeypatch, lot_specs=[(30, t0)])

        # Complete s1 -> creates settlement + clears 30s debt
        s1 = focus_service.start_focus_session(
            engine, title="Settled Once", category="coding", now_utc=t0 + timedelta(minutes=5)
        )
        focus_service.complete_focus_session(
            engine,
            s1.id,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(minutes=6),
        )

        # Direct invocation of _settle_completion_reward_in_tx on already-settled session fails closed
        with pytest.raises(ConflictError) as exc_dup:
            with immediate_transaction(engine) as s:
                fs = s.get(FocusSession, s1.id)
                assert fs is not None
                focus_service._settle_completion_reward_in_tx(
                    s,
                    fs,
                    active_seconds=60,
                    idempotency_key=str(uuid4()),
                    description="duplicate",
                    resolved_now=t0 + timedelta(minutes=7),
                )
        assert exc_dup.value.code == "INVALID_STATE_TRANSITION"

        # Add a second 30s debt lot after s1's wallet credit expires (>48h) and corrupt its repayments (40 > 30)
        lot2_ids = _create_debt_lots_via_extensions(
            engine, monkeypatch, lot_specs=[(30, t0 + timedelta(hours=50))]
        )
        with immediate_transaction(engine) as s:
            s_other = s.execute(select(FocusRewardSettlement)).scalar_one()
            s.execute(
                text(
                    "INSERT INTO debt_repayment_allocations "
                    "(id, settlement_id, debt_lot_id, seconds_repaid, created_at) "
                    "VALUES (:id, :sid, :lid, 40, :ts)"
                ),
                {
                    "id": uuid4().hex,
                    "sid": s_other.id.hex,
                    "lid": lot2_ids[0].hex,
                    "ts": t0.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )

        s2 = focus_service.start_focus_session(
            engine, title="Blocked By Corrupt Debt", category="coding", now_utc=t0 + timedelta(minutes=15)
        )
        with pytest.raises(InternalError):
            focus_service.complete_focus_session(
                engine,
                s2.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(minutes=16),
            )

        with create_session_factory(engine)() as s:
            stored2 = s.get(FocusSession, s2.id)
            assert stored2 is not None and stored2.status == "active"
            assert stored2.reward_seconds_granted is None
            assert debt_repository.get_settlement_by_focus_session(s, s2.id) is None

        # Fix corruption and verify mid-allocation failure rolls back wallet tx + settlement + session
        with immediate_transaction(engine) as s:
            s.execute(
                text("DELETE FROM debt_repayment_allocations WHERE debt_lot_id = :lid"),
                {"lid": lot2_ids[0].hex},
            )

        def _boom_alloc(_session, _alloc):
            raise RuntimeError("simulated allocation failure")

        monkeypatch.setattr(debt_repository, "create_debt_repayment_allocation", _boom_alloc)

        with pytest.raises(RuntimeError, match="simulated allocation failure"):
            focus_service.complete_focus_session(
                engine,
                s2.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(minutes=16),
            )

        with create_session_factory(engine)() as s:
            stored2 = s.get(FocusSession, s2.id)
            assert stored2 is not None and stored2.status == "active"
            assert stored2.reward_seconds_granted is None
            assert debt_repository.get_settlement_by_focus_session(s, s2.id) is None
            # Wallet earn for s2 also rolled back (only s1's earn tx exists)
            earn_txs = [
                tx
                for tx in s.execute(select(WalletTransaction)).scalars().all()
                if tx.transaction_type == "earn"
            ]
            assert len(earn_txs) == 1 and earn_txs[0].focus_session_id == s1.id
            assert debt_repository.sum_outstanding_debt(s) == 30
        engine.dispose()


class TestT6FocusDebtConcurrencyAndIntegration:
    def test_concurrent_focus_completion_and_authorization_release_serialize_safely(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T6: Competing completion threads and concurrent auth release preserve FIFO invariants."""
        db_url = _setup_migrated_db(tmp_path, "t6_concurrency.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
        lot_ids = _create_debt_lots_via_extensions(
            engine,
            monkeypatch,
            lot_specs=[
                (30, t0),
                (30, t0 + timedelta(seconds=1)),
                (20, t0 + timedelta(seconds=2)),
                (30, t0 + timedelta(seconds=3)),
                (30, t0 + timedelta(seconds=4)),
                (30, t0 + timedelta(seconds=5)),
                (10, t0 + timedelta(seconds=6)),
            ],
        )
        assert len(lot_ids) == 7

        # Phase A: 4 threads race completing the same session (2 with key_a, 2 with key_b).
        s1 = focus_service.start_focus_session(
            engine, title="Concurrent Complete", category="coding", now_utc=t0 + timedelta(minutes=10)
        )
        key_a = str(uuid4())
        key_b = str(uuid4())
        barrier = threading.Barrier(4)
        outcomes: list[tuple[str, object]] = []
        lock = threading.Lock()

        def _worker(key: str) -> None:
            try:
                barrier.wait(timeout=10)
                res = focus_service.complete_focus_session(
                    engine,
                    s1.id,
                    idempotency_key=key,
                    now_utc=t0 + timedelta(minutes=11),
                )
                with lock:
                    outcomes.append(("ok", (key, res)))
            except ConflictError as exc:
                with lock:
                    outcomes.append(("conflict", (key, exc.code)))
            except BaseException as exc:
                with lock:
                    outcomes.append(("error", exc))

        threads = [
            threading.Thread(target=_worker, args=(key_a,)),
            threading.Thread(target=_worker, args=(key_a,)),
            threading.Thread(target=_worker, args=(key_b,)),
            threading.Thread(target=_worker, args=(key_b,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
            assert not t.is_alive()

        assert len(outcomes) == 4
        for kind, payload in outcomes:
            if kind == "error":
                raise payload

        ok_items = [payload for kind, payload in outcomes if kind == "ok"]
        conflict_items = [payload for kind, payload in outcomes if kind == "conflict"]
        assert len(ok_items) == 2
        assert len(conflict_items) == 2
        winning_keys = {k for k, _ in ok_items}
        losing_keys = {k for k, _ in conflict_items}
        assert len(winning_keys) == 1
        assert len(losing_keys) == 1
        assert winning_keys != losing_keys
        assert all(code == "INVALID_STATE_TRANSITION" for _, code in conflict_items)
        first_res, second_res = ok_items[0][1], ok_items[1][1]
        assert first_res == second_res
        assert first_res.reward.raw_reward_seconds == 120
        assert first_res.reward.debt_repaid_seconds == 120
        assert first_res.reward.requested_reward_seconds == 0
        assert first_res.reward.remaining_outstanding_debt_seconds == 60

        with create_session_factory(engine)() as s:
            settlements = s.execute(select(FocusRewardSettlement)).scalars().all()
            assert len(settlements) == 1
            allocs = s.execute(select(DebtRepaymentAllocation)).scalars().all()
            assert len(allocs) == 5
            by_lot = {a.debt_lot_id: a.seconds_repaid for a in allocs}
            assert by_lot == {
                lot_ids[0]: 30,
                lot_ids[1]: 30,
                lot_ids[2]: 20,
                lot_ids[3]: 30,
                lot_ids[4]: 10,
            }
            assert debt_repository.sum_outstanding_debt(s) == 60

        # Phase B: Concurrent focus completion + authorization release serialize under BEGIN IMMEDIATE.
        t1 = t0 + timedelta(minutes=15)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t1)
        with immediate_transaction(engine) as s:
            ent = EntertainmentSession(
                activity_label="YouTube",
                status="active",
                started_at=t1,
                total_active_seconds=0,
                credits_deducted_seconds=0,
                overdraft_seconds=0,
            )
            s.add(ent)
            s.flush()
            es_id = ent.id

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=120,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine,
            request_id=q.request_id,
            idempotency_key=str(uuid4()),
            payload={},
        )
        lease = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease.lease_id,
            reported_active_seconds=30,
            idempotency_key=str(uuid4()),
        )
        with immediate_transaction(engine) as s:
            ent_row = s.get(EntertainmentSession, es_id)
            assert ent_row is not None
            ent_row.status = "paused"
            ent_row.paused_at = t1 + timedelta(seconds=30)

        s2 = focus_service.start_focus_session(
            engine, title="Concurrent With Release", category="coding", now_utc=t1 + timedelta(minutes=1)
        )
        barrier2 = threading.Barrier(2)
        lock2 = threading.Lock()
        phase_b_outcomes: dict[str, tuple[str, object]] = {}

        def _complete_s2() -> None:
            try:
                barrier2.wait(timeout=10)
                res = focus_service.complete_focus_session(
                    engine,
                    s2.id,
                    idempotency_key=str(uuid4()),
                    now_utc=t1 + timedelta(minutes=2),
                )
                with lock2:
                    phase_b_outcomes["complete"] = ("ok", res)
            except BaseException as exc:
                with lock2:
                    phase_b_outcomes["complete"] = ("error", exc)

        def _release_auth() -> None:
            try:
                barrier2.wait(timeout=10)
                rel_res = debt_service.release_extension_authorization(
                    engine, authorization_id=auth.authorization_id
                )
                with lock2:
                    phase_b_outcomes["release"] = ("ok", rel_res)
            except BaseException as exc:
                with lock2:
                    phase_b_outcomes["release"] = ("error", exc)

        tb1 = threading.Thread(target=_complete_s2)
        tb2 = threading.Thread(target=_release_auth)
        tb1.start()
        tb2.start()
        tb1.join(timeout=15)
        tb2.join(timeout=15)
        assert not tb1.is_alive() and not tb2.is_alive()

        assert set(phase_b_outcomes.keys()) == {"complete", "release"}
        for kind, payload in phase_b_outcomes.values():
            if kind == "error":
                raise payload

        c2 = phase_b_outcomes["complete"][1]
        rel = phase_b_outcomes["release"][1]
        assert c2.reward.raw_reward_seconds == 120
        assert c2.reward.debt_repaid_seconds == 90  # 60 remaining from lot_2 + 30 from new lot
        assert c2.reward.requested_reward_seconds == 30
        assert c2.reward.credited_seconds == 30
        assert c2.reward.remaining_outstanding_debt_seconds == 0
        assert rel.status == "released"
        assert rel.approved_seconds == 120
        assert rel.consumed_seconds == 30
        assert rel.released_seconds == 90

        with create_session_factory(engine)() as s:
            assert debt_repository.sum_outstanding_debt(s) == 0
            assert debt_repository.sum_active_extension_exposure(s) == 0
        engine.dispose()

    def test_end_to_end_http_quote_confirm_debt_focus_repayment_and_debt_apis(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T6: Full Stage 3.2 flow via HTTP APIs (quote -> confirm -> debt -> focus complete -> GET debt)."""
        db_url = _setup_migrated_db(tmp_path, "t6_e2e_http.db")
        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        current_time = [t0]
        monkeypatch.setattr(debt_service, "utc_now", lambda: current_time[0])
        monkeypatch.setattr(focus_service, "utc_now", lambda: current_time[0])
        monkeypatch.setattr(wallet_service, "utc_now", lambda: current_time[0])

        settings = Settings(
            _env_file=None,
            env="test",
            database_url=db_url,
            host="127.0.0.1",
            port=8000,
            cors_origins=["http://127.0.0.1:5173"],
        )
        app = main_module.create_app(settings)
        safe_headers = {"Host": "127.0.0.1:8000"}
        mutation_headers = {
            "Host": "127.0.0.1:8000",
            "Origin": "http://127.0.0.1:5173",
            "Sec-Fetch-Site": "same-origin",
            REQUIRED_CUSTOM_HEADER: "1",
        }

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine
            with immediate_transaction(engine) as s:
                ent = EntertainmentSession(
                    activity_label="Stream",
                    status="active",
                    started_at=t0,
                    total_active_seconds=0,
                    credits_deducted_seconds=0,
                    overdraft_seconds=0,
                )
                s.add(ent)
                s.flush()
                es_id = ent.id

            # 1. HTTP Quote
            quote_resp = client.post(
                "/api/v1/extension-requests",
                headers={**mutation_headers, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": str(es_id), "requested_seconds": 120},
            )
            assert quote_resp.status_code == 201
            quote_body = quote_resp.json()
            assert quote_body["requested_seconds"] == 120
            assert quote_body["quoted_outstanding_debt_seconds"] == 120
            assert quote_body["quoted_productive_repayment_seconds"] == 60

            # 2. HTTP Confirm (empty JSON body only)
            confirm_resp = client.post(
                f"/api/v1/extension-requests/{quote_body['request_id']}/confirm",
                headers={**mutation_headers, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert confirm_resp.status_code == 201
            confirm_body = confirm_resp.json()
            assert confirm_body["status"] == "active"
            assert confirm_body["approved_seconds"] == 120
            auth_id = UUID(confirm_body["authorization_id"])

            # 3. Trusted internal extension leases (25s + 25s = 50s debt across 2 lots; 70s exposure left)
            for seq, sec_delta in ((1, 5), (2, 10)):
                current_time[0] = t0 + timedelta(seconds=sec_delta)
                lease = debt_service.issue_extension_lease(
                    engine,
                    entertainment_session_id=es_id,
                    extension_authorization_id=auth_id,
                    sequence_number=seq,
                    requested_seconds=25,
                    idempotency_key=str(uuid4()),
                )
                debt_service.settle_extension_lease_report(
                    engine,
                    lease_id=lease.lease_id,
                    reported_active_seconds=25,
                    idempotency_key=str(uuid4()),
                )

            # 4. GET /api/v1/debt shows 50 debt + 70 active exposure = 120
            debt_before = client.get("/api/v1/debt", headers=safe_headers)
            assert debt_before.status_code == 200
            db_body = debt_before.json()
            assert db_body["outstanding_debt_seconds"] == 50
            assert db_body["active_extension_exposure_seconds"] == 70
            assert db_body["total_debt_and_exposure_seconds"] == 120
            assert db_body["remaining_debt_capacity_seconds"] == 3480
            assert [lot["amount_seconds"] for lot in db_body["open_debt_lots"]] == [25, 25]

            # 5. Pause entertainment, run focus session for 60s -> gross 120s -> repays 50s debt + 70s wallet
            with immediate_transaction(engine) as s:
                ent_row = s.get(EntertainmentSession, es_id)
                assert ent_row is not None
                ent_row.status = "paused"
                ent_row.paused_at = t0 + timedelta(seconds=20)

            current_time[0] = t0 + timedelta(minutes=1)
            start_resp = client.post(
                "/api/v1/sessions",
                headers={**mutation_headers, "Idempotency-Key": str(uuid4())},
                json={"title": "HTTP E2E Focus", "category": "coding"},
            )
            assert start_resp.status_code == 201
            session_id = start_resp.json()["id"]

            current_time[0] = t0 + timedelta(minutes=2)
            complete_resp = client.post(
                f"/api/v1/sessions/{session_id}/complete",
                headers={**mutation_headers, "Idempotency-Key": str(uuid4())},
            )
            assert complete_resp.status_code == 200
            reward = complete_resp.json()["reward"]
            assert reward["raw_reward_seconds"] == 120
            assert reward["debt_repaid_seconds"] == 50
            assert reward["requested_reward_seconds"] == 70
            assert reward["credited_seconds"] == 70
            assert reward["forfeited_seconds"] == 0
            assert reward["remaining_outstanding_debt_seconds"] == 0
            assert reward["available_balance_seconds"] == 70

            # 6. GET /api/v1/debt and GET /api/v1/debt/transactions reflect cleared debt + signed history
            debt_after = client.get("/api/v1/debt", headers=safe_headers)
            assert debt_after.status_code == 200
            da_body = debt_after.json()
            assert da_body["outstanding_debt_seconds"] == 0
            assert da_body["active_extension_exposure_seconds"] == 70
            assert da_body["open_debt_lots"] == []

            tx_resp = client.get("/api/v1/debt/transactions", headers=safe_headers)
            assert tx_resp.status_code == 200
            tx_body = tx_resp.json()
            assert tx_body["total"] == 4  # 2 grants (+25, +25) + 2 FIFO repays (-25, -25)
            assert [item["transaction_type"] for item in tx_body["items"]] == [
                "repay",
                "repay",
                "grant",
                "grant",
            ]
            assert [item["amount_seconds"] for item in tx_body["items"]] == [-25, -25, 25, 25]
