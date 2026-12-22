"""Tests for Milestone 3 Stage 3.2 T3: debt repository, extension lifecycle, and accounting."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import inspect as py_inspect
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import select, text

from app.core.exceptions import ConflictError, InternalError, NotFoundError, ValidationError
from app.database.session import build_engine, create_session_factory, immediate_transaction
from app.models import (
    CreditLotReservation,
    DebtLot,
    DebtRepaymentAllocation,
    EntertainmentExtensionRequest,
    EntertainmentLeaseReport,
    EntertainmentPolicy,
    EntertainmentSession,
    EntertainmentSessionLease,
    ExtensionAuthorization,
    FocusRewardSettlement,
    FocusSession,
    RewardPolicy,
)
from app.repositories import debt_repository
from app.services import (
    debt_service,
    entertainment_policy_service,
    policy_service,
    wallet_service,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _setup_migrated_db(tmp_path: Path, filename: str = "debt_t3.db") -> str:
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


def _seed_entertainment_session(
    engine, *, status: str = "active", label: str = "YouTube"
) -> UUID:
    now = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
    with immediate_transaction(engine) as s:
        ent = EntertainmentSession(
            activity_label=label,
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


def _seed_focus_session(engine, *, policy_id: UUID, reward_seconds: int = 600) -> UUID:
    now = datetime(2026, 12, 22, 7, 0, 0, tzinfo=timezone.utc)
    with immediate_transaction(engine) as s:
        fs = FocusSession(
            policy_id=policy_id,
            title="Focus",
            category="coding",
            session_mode="manual_online",
            status="completed",
            started_at=now,
            ended_at=now + timedelta(minutes=10),
            total_active_seconds=600,
            reward_seconds_granted=reward_seconds,
        )
        s.add(fs)
        s.flush()
        return fs.id


class TestEntertainmentPolicyReadHelper:
    def test_get_active_entertainment_policy_or_error_variants(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "ent_policy_helper.db")
        engine = build_engine(db_url)
        session_factory = create_session_factory(engine)

        # Missing active policy -> InternalError
        with session_factory() as s:
            with pytest.raises(InternalError, match="Active entertainment policy is missing"):
                entertainment_policy_service.get_active_entertainment_policy_or_error(s)

        # Single active policy -> returned cleanly
        ep_id = entertainment_policy_service.initialize_default_entertainment_policy(engine)
        with session_factory() as s:
            active = entertainment_policy_service.get_active_entertainment_policy_or_error(s)
            assert active.id == ep_id
            assert active.max_extension_seconds == 900

        # Multiple active policies -> InternalError
        with immediate_transaction(engine) as s:
            s.execute(text("DROP INDEX uq_entertainment_policies_single_active;"))
            s.add(EntertainmentPolicy(is_active=True))
        with session_factory() as s:
            with pytest.raises(InternalError, match="Multiple active entertainment policies"):
                entertainment_policy_service.get_active_entertainment_policy_or_error(s)
        engine.dispose()


class TestExtensionQuoteAndConfirmation:
    def test_quote_creates_snapshot_and_no_debt_or_exposure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "quote_basic.db")
        rp_id, ep_id = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        quote = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        assert quote.replayed is False
        assert quote.policy_id == ep_id
        assert quote.reward_policy_id == rp_id
        assert quote.requested_seconds == 900
        assert quote.quoted_outstanding_debt_seconds == 900
        assert quote.quoted_productive_repayment_seconds == 450
        assert quote.created_at == t0
        assert quote.expires_at == t0 + timedelta(seconds=300)

        # Quote creates zero debt, zero authorization, zero exposure
        with create_session_factory(engine)() as s:
            snap = debt_service.get_debt_ledger_snapshot(s, now_utc=t0)
            assert snap.outstanding_debt_seconds == 0
            assert snap.active_extension_exposure_seconds == 0
            assert snap.remaining_debt_capacity_seconds == 3600
            assert s.execute(select(ExtensionAuthorization)).scalars().all() == []

        # Small quote floors repayment at min_earning_interval_seconds (60s)
        small_quote = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=40,
            idempotency_key=str(uuid4()),
        )
        assert small_quote.quoted_productive_repayment_seconds == 60
        engine.dispose()

    def test_quote_idempotency_replay_and_conflict(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "quote_idem.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="paused")

        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)
        key = str(uuid4())

        q1 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=300,
            idempotency_key=key,
        )
        q2 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=300,
            idempotency_key=key,
        )
        assert q2.replayed is True
        assert q2.request_id == q1.request_id

        with pytest.raises(ConflictError) as exc_info:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=301,
                idempotency_key=key,
            )
        assert exc_info.value.code == "IDEMPOTENCY_KEY_CONFLICT"
        engine.dispose()

    def test_quote_rejects_wallet_balance_reservation_unsettled_lease_and_limits(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "quote_rejections.db")
        rp_id, _ = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")
        fs1_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=60)

        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)
        monkeypatch.setattr(wallet_service, "utc_now", lambda: t0)

        # 1. Available wallet balance > 0 rejects quote
        wallet_service.earn_credits(
            engine,
            focus_session_id=fs1_id,
            policy_id=rp_id,
            requested_reward_seconds=60,
            idempotency_key=str(uuid4()),
            now_utc=t0,
        )
        with pytest.raises(ConflictError) as exc_info:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=300,
                idempotency_key=str(uuid4()),
            )
        assert exc_info.value.code == "EXTENSION_NOT_AVAILABLE"

        # 2. Active lease / reserved balance rejects quote
        lease = wallet_service.reserve_credits_for_lease(
            engine,
            entertainment_session_id=es_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        with pytest.raises(ConflictError) as exc_info:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=300,
                idempotency_key=str(uuid4()),
            )
        assert exc_info.value.code == "LEASE_UNRECONCILED"

        # Settle lease consuming 30s, leaving 30s available -> still blocked
        wallet_service.settle_lease_reservation(
            engine,
            lease_id=lease.lease_id,
            reported_active_seconds=30,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(seconds=30),
        )
        with pytest.raises(ConflictError) as exc_info:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=300,
                idempotency_key=str(uuid4()),
            )
        assert exc_info.value.code == "EXTENSION_NOT_AVAILABLE"

        # 3. Overdue unreserved lot is materialized at quote time -> quote succeeds!
        t_expired = t0 + timedelta(hours=49)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t_expired)
        quote_ok = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        assert quote_ok.requested_seconds == 900

        # 4. > max_extension_seconds (901 > 900) rejected, never shortened
        with pytest.raises(ConflictError) as exc_over:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=901,
                idempotency_key=str(uuid4()),
            )
        assert exc_over.value.code == "DEBT_LIMIT_EXCEEDED"
        engine.dispose()

    def test_confirmation_empty_body_expiry_policy_drift_wallet_and_exposure_checks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "confirm_checks.db")
        rp_id, _ = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="paused")

        t0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)
        monkeypatch.setattr(wallet_service, "utc_now", lambda: t0)

        q1 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=600,
            idempotency_key=str(uuid4()),
        )

        # Non-empty confirmation payload rejected at service boundary
        with pytest.raises(ValidationError, match="empty body"):
            debt_service.confirm_extension_request(
                engine,
                request_id=q1.request_id,
                idempotency_key=str(uuid4()),
                payload={"requested_seconds": 120},
            )

        # Expired quote rejected (>= 300s)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(seconds=300))
        with pytest.raises(ConflictError) as exc_exp:
            debt_service.confirm_extension_request(
                engine,
                request_id=q1.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
        assert exc_exp.value.code == "EXTENSION_QUOTE_EXPIRED"

        # Fresh quote invalidated by RewardPolicy change
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(seconds=310))
        q2 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=600,
            idempotency_key=str(uuid4()),
        )
        policy_service.update_active_policy(
            engine,
            earn_ratio_numerator=3,
            earn_ratio_denominator=1,
            max_balance_seconds=10800,
            credit_expiry_seconds=172800,
            min_earning_interval_seconds=60,
            now_utc=t0 + timedelta(seconds=320),
        )
        with pytest.raises(ConflictError) as exc_pol:
            debt_service.confirm_extension_request(
                engine,
                request_id=q2.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
        assert exc_pol.value.code == "POLICY_CHANGED"

        # Fresh quote invalidated if wallet credits arrive before confirmation
        q3 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=600,
            idempotency_key=str(uuid4()),
        )
        fs_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=60)
        wallet_service.earn_credits(
            engine,
            focus_session_id=fs_id,
            policy_id=rp_id,
            requested_reward_seconds=60,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(seconds=330),
        )
        with pytest.raises(ConflictError) as exc_wal:
            debt_service.confirm_extension_request(
                engine,
                request_id=q3.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
        assert exc_wal.value.code == "EXTENSION_NOT_AVAILABLE"

        # Expire wallet credit; confirm fresh quote on paused session (stays paused, zero leases)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(hours=50))
        q4 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=600,
            idempotency_key=str(uuid4()),
        )
        confirm_key = str(uuid4())
        auth = debt_service.confirm_extension_request(
            engine,
            request_id=q4.request_id,
            idempotency_key=confirm_key,
            payload={},
        )
        assert auth.replayed is False
        assert auth.approved_seconds == 600
        assert auth.consumed_seconds == 0
        assert auth.released_seconds == 0
        assert auth.remaining_exposure_seconds == 600
        assert auth.status == "active"

        # Paused session remains paused with zero leases created
        with create_session_factory(engine)() as s:
            ent = s.get(EntertainmentSession, es_id)
            assert ent is not None and ent.status == "paused"
            assert s.execute(select(EntertainmentSessionLease)).scalars().all() == []

        # Permanent confirm replay works even after 7d cache deletion and quote expiry
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(hours=200))
        with immediate_transaction(engine) as s:
            s.execute(text("DELETE FROM idempotency_records"))
        replayed = debt_service.confirm_extension_request(
            engine,
            request_id=q4.request_id,
            idempotency_key=confirm_key,
            payload={},
        )
        assert replayed.replayed is True
        assert replayed.authorization_id == auth.authorization_id

        # Same request + different key -> INVALID_STATE_TRANSITION
        with pytest.raises(ConflictError) as exc_diff_key:
            debt_service.confirm_extension_request(
                engine,
                request_id=q4.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
        assert exc_diff_key.value.code == "INVALID_STATE_TRANSITION"

        # Same confirm key + different request -> IDEMPOTENCY_KEY_CONFLICT
        with pytest.raises(ConflictError) as exc_reuse:
            debt_service.confirm_extension_request(
                engine,
                request_id=q3.request_id,
                idempotency_key=confirm_key,
                payload={},
            )
        assert exc_reuse.value.code == "IDEMPOTENCY_KEY_CONFLICT"
        engine.dispose()

    def test_exposure_cap_enforced_across_quote_and_confirm_up_to_3600(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "cap_3600.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # Accumulate 3400s debt across 4 consumed 850s authorizations (all within 3600)
        seq = 1
        for _ in range(4):
            q = debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=850,
                idempotency_key=str(uuid4()),
            )
            auth = debt_service.confirm_extension_request(
                engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
            )
            # Consume 850s across 30s leases
            rem = 850
            while rem > 0:
                chunk = min(30, rem)
                lease = debt_service.issue_extension_lease(
                    engine,
                    entertainment_session_id=es_id,
                    extension_authorization_id=auth.authorization_id,
                    sequence_number=seq,
                    requested_seconds=chunk,
                    idempotency_key=str(uuid4()),
                )
                seq += 1
                debt_service.settle_extension_lease_report(
                    engine,
                    lease_id=lease.lease_id,
                    reported_active_seconds=chunk,
                    idempotency_key=str(uuid4()),
                )
                rem -= chunk

        # Outstanding debt is 3400; 201s exceeds 3600 cap; 200s succeeds
        with pytest.raises(ConflictError) as exc_cap:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=201,
                idempotency_key=str(uuid4()),
            )
        assert exc_cap.value.code == "DEBT_LIMIT_EXCEEDED"

        q_last = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=200,
            idempotency_key=str(uuid4()),
        )
        assert q_last.quoted_outstanding_debt_seconds == 3600
        auth_last = debt_service.confirm_extension_request(
            engine, request_id=q_last.request_id, idempotency_key=str(uuid4()), payload={}
        )
        assert auth_last.remaining_exposure_seconds == 200
        engine.dispose()


class TestExtensionLeasesReportsReconciliationAndLifecycle:
    def test_partial_usage_900_to_18_and_882_zero_report_and_release_revoke(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "partial_accounting.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 11, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # Ensure issue_extension_lease_in_tx does not accept caller-supplied timestamp params
        sig = py_inspect.signature(debt_service.issue_extension_lease_in_tx)
        assert "now_utc" not in sig.parameters
        assert "issued_at" not in sig.parameters
        assert "expires_at" not in sig.parameters

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )

        # Lease #1: 30s issued using trusted clock
        lease1 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        assert lease1.issued_at == t0
        assert lease1.expires_at == t0 + timedelta(seconds=30)

        # Zero credit lot reservations created for extension lease
        with create_session_factory(engine)() as s:
            assert s.execute(select(CreditLotReservation)).scalars().all() == []

        # Settle Lease #1 with 18s -> DebtLot(18s), auth remains active with 882s exposure
        rep1_key = str(uuid4())
        settle1 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease1.lease_id,
            reported_active_seconds=18,
            idempotency_key=rep1_key,
        )
        assert settle1.settlement_outcome == "settled_debt"
        assert settle1.debt_lot_id is not None
        assert settle1.authorization_status == "active"
        assert settle1.authorization_consumed_seconds == 18
        assert settle1.remaining_exposure_seconds == 882
        assert settle1.outstanding_debt_seconds == 18

        # Lease #2: 30s settled with 0s -> settled_zero, zero debt lot, 18s/882s unchanged
        lease2 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        rep2_key = str(uuid4())
        settle2 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease2.lease_id,
            reported_active_seconds=0,
            idempotency_key=rep2_key,
        )
        assert settle2.settlement_outcome == "settled_zero"
        assert settle2.debt_lot_id is None
        assert settle2.authorization_status == "active"
        assert settle2.authorization_consumed_seconds == 18
        assert settle2.remaining_exposure_seconds == 882
        assert settle2.outstanding_debt_seconds == 18

        # Permanent replay after 7d cache deletion works for both settled_debt and settled_zero
        with immediate_transaction(engine) as s:
            s.execute(text("DELETE FROM idempotency_records"))

        replay1 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease1.lease_id,
            reported_active_seconds=18,
            idempotency_key=rep1_key,
        )
        assert replay1.replayed is True
        assert replay1.debt_lot_id == settle1.debt_lot_id

        replay2 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease2.lease_id,
            reported_active_seconds=0,
            idempotency_key=rep2_key,
        )
        assert replay2.replayed is True
        assert replay2.debt_lot_id is None

        # Conflicting report replays
        with pytest.raises(ConflictError) as exc_diff_secs:
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease1.lease_id,
                reported_active_seconds=19,
                idempotency_key=rep1_key,
            )
        assert exc_diff_secs.value.code == "IDEMPOTENCY_KEY_CONFLICT"

        with pytest.raises(ConflictError) as exc_diff_key:
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease1.lease_id,
                reported_active_seconds=18,
                idempotency_key=str(uuid4()),
            )
        assert exc_diff_key.value.code == "INVALID_STATE_TRANSITION"

        # Fresh unsettled lease reusing rep1_key -> IDEMPOTENCY_KEY_CONFLICT
        lease3 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=3,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        with pytest.raises(ConflictError) as exc_reuse_key:
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease3.lease_id,
                reported_active_seconds=0,
                idempotency_key=rep1_key,
            )
        assert exc_reuse_key.value.code == "IDEMPOTENCY_KEY_CONFLICT"

        # Settle lease3 with 0s so no unsettled lease blocks release
        debt_service.settle_extension_lease_report(
            engine,
            lease_id=lease3.lease_id,
            reported_active_seconds=0,
            idempotency_key=str(uuid4()),
        )

        # Release remaining 882s unused exposure -> released, zero extra debt, approved stays 900
        released = debt_service.release_extension_authorization(
            engine, authorization_id=auth.authorization_id
        )
        assert released.status == "released"
        assert released.approved_seconds == 900
        assert released.consumed_seconds == 18
        assert released.released_seconds == 882
        assert released.remaining_exposure_seconds == 0
        assert released.released_at is not None
        assert released.resolved_at is not None
        assert released.revocation_reason is None

        # Repeated release or revoke on terminal authorization fails cleanly
        with pytest.raises(ConflictError) as exc_rel:
            debt_service.release_extension_authorization(
                engine, authorization_id=auth.authorization_id
            )
        assert exc_rel.value.code == "INVALID_STATE_TRANSITION"

        with pytest.raises(ConflictError) as exc_rev:
            debt_service.revoke_extension_authorization(
                engine,
                authorization_id=auth.authorization_id,
                revocation_reason="late_revoke",
            )
        assert exc_rev.value.code == "INVALID_STATE_TRANSITION"

        # Cannot issue lease against released authorization
        with pytest.raises(ConflictError) as exc_iss:
            debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=4,
                requested_seconds=10,
                idempotency_key=str(uuid4()),
            )
        assert exc_iss.value.code == "EXTENSION_NOT_AVAILABLE"

        # New quote + confirm + revoke with blank reason rejected, valid reason succeeds
        q2 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=120,
            idempotency_key=str(uuid4()),
        )
        auth2 = debt_service.confirm_extension_request(
            engine, request_id=q2.request_id, idempotency_key=str(uuid4()), payload={}
        )
        with pytest.raises(ValidationError, match="non-empty"):
            debt_service.revoke_extension_authorization(
                engine,
                authorization_id=auth2.authorization_id,
                revocation_reason="   ",
            )
        revoked2 = debt_service.revoke_extension_authorization(
            engine,
            authorization_id=auth2.authorization_id,
            revocation_reason="  user_cancelled_extension  ",
        )
        assert revoked2.status == "revoked"
        assert revoked2.released_seconds == 120
        assert revoked2.consumed_seconds == 0
        assert revoked2.revocation_reason == "user_cancelled_extension"

        with create_session_factory(engine)() as s:
            snap = debt_service.get_debt_ledger_snapshot(s, now_utc=t0)
            assert snap.outstanding_debt_seconds == 18
            assert snap.active_extension_exposure_seconds == 0
        engine.dispose()

    def test_domain_segregation_unsettled_missing_and_lease_bounds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "segregation_missing.db")
        rp_id, _ = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")
        fs_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=60)

        t0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)
        monkeypatch.setattr(wallet_service, "utc_now", lambda: t0)

        # Create wallet lease and verify settle_extension_lease_report rejects it
        wallet_service.earn_credits(
            engine,
            focus_session_id=fs_id,
            policy_id=rp_id,
            requested_reward_seconds=60,
            idempotency_key=str(uuid4()),
            now_utc=t0,
        )
        w_lease = wallet_service.reserve_credits_for_lease(
            engine,
            entertainment_session_id=es_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        with pytest.raises(ConflictError) as exc_seg:
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=w_lease.lease_id,
                reported_active_seconds=10,
                idempotency_key=str(uuid4()),
            )
        assert exc_seg.value.code == "INVALID_STATE_TRANSITION"

        # Consume remaining wallet balance and expire
        wallet_service.settle_lease_reservation(
            engine,
            lease_id=w_lease.lease_id,
            reported_active_seconds=30,
            idempotency_key=str(uuid4()),
            now_utc=t0 + timedelta(seconds=30),
        )
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0 + timedelta(hours=50))

        # Quote & confirm 25s (< 30s policy lease max)
        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=25,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )

        # > policy max_lease_seconds (31 > 30) -> ValidationError
        with pytest.raises(ValidationError, match="max_lease_seconds"):
            debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=2,
                requested_seconds=31,
                idempotency_key=str(uuid4()),
            )

        # > remaining exposure (26 > 25) -> DEBT_LIMIT_EXCEEDED
        with pytest.raises(ConflictError) as exc_rem:
            debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=2,
                requested_seconds=26,
                idempotency_key=str(uuid4()),
            )
        assert exc_rem.value.code == "DEBT_LIMIT_EXCEEDED"

        # Valid 25s lease -> mark unsettled_missing -> creates ZERO debt
        ext_lease = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=25,
            idempotency_key=str(uuid4()),
        )
        wallet_service.mark_lease_unsettled_missing(
            engine, lease_id=ext_lease.lease_id, now_utc=t0 + timedelta(hours=51)
        )
        with create_session_factory(engine)() as s:
            assert debt_service.calculate_outstanding_debt_seconds(s) == 0
            assert debt_service.calculate_active_extension_exposure_seconds(s) == 25

        # Release blocked while unsettled_missing lease exists
        with pytest.raises(ConflictError) as exc_unrec:
            debt_service.release_extension_authorization(
                engine, authorization_id=auth.authorization_id
            )
        assert exc_unrec.value.code == "LEASE_UNRECONCILED"

        # Usage exceeding authorized_seconds (26 > 25) rejected
        with pytest.raises(ValidationError, match="authorized_seconds"):
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=ext_lease.lease_id,
                reported_active_seconds=26,
                idempotency_key=str(uuid4()),
            )

        # Late valid report (25s) settles cleanly and transitions auth to 'consumed'
        settled = debt_service.settle_extension_lease_report(
            engine,
            lease_id=ext_lease.lease_id,
            reported_active_seconds=25,
            idempotency_key=str(uuid4()),
        )
        assert settled.authorization_status == "consumed"
        assert settled.remaining_exposure_seconds == 0
        assert settled.outstanding_debt_seconds == 25
        with create_session_factory(engine)() as s:
            stored_auth = s.get(ExtensionAuthorization, auth.authorization_id)
            assert stored_auth is not None
            assert stored_auth.released_seconds == 0
            assert stored_auth.released_at is None
            assert stored_auth.resolved_at is not None
        engine.dispose()

    def test_corrupted_consumed_counter_fails_closed_without_repair(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "reconcile_fail_closed.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 13, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=300,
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
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )
        s1 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=l1.lease_id,
            reported_active_seconds=15,
            idempotency_key=str(uuid4()),
        )
        l2 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )

        # Deliberately corrupt consumed_seconds (15 -> 10) while DebtLot remains 15
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE extension_authorizations SET consumed_seconds = 10 "
                    "WHERE id = :id"
                ),
                {"id": auth.authorization_id.hex},
            )

        # Settlement, lease issuance, release, and revocation ALL fail closed
        with pytest.raises(InternalError, match="reconciliation failed"):
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=l2.lease_id,
                reported_active_seconds=10,
                idempotency_key=str(uuid4()),
            )
        with pytest.raises(InternalError, match="reconciliation failed"):
            debt_service.release_extension_authorization(
                engine, authorization_id=auth.authorization_id
            )
        with pytest.raises(InternalError, match="reconciliation failed"):
            debt_service.revoke_extension_authorization(
                engine,
                authorization_id=auth.authorization_id,
                revocation_reason="cleanup",
            )

        # Verify evidence preserved untouched (no silent repair, no fabricated debt)
        with create_session_factory(engine)() as s:
            stored_auth = s.get(ExtensionAuthorization, auth.authorization_id)
            assert stored_auth is not None
            assert stored_auth.consumed_seconds == 10
            assert stored_auth.status == "active"
            lots = s.execute(select(DebtLot)).scalars().all()
            assert len(lots) == 1
            assert lots[0].id == s1.debt_lot_id and lots[0].amount_seconds == 15
            stored_l2 = s.get(EntertainmentSessionLease, l2.lease_id)
            assert stored_l2 is not None and stored_l2.status == "active"
        engine.dispose()

    def test_atomic_rollback_on_debt_lot_creation_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "atomic_rollback.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 13, 30, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=300,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )
        lease = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=1,
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )

        def _boom(_session, _lot):
            raise RuntimeError("simulated debt_lot failure")

        monkeypatch.setattr(debt_repository, "create_debt_lot", _boom)

        with pytest.raises(RuntimeError, match="simulated debt_lot failure"):
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease.lease_id,
                reported_active_seconds=12,
                idempotency_key=str(uuid4()),
            )

        with create_session_factory(engine)() as s:
            stored_lease = s.get(EntertainmentSessionLease, lease.lease_id)
            stored_auth = s.get(ExtensionAuthorization, auth.authorization_id)
            assert stored_lease is not None and stored_lease.status == "active"
            assert stored_auth is not None and stored_auth.consumed_seconds == 0
            assert s.execute(select(EntertainmentLeaseReport)).scalars().all() == []
            assert s.execute(select(DebtLot)).scalars().all() == []
        engine.dispose()


class TestDebtLedgerFIFOAndConcurrency:
    def test_fifo_ordering_equal_timestamps_and_non_expiring_debt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "fifo_debt.db")
        rp_id, _ = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")
        fs_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=100)

        t_old = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t_old)

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )

        # Create 3 debt lots at the EXACT SAME timestamp t_old -> tie-break by id ASC
        lot_ids: list[UUID] = []
        for seq, amt in ((1, 10), (2, 20), (3, 30)):
            l = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=seq,
                requested_seconds=amt,
                idempotency_key=str(uuid4()),
            )
            res = debt_service.settle_extension_lease_report(
                engine,
                lease_id=l.lease_id,
                reported_active_seconds=amt,
                idempotency_key=str(uuid4()),
            )
            assert res.debt_lot_id is not None
            lot_ids.append(res.debt_lot_id)

        # Seed a partial repayment against the smallest-UUID lot via flush-only repository
        with immediate_transaction(engine) as s:
            sorted_ids = sorted(lot_ids)
            settlement = FocusRewardSettlement(
                focus_session_id=fs_id,
                gross_reward_seconds=5,
                debt_repaid_seconds=5,
                wallet_requested_seconds=0,
                wallet_granted_seconds=0,
                cap_forfeited_seconds=0,
                created_at=t_old + timedelta(days=20),
            )
            debt_repository.create_focus_reward_settlement(s, settlement)
            debt_repository.create_debt_repayment_allocation(
                s,
                DebtRepaymentAllocation(
                    settlement_id=settlement.id,
                    debt_lot_id=sorted_ids[0],
                    seconds_repaid=5,
                    created_at=t_old + timedelta(days=20),
                ),
            )

        # 30 days later: debt never expires, open lots ordered by (created_at ASC, id ASC)
        t_future = t_old + timedelta(days=30)
        with create_session_factory(engine)() as s:
            snap = debt_service.get_debt_ledger_snapshot(s, now_utc=t_future)
            assert snap.outstanding_debt_seconds == 55
            assert snap.active_extension_exposure_seconds == 840
            assert snap.total_debt_and_exposure_seconds == 895
            assert snap.remaining_debt_capacity_seconds == 3600 - 895
            assert [lot.debt_lot_id for lot in snap.open_debt_lots] == sorted(lot_ids)
            assert snap.open_debt_lots[0].repaid_seconds == 5
            assert snap.open_debt_lots[0].remaining_seconds == snap.open_debt_lots[0].amount_seconds - 5
        engine.dispose()

    def test_concurrent_confirmations_and_lease_settlements_serialize_safely(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrent_debt.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url, busy_timeout_ms=5000)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 14, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # 1. 4 distinct quotes -> 4 threads race confirm -> strictly 1 confirms, 3 fail 409
        quotes = [
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es_id,
                requested_seconds=300,
                idempotency_key=str(uuid4()),
            )
            for _ in range(4)
        ]

        barrier = Barrier(4)

        def _race_confirm(req_id: UUID):
            worker = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                return debt_service.confirm_extension_request(
                    worker,
                    request_id=req_id,
                    idempotency_key=str(uuid4()),
                    payload={},
                )
            except ConflictError as exc:
                return exc.code
            finally:
                worker.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = [f.result() for f in [pool.submit(_race_confirm, q.request_id) for q in quotes]]

        wins = [o for o in outcomes if isinstance(o, debt_service.ExtensionAuthorizationResult)]
        losses = [o for o in outcomes if isinstance(o, str)]
        assert len(wins) == 1
        assert losses == ["EXTENSION_NOT_AVAILABLE"] * 3
        auth_id = wins[0].authorization_id

        # 2. 4 threads race issue_extension_lease -> strictly 1 succeeds, 3 fail 409
        barrier2 = Barrier(4)

        def _race_issue(seq_num: int):
            worker = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier2.wait(timeout=10)
                return debt_service.issue_extension_lease(
                    worker,
                    entertainment_session_id=es_id,
                    extension_authorization_id=auth_id,
                    sequence_number=seq_num,
                    requested_seconds=30,
                    idempotency_key=str(uuid4()),
                )
            except ConflictError as exc:
                return exc.code
            finally:
                worker.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            lease_outcomes = [
                f.result() for f in [pool.submit(_race_issue, i + 1) for i in range(4)]
            ]
        lease_wins = [o for o in lease_outcomes if isinstance(o, debt_service.ExtensionLeaseResult)]
        lease_losses = [o for o in lease_outcomes if isinstance(o, str)]
        assert len(lease_wins) == 1
        assert lease_losses == ["LEASE_UNRECONCILED"] * 3
        lease_id = lease_wins[0].lease_id

        # 3. 4 threads race settle_extension_lease_report with SAME key -> 1 DebtLot, 3 replays
        same_rep_key = str(uuid4())
        barrier3 = Barrier(4)

        def _race_settle():
            worker = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier3.wait(timeout=10)
                return debt_service.settle_extension_lease_report(
                    worker,
                    lease_id=lease_id,
                    reported_active_seconds=20,
                    idempotency_key=same_rep_key,
                )
            finally:
                worker.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            settle_outcomes = [f.result() for f in [pool.submit(_race_settle) for _ in range(4)]]

        fresh = [r for r in settle_outcomes if not r.replayed]
        replayed = [r for r in settle_outcomes if r.replayed]
        assert len(fresh) == 1
        assert len(replayed) == 3
        assert len({r.debt_lot_id for r in settle_outcomes}) == 1

        with create_session_factory(engine)() as s:
            assert len(s.execute(select(DebtLot)).scalars().all()) == 1
            stored_auth = s.get(ExtensionAuthorization, auth_id)
            assert stored_auth is not None and stored_auth.consumed_seconds == 20

        # 4. 4 threads race settle_extension_lease_report with DISTINCT keys -> strictly 1 settles, 3 fail 409
        lease2 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth_id,
            sequence_number=5,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        barrier4 = Barrier(4)

        def _race_distinct_settle(rep_key: str):
            worker = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier4.wait(timeout=10)
                return debt_service.settle_extension_lease_report(
                    worker,
                    lease_id=lease2.lease_id,
                    reported_active_seconds=15,
                    idempotency_key=rep_key,
                )
            except ConflictError as exc:
                return exc.code
            finally:
                worker.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            distinct_outcomes = [
                f.result() for f in [pool.submit(_race_distinct_settle, str(uuid4())) for _ in range(4)]
            ]
        d_wins = [o for o in distinct_outcomes if isinstance(o, debt_service.ExtensionLeaseSettlementResult)]
        d_losses = [o for o in distinct_outcomes if isinstance(o, str)]
        assert len(d_wins) == 1
        assert d_losses == ["INVALID_STATE_TRANSITION"] * 3

        with create_session_factory(engine)() as s:
            assert len(s.execute(select(DebtLot)).scalars().all()) == 2
            stored_auth = s.get(ExtensionAuthorization, auth_id)
            assert stored_auth is not None and stored_auth.consumed_seconds == 35
        engine.dispose()


class TestPR16ReviewRegressions:
    def test_quote_separates_cap_projection_from_resulting_debt_repayment_estimate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review #1: cap projection (100+200+300=600) vs resulting debt (100+300=400)."""
        db_url = _setup_migrated_db(tmp_path, "quote_sep_calc.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)

        t0 = datetime(2026, 12, 22, 15, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # Session 1 accumulates 100s outstanding debt + 200s active extension exposure, then closes.
        es1_id = _seed_entertainment_session(engine, status="active", label="Session1")
        q_debt = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es1_id,
            requested_seconds=100,
            idempotency_key=str(uuid4()),
        )
        auth_debt = debt_service.confirm_extension_request(
            engine, request_id=q_debt.request_id, idempotency_key=str(uuid4()), payload={}
        )
        rem = 100
        seq = 1
        while rem > 0:
            take = min(30, rem)
            lease = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es1_id,
                extension_authorization_id=auth_debt.authorization_id,
                sequence_number=seq,
                requested_seconds=take,
                idempotency_key=str(uuid4()),
            )
            seq += 1
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=lease.lease_id,
                reported_active_seconds=take,
                idempotency_key=str(uuid4()),
            )
            rem -= take

        q_exp = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es1_id,
            requested_seconds=200,
            idempotency_key=str(uuid4()),
        )
        debt_service.confirm_extension_request(
            engine, request_id=q_exp.request_id, idempotency_key=str(uuid4()), payload={}
        )
        with immediate_transaction(engine) as s:
            ent1 = s.get(EntertainmentSession, es1_id)
            assert ent1 is not None
            ent1.status = "completed"
            ent1.ended_at = t0

        # Session 2 requests 300s while debt=100 and active_exposure=200.
        es2_id = _seed_entertainment_session(engine, status="active", label="Session2")

        # First verify debt-cap projection = 100 + 200 + 300 = 600 triggers DEBT_LIMIT_EXCEEDED if cap is 599
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE entertainment_policies "
                    "SET max_extension_seconds = 400, max_outstanding_debt_seconds = 599 "
                    "WHERE is_active = 1"
                )
            )
        with pytest.raises(ConflictError) as exc_cap:
            debt_service.create_extension_quote(
                engine,
                entertainment_session_id=es2_id,
                requested_seconds=300,
                idempotency_key=str(uuid4()),
            )
        assert exc_cap.value.code == "DEBT_LIMIT_EXCEEDED"
        assert exc_cap.value.details["projected_debt_and_exposure_seconds"] == 600

        # Restore cap to 600 -> exact boundary passes, and repayment estimate uses 400 (not 600)
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE entertainment_policies "
                    "SET max_extension_seconds = 600, max_outstanding_debt_seconds = 600 "
                    "WHERE is_active = 1"
                )
            )

        quote = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es2_id,
            requested_seconds=300,
            idempotency_key=str(uuid4()),
        )
        assert quote.quoted_outstanding_debt_seconds == 400
        # Default reward policy is 2:1 -> ceil(400 / 2) = 200 (whereas 600 would yield 300)
        assert quote.quoted_productive_repayment_seconds == 200

        # Creating the quote did not create debt or additional exposure
        with create_session_factory(engine)() as s:
            snap = debt_service.get_debt_ledger_snapshot(s, now_utc=t0)
            assert snap.outstanding_debt_seconds == 100
            assert snap.active_extension_exposure_seconds == 200
        engine.dispose()

    def test_debt_ledger_reads_fail_closed_on_over_repayment_corruption(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review #2: over-repaid debt lot and aggregate over-repayment fail closed."""
        db_url = _setup_migrated_db(tmp_path, "over_repay_corrupt.db")
        rp_id, _ = _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")
        fs1_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=120)
        fs2_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=120)

        t0 = datetime(2026, 12, 22, 15, 30, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # Create DebtLot of 100s (across 4 leases: 30, 30, 30, 10 -> wait, use 2 lots: 100s via raw or 30s+200s!)
        # Actually, we need ONE debt lot with amount_seconds = 100 -> create 100s policy lease or raw DebtLot?
        # Let's temporarily allow 100s lease via policy or create 100s authorization + 100s DebtLot cleanly:
        with immediate_transaction(engine) as s:
            s.execute(
                text(
                    "UPDATE entertainment_policies SET max_lease_seconds = 100 WHERE is_active = 1"
                )
            )
        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=250,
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
            requested_seconds=100,
            idempotency_key=str(uuid4()),
        )
        s1 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=l1.lease_id,
            reported_active_seconds=100,
            idempotency_key=str(uuid4()),
        )
        assert s1.debt_lot_id is not None

        # Also create a second healthy lot (100s) so aggregate debt >= total repaid initially (200 >= 120),
        # proving per-lot over-repayment is caught even when aggregate total is positive!
        l2 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=100,
            idempotency_key=str(uuid4()),
        )
        s2 = debt_service.settle_extension_lease_report(
            engine,
            lease_id=l2.lease_id,
            reported_active_seconds=100,
            idempotency_key=str(uuid4()),
        )
        assert s2.debt_lot_id is not None

        # Corrupt lot 1 with two repayment allocations totaling 120 > 100
        with immediate_transaction(engine) as s:
            set1 = FocusRewardSettlement(
                focus_session_id=fs1_id,
                gross_reward_seconds=70,
                debt_repaid_seconds=70,
                wallet_requested_seconds=0,
                wallet_granted_seconds=0,
                cap_forfeited_seconds=0,
                created_at=t0,
            )
            set2 = FocusRewardSettlement(
                focus_session_id=fs2_id,
                gross_reward_seconds=50,
                debt_repaid_seconds=50,
                wallet_requested_seconds=0,
                wallet_granted_seconds=0,
                cap_forfeited_seconds=0,
                created_at=t0,
            )
            debt_repository.create_focus_reward_settlement(s, set1)
            debt_repository.create_focus_reward_settlement(s, set2)
            debt_repository.create_debt_repayment_allocation(
                s,
                DebtRepaymentAllocation(
                    settlement_id=set1.id,
                    debt_lot_id=s1.debt_lot_id,
                    seconds_repaid=70,
                    created_at=t0,
                ),
            )
            debt_repository.create_debt_repayment_allocation(
                s,
                DebtRepaymentAllocation(
                    settlement_id=set2.id,
                    debt_lot_id=s1.debt_lot_id,
                    seconds_repaid=50,
                    created_at=t0,
                ),
            )

        # FIFO open-lot listing and debt ledger snapshot MUST fail closed (no clamping or omission)
        with create_session_factory(engine)() as s:
            with pytest.raises(InternalError, match="exceed granted amount"):
                debt_repository.list_open_debt_lots_fifo(s)
            with pytest.raises(InternalError, match="exceed granted amount"):
                debt_service.list_open_debt_lots_fifo(s)
            with pytest.raises(InternalError, match="exceed granted amount"):
                debt_service.get_debt_ledger_snapshot(s, now_utc=t0)

        # Now also create aggregate corruption: delete lot 2? No, repay lot 2 by 150s so total repaid (270) > total lots (200)
        fs3_id = _seed_focus_session(engine, policy_id=rp_id, reward_seconds=150)
        with immediate_transaction(engine) as s:
            set3 = FocusRewardSettlement(
                focus_session_id=fs3_id,
                gross_reward_seconds=150,
                debt_repaid_seconds=150,
                wallet_requested_seconds=0,
                wallet_granted_seconds=0,
                cap_forfeited_seconds=0,
                created_at=t0,
            )
            debt_repository.create_focus_reward_settlement(s, set3)
            debt_repository.create_debt_repayment_allocation(
                s,
                DebtRepaymentAllocation(
                    settlement_id=set3.id,
                    debt_lot_id=s2.debt_lot_id,
                    seconds_repaid=150,
                    created_at=t0,
                ),
            )

        with create_session_factory(engine)() as s:
            with pytest.raises(InternalError, match="exceed total debt lots"):
                debt_repository.sum_outstanding_debt(s)
            with pytest.raises(InternalError, match="exceed total debt lots"):
                debt_service.calculate_outstanding_debt_seconds(s)
            # Corrupted allocations remain untouched (no automatic repair)
            alloc_sum = s.execute(
                text(
                    "SELECT SUM(seconds_repaid) FROM debt_repayment_allocations "
                    "WHERE debt_lot_id = :id"
                ),
                {"id": s1.debt_lot_id.hex},
            ).scalar_one()
            assert alloc_sum == 120
        engine.dispose()

    def test_permanent_report_replay_semantics_after_subsequent_usage_and_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review #3: replay guarantees original report/debt_lot while aggregate fields show current state."""
        db_url = _setup_migrated_db(tmp_path, "replay_semantics.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 16, 0, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )

        # Lease #1: 0s report; Lease #2: 18s report
        l0 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=1,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        k0 = str(uuid4())
        orig0 = debt_service.settle_extension_lease_report(
            engine, lease_id=l0.lease_id, reported_active_seconds=0, idempotency_key=k0
        )

        l1 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=2,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        k1 = str(uuid4())
        orig1 = debt_service.settle_extension_lease_report(
            engine, lease_id=l1.lease_id, reported_active_seconds=18, idempotency_key=k1
        )
        assert orig1.authorization_status == "active"
        assert orig1.authorization_consumed_seconds == 18
        assert orig1.remaining_exposure_seconds == 882
        assert orig1.outstanding_debt_seconds == 18

        # Consume 25s more on Lease #3, then release remaining exposure
        l2 = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth.authorization_id,
            sequence_number=3,
            requested_seconds=30,
            idempotency_key=str(uuid4()),
        )
        debt_service.settle_extension_lease_report(
            engine,
            lease_id=l2.lease_id,
            reported_active_seconds=25,
            idempotency_key=str(uuid4()),
        )
        debt_service.release_extension_authorization(
            engine, authorization_id=auth.authorization_id
        )

        # Replay both orig0 (0s) and orig1 (18s) after cache pruning
        with immediate_transaction(engine) as s:
            s.execute(text("DELETE FROM idempotency_records"))

        rep0 = debt_service.settle_extension_lease_report(
            engine, lease_id=l0.lease_id, reported_active_seconds=0, idempotency_key=k0
        )
        assert rep0.replayed is True
        assert rep0.report_id == orig0.report_id
        assert rep0.debt_lot_id is None
        assert rep0.reported_active_seconds == 0
        assert rep0.settlement_outcome == "settled_zero"
        assert rep0.authorization_status == "released"
        assert rep0.authorization_consumed_seconds == 43
        assert rep0.remaining_exposure_seconds == 0
        assert rep0.outstanding_debt_seconds == 43

        rep1 = debt_service.settle_extension_lease_report(
            engine, lease_id=l1.lease_id, reported_active_seconds=18, idempotency_key=k1
        )
        assert rep1.replayed is True
        assert rep1.report_id == orig1.report_id
        assert rep1.debt_lot_id == orig1.debt_lot_id
        assert rep1.reported_active_seconds == 18
        assert rep1.settlement_outcome == "settled_debt"
        assert rep1.authorization_status == "released"
        assert rep1.authorization_consumed_seconds == 43
        assert rep1.remaining_exposure_seconds == 0
        assert rep1.outstanding_debt_seconds == 43

        with create_session_factory(engine)() as s:
            assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 3
            assert len(s.execute(select(DebtLot)).scalars().all()) == 2
        engine.dispose()

    def test_entertainment_policy_drift_partial_release_and_revocation_lease_guards(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review #4B, #4D, #4E: EntertainmentPolicy drift, 900->100/800 release, and lease guards."""
        db_url = _setup_migrated_db(tmp_path, "drift_release_revoke.db")
        _bootstrap_policies(db_url)
        engine = build_engine(db_url)
        es_id = _seed_entertainment_session(engine, status="active")

        t0 = datetime(2026, 12, 22, 16, 30, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(debt_service, "utc_now", lambda: t0)

        # 1. EntertainmentPolicy drift between quote and confirm -> POLICY_CHANGED, zero auth created
        q_ent_drift = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        with immediate_transaction(engine) as s:
            s.execute(text("UPDATE entertainment_policies SET is_active = 0"))
            s.add(
                EntertainmentPolicy(
                    max_extension_seconds=900,
                    max_outstanding_debt_seconds=3600,
                    max_lease_seconds=30,
                    is_active=True,
                    created_at=t0 + timedelta(seconds=5),
                )
            )
        with pytest.raises(ConflictError) as exc_drift:
            debt_service.confirm_extension_request(
                engine,
                request_id=q_ent_drift.request_id,
                idempotency_key=str(uuid4()),
                payload={},
            )
        assert exc_drift.value.code == "POLICY_CHANGED"
        with create_session_factory(engine)() as s:
            assert s.execute(select(ExtensionAuthorization)).scalars().all() == []
            assert debt_service.calculate_active_extension_exposure_seconds(s) == 0

        # 2. Partial release 900s -> 100s consumed -> release 800s -> zero extra debt
        q = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=900,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request(
            engine, request_id=q.request_id, idempotency_key=str(uuid4()), payload={}
        )
        seq = 1
        for chunk in (30, 30, 30, 10):
            l = debt_service.issue_extension_lease(
                engine,
                entertainment_session_id=es_id,
                extension_authorization_id=auth.authorization_id,
                sequence_number=seq,
                requested_seconds=chunk,
                idempotency_key=str(uuid4()),
            )
            seq += 1
            debt_service.settle_extension_lease_report(
                engine,
                lease_id=l.lease_id,
                reported_active_seconds=chunk,
                idempotency_key=str(uuid4()),
            )

        released = debt_service.release_extension_authorization(
            engine, authorization_id=auth.authorization_id
        )
        assert released.approved_seconds == 900
        assert released.consumed_seconds == 100
        assert released.released_seconds == 800
        assert released.status == "released"
        with create_session_factory(engine)() as s:
            assert debt_service.calculate_outstanding_debt_seconds(s) == 100
            assert debt_service.calculate_active_extension_exposure_seconds(s) == 0

        # 3. Revocation validation + active/unsettled_missing blocking on both release & revoke
        q2 = debt_service.create_extension_quote(
            engine,
            entertainment_session_id=es_id,
            requested_seconds=300,
            idempotency_key=str(uuid4()),
        )
        auth2 = debt_service.confirm_extension_request(
            engine, request_id=q2.request_id, idempotency_key=str(uuid4()), payload={}
        )
        with pytest.raises(ValidationError, match="non-empty"):
            debt_service.revoke_extension_authorization(
                engine, authorization_id=auth2.authorization_id, revocation_reason=""
            )

        open_lease = debt_service.issue_extension_lease(
            engine,
            entertainment_session_id=es_id,
            extension_authorization_id=auth2.authorization_id,
            sequence_number=seq,
            requested_seconds=20,
            idempotency_key=str(uuid4()),
        )
        # Active lease blocks both release and revoke
        with pytest.raises(ConflictError) as exc_rel_active:
            debt_service.release_extension_authorization(
                engine, authorization_id=auth2.authorization_id
            )
        assert exc_rel_active.value.code == "LEASE_UNRECONCILED"
        with pytest.raises(ConflictError) as exc_rev_active:
            debt_service.revoke_extension_authorization(
                engine, authorization_id=auth2.authorization_id, revocation_reason="stop"
            )
        assert exc_rev_active.value.code == "LEASE_UNRECONCILED"

        # unsettled_missing lease also blocks revoke (release already tested above; verify both)
        wallet_service.mark_lease_unsettled_missing(
            engine, lease_id=open_lease.lease_id, now_utc=t0 + timedelta(minutes=1)
        )
        with pytest.raises(ConflictError) as exc_rev_missing:
            debt_service.revoke_extension_authorization(
                engine, authorization_id=auth2.authorization_id, revocation_reason="stop"
            )
        assert exc_rev_missing.value.code == "LEASE_UNRECONCILED"
        with pytest.raises(ConflictError) as exc_rel_missing:
            debt_service.release_extension_authorization(
                engine, authorization_id=auth2.authorization_id
            )
        assert exc_rel_missing.value.code == "LEASE_UNRECONCILED"
        engine.dispose()
