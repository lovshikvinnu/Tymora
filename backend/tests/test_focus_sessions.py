"""Comprehensive Stage 5 tests for focus session lifecycle, recovery, review, and invariants."""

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
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    InternalError,
    NotFoundError,
    ValidationError,
)
from app.database.session import build_engine, create_session_factory, immediate_transaction
import app.main as main_module
from app.models.entertainment import EntertainmentSession, EntertainmentSessionSegment
from app.models.focus import FocusSession, FocusSessionReviewAudit, FocusSessionSegment
from app.models.wallet import CreditLot, IdempotencyRecord, WalletTransaction
from app.services import focus_service, idempotency_service, policy_service, wallet_service
from app.services.focus_service import FocusRecoveryIntegrityError

BACKEND_DIR = Path(__file__).resolve().parents[1]

_SAFE_HEADERS = {"Host": "127.0.0.1:8000"}
_BROWSER_MUTATION_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    "X-Tymora-Request": "1",
}


def _setup_migrated_db(tmp_path: Path, name: str = "focus.db") -> str:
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
    snapshot: dict[str, list[tuple[object, ...]]] = {}
    with engine.connect() as conn:
        for table in tables:
            rows = conn.execute(text(f"SELECT * FROM {table} ORDER BY id ASC")).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
    return snapshot


def _seed_entertainment_session(engine: Engine, *, status: str = "active") -> UUID:
    now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
    with immediate_transaction(engine) as session:
        ent = EntertainmentSession(
            activity_label="YouTube",
            status=status,
            started_at=now,
            paused_at=now if status == "paused" else None,
            ended_at=now if status == "completed" else None,
            total_active_seconds=60 if status != "active" else 0,
        )
        session.add(ent)
        session.flush()
        if status == "active":
            session.add(
                EntertainmentSessionSegment(
                    entertainment_session_id=ent.id,
                    segment_index=1,
                    started_at=now,
                    ended_at=None,
                    duration_seconds=None,
                )
            )
        return ent.id


class TestFocusLifecycleAndStateMachine:
    def test_multi_segment_lifecycle_excludes_paused_time_and_grants_reward(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "lifecycle.db")
        engine = build_engine(db_url)
        try:
            default_policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)

            started = focus_service.start_focus_session(
                engine,
                title="  Stage 5 Coding  ",
                category="  coding ",
                notes="   First block  ",
                now_utc=t0,
            )
            assert started.status == "active"
            assert started.policy_id == default_policy_id
            assert started.title == "Stage 5 Coding"
            assert started.category == "coding"
            assert started.notes == "First block"
            assert started.session_mode == "manual_online"
            assert started.is_self_reported is True
            assert started.verification_status == "self_reported"
            assert started.total_active_seconds == 0
            assert len(started.segments) == 1
            assert started.segments[0].segment_index == 1
            assert started.segments[0].ended_at is None
            assert started.segments[0].duration_seconds is None

            # Work 40s then pause for 600s.
            paused = focus_service.pause_focus_session(
                engine, started.id, now_utc=t0 + timedelta(seconds=40)
            )
            assert paused.status == "paused"
            assert paused.paused_at == t0 + timedelta(seconds=40)
            assert paused.total_active_seconds == 40
            assert paused.segments[0].duration_seconds == 40

            resumed = focus_service.resume_focus_session(
                engine, started.id, now_utc=t0 + timedelta(seconds=640)
            )
            assert resumed.status == "active"
            assert resumed.paused_at is None
            assert len(resumed.segments) == 2
            assert resumed.segments[1].segment_index == 2
            assert resumed.segments[1].ended_at is None

            # Work another 50s then complete (total active = 90s; paused 600s excluded).
            complete_key = str(uuid4())
            completed = focus_service.complete_focus_session(
                engine,
                started.id,
                idempotency_key=complete_key,
                now_utc=t0 + timedelta(seconds=690),
            )
            assert completed.focus_session.status == "completed"
            assert completed.focus_session.paused_at is None
            assert completed.focus_session.ended_at == t0 + timedelta(seconds=690)
            assert completed.focus_session.total_active_seconds == 90
            assert completed.focus_session.reward_seconds_granted == 180
            assert completed.reward.raw_reward_seconds == 180
            assert completed.reward.credited_seconds == 180
            assert completed.reward.threshold_met is True
            assert completed.reward.transaction_id is not None
            assert completed.reward.credit_lot_id is not None
            assert completed.reward.available_balance_seconds == 180
        finally:
            engine.dispose()

    def test_complete_directly_from_paused_allowed_per_q1(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "paused_complete.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
            started = focus_service.start_focus_session(
                engine, title="Paused Complete", category="coding", now_utc=t0
            )
            paused = focus_service.pause_focus_session(
                engine, started.id, now_utc=t0 + timedelta(seconds=120)
            )
            assert paused.status == "paused"

            completed = focus_service.complete_focus_session(
                engine,
                started.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=500),
            )
            assert completed.focus_session.status == "completed"
            assert completed.focus_session.paused_at is None
            assert completed.focus_session.total_active_seconds == 120
            assert completed.focus_session.reward_seconds_granted == 240
            assert len(completed.focus_session.segments) == 1
        finally:
            engine.dispose()

    def test_cancel_from_active_and_paused_grants_zero_and_frees_open_slot(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "cancel.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)

            s1 = focus_service.start_focus_session(
                engine, title="Cancel Active", category="reading", now_utc=t0
            )
            c1 = focus_service.cancel_focus_session(
                engine, s1.id, now_utc=t0 + timedelta(seconds=100)
            )
            assert c1.status == "cancelled"
            assert c1.total_active_seconds == 100
            assert c1.reward_seconds_granted == 0
            assert c1.ended_at == t0 + timedelta(seconds=100)

            s2 = focus_service.start_focus_session(
                engine, title="Cancel Paused", category="reading", now_utc=t0 + timedelta(seconds=200)
            )
            focus_service.pause_focus_session(
                engine, s2.id, now_utc=t0 + timedelta(seconds=250)
            )
            c2 = focus_service.cancel_focus_session(
                engine, s2.id, now_utc=t0 + timedelta(seconds=300)
            )
            assert c2.status == "cancelled"
            assert c2.paused_at is None
            assert c2.total_active_seconds == 50
            assert c2.reward_seconds_granted == 0

            with create_session_factory(engine)() as session:
                assert session.execute(select(WalletTransaction)).scalars().all() == []
                assert session.execute(select(FocusSessionReviewAudit)).scalars().all() == []
        finally:
            engine.dispose()

    def test_single_open_session_invariant_and_invalid_state_transitions(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "transitions.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)

            active = focus_service.start_focus_session(
                engine, title="Primary", category="coding", now_utc=t0
            )

            # Second start blocked while active.
            with pytest.raises(ConflictError) as err_active:
                focus_service.start_focus_session(
                    engine, title="Second", category="coding", now_utc=t0 + timedelta(seconds=5)
                )
            assert err_active.value.code == "ACTIVE_SESSION_EXISTS"

            # Illegal transitions from active.
            with pytest.raises(ConflictError) as err_resume_active:
                focus_service.resume_focus_session(engine, active.id, now_utc=t0 + timedelta(seconds=5))
            assert err_resume_active.value.code == "INVALID_STATE_TRANSITION"

            with pytest.raises(ConflictError) as err_review_active:
                focus_service.review_focus_session(
                    engine,
                    active.id,
                    action="discard_session",
                    review_note="Invalid while active",
                    idempotency_key=str(uuid4()),
                )
            assert err_review_active.value.code == "INVALID_STATE_TRANSITION"

            # Pause, verify blocked start and blocked double-pause / review.
            focus_service.pause_focus_session(engine, active.id, now_utc=t0 + timedelta(seconds=60))
            with pytest.raises(ConflictError) as err_paused:
                focus_service.start_focus_session(
                    engine, title="Second", category="coding", now_utc=t0 + timedelta(seconds=70)
                )
            assert err_paused.value.code == "ACTIVE_SESSION_EXISTS"

            with pytest.raises(ConflictError) as err_double_pause:
                focus_service.pause_focus_session(engine, active.id, now_utc=t0 + timedelta(seconds=70))
            assert err_double_pause.value.code == "INVALID_STATE_TRANSITION"

            # Complete and verify terminal transitions fail cleanly.
            focus_service.complete_focus_session(
                engine, active.id, idempotency_key=str(uuid4()), now_utc=t0 + timedelta(seconds=80)
            )
            for op in (
                lambda: focus_service.pause_focus_session(engine, active.id),
                lambda: focus_service.resume_focus_session(engine, active.id),
                lambda: focus_service.complete_focus_session(
                    engine, active.id, idempotency_key=str(uuid4())
                ),
                lambda: focus_service.cancel_focus_session(engine, active.id),
                lambda: focus_service.review_focus_session(
                    engine,
                    active.id,
                    action="discard_session",
                    review_note="Terminal",
                    idempotency_key=str(uuid4()),
                ),
            ):
                with pytest.raises(ConflictError) as exc_info:
                    op()
                assert exc_info.value.code == "INVALID_STATE_TRANSITION"
        finally:
            engine.dispose()

    def test_start_notes_2000_char_limit_whitespace_normalization_and_mode_validation(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "start_validation.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            # 2,001 non-whitespace chars rejected -> 422.
            too_long = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={"title": "Test", "category": "coding", "notes": "n" * 2001},
            )
            assert too_long.status_code == 422
            assert too_long.json()["error"]["code"] == "VALIDATION_ERROR"

            # Invalid session_mode, blank title/category, extra key -> 422.
            for bad_body in (
                {"title": "   ", "category": "coding"},
                {"title": "Work", "category": "   "},
                {"title": "Work", "category": "coding", "session_mode": "auto"},
                {"title": "Work", "category": "coding", "extra_field": 1},
                {"title": True, "category": "coding"},
            ):
                resp = client.post(
                    "/api/v1/sessions", headers=_BROWSER_MUTATION_HEADERS, json=bad_body
                )
                assert resp.status_code == 422

            # Whitespace-only notes normalized to null; explicit manual_offline mode works.
            ok_offline = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={
                    "title": "Offline Deep Work",
                    "category": "study",
                    "notes": "   \t\n  ",
                    "session_mode": "manual_offline",
                },
            )
            assert ok_offline.status_code == 201
            body1 = ok_offline.json()
            assert body1["notes"] is None
            assert body1["session_mode"] == "manual_offline"

            cancel_resp = client.post(
                f"/api/v1/sessions/{body1['id']}/cancel", headers=_BROWSER_MUTATION_HEADERS
            )
            assert cancel_resp.status_code == 200

            # Exact 2,000-char notes accepted.
            ok_max = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={"title": "Max Notes", "category": "study", "notes": "x" * 2000},
            )
            assert ok_max.status_code == 201
            assert ok_max.json()["notes"] == "x" * 2000


class TestStartupRecoveryAndInvariants:
    def test_lifespan_recovers_active_session_preserves_paused_and_existing_needs_review(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "startup_recovery.db")
        t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)

        # Scenario A: active session open on restart -> needs_review, open segment closed cleanly.
        engine = build_engine(db_url)
        policy_service.initialize_default_policy(engine)
        started = focus_service.start_focus_session(
            engine, title="Interrupted On Restart", category="coding", now_utc=t0
        )
        engine.dispose()

        app_a = main_module.create_app(_make_settings(db_url))
        with TestClient(app_a, base_url="http://127.0.0.1:8000") as client:
            cur = client.get("/api/v1/sessions/current", headers=_SAFE_HEADERS)
            assert cur.status_code == 200
            sess = cur.json()["session"]
            assert sess["id"] == str(started.id)
            assert sess["status"] == "needs_review"
            assert sess["interruption_reason"] == "server_restart_open_segment"
            assert sess["segments"][0]["ended_at"] is not None
            assert sess["segments"][0]["duration_seconds"] == sess["total_active_seconds"]

            # Second restart preserves existing clean needs_review without crashing.
        app_a2 = main_module.create_app(_make_settings(db_url))
        with TestClient(app_a2, base_url="http://127.0.0.1:8000") as client2:
            cur2 = client2.get("/api/v1/sessions/current", headers=_SAFE_HEADERS)
            assert cur2.status_code == 200
            assert cur2.json()["session"]["status"] == "needs_review"

        # Discard, then verify paused session remains paused across restart.
        engine2 = build_engine(db_url)
        focus_service.review_focus_session(
            engine2,
            started.id,
            action="discard_session",
            review_note="Clean up after restart test",
            idempotency_key=str(uuid4()),
        )
        p_sess = focus_service.start_focus_session(
            engine2, title="Paused Across Restart", category="writing", now_utc=t0
        )
        focus_service.pause_focus_session(engine2, p_sess.id, now_utc=t0 + timedelta(seconds=90))
        engine2.dispose()

        app_b = main_module.create_app(_make_settings(db_url))
        with TestClient(app_b, base_url="http://127.0.0.1:8000") as client3:
            cur3 = client3.get("/api/v1/sessions/current", headers=_SAFE_HEADERS)
            assert cur3.status_code == 200
            assert cur3.json()["session"]["status"] == "paused"
            assert cur3.json()["session"]["total_active_seconds"] == 90

    @pytest.mark.parametrize("corrupted_status", ["paused", "needs_review", "completed"])
    def test_startup_fails_cleanly_when_non_active_session_has_open_segment(
        self, tmp_path: Path, corrupted_status: str
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, f"corrupt_{corrupted_status}.db")
        engine = build_engine(db_url)
        policy_id = policy_service.initialize_default_policy(engine)
        t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)

        with immediate_transaction(engine) as session:
            fs = FocusSession(
                policy_id=policy_id,
                title="Corrupted",
                category="coding",
                session_mode="manual_online",
                status=corrupted_status,
                started_at=t0,
                paused_at=t0 if corrupted_status == "paused" else None,
                ended_at=t0 if corrupted_status == "completed" else None,
                total_active_seconds=10,
            )
            session.add(fs)
            session.flush()
            session.add(
                FocusSessionSegment(
                    focus_session_id=fs.id,
                    segment_index=1,
                    started_at=t0,
                    ended_at=None,
                    duration_seconds=None,
                )
            )
        before_snap = _snapshot_all_tables(engine)
        engine.dispose()

        app = main_module.create_app(_make_settings(db_url))
        with pytest.raises(FocusRecoveryIntegrityError, match=corrupted_status):
            with TestClient(app, base_url="http://127.0.0.1:8000"):
                pass
        assert app.state.db_engine is None

        verify_engine = build_engine(db_url)
        assert _snapshot_all_tables(verify_engine) == before_snap
        verify_engine.dispose()

    def test_startup_fails_cleanly_when_active_session_lacks_open_segment(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "corrupt_active_no_seg.db")
        engine = build_engine(db_url)
        policy_id = policy_service.initialize_default_policy(engine)
        with immediate_transaction(engine) as session:
            session.add(
                FocusSession(
                    policy_id=policy_id,
                    title="Missing Segment",
                    category="coding",
                    session_mode="manual_online",
                    status="active",
                    total_active_seconds=0,
                )
            )
        engine.dispose()

        app = main_module.create_app(_make_settings(db_url))
        with pytest.raises(FocusRecoveryIntegrityError, match="0 open segments"):
            with TestClient(app, base_url="http://127.0.0.1:8000"):
                pass
        assert app.state.db_engine is None


class TestFourHourGuardOverflowAndReview:
    @pytest.mark.parametrize("trigger_op", ["pause", "complete", "cancel"])
    def test_four_hour_boundary_and_commit_before_409_across_pause_complete_cancel(
        self, tmp_path: Path, trigger_op: str
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, f"guard_{trigger_op}.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 6, 0, 0, tzinfo=timezone.utc)

            # Part 1: exact 14,400s succeeds normally.
            s_exact = focus_service.start_focus_session(
                engine, title="Exact 4h", category="coding", now_utc=t0
            )
            at_4h = t0 + timedelta(seconds=14_400)
            if trigger_op == "pause":
                res = focus_service.pause_focus_session(engine, s_exact.id, now_utc=at_4h)
                assert res.status == "paused"
                assert res.total_active_seconds == 14_400
                focus_service.cancel_focus_session(engine, s_exact.id, now_utc=at_4h)
            elif trigger_op == "complete":
                res_comp = focus_service.complete_focus_session(
                    engine, s_exact.id, idempotency_key=str(uuid4()), now_utc=at_4h
                )
                assert res_comp.focus_session.status == "completed"
                assert res_comp.focus_session.reward_seconds_granted == 10_800
            else:
                res_can = focus_service.cancel_focus_session(engine, s_exact.id, now_utc=at_4h)
                assert res_can.status == "cancelled"
                assert res_can.total_active_seconds == 14_400

            # Part 2: 14,401s transitions to needs_review and COMMITS despite returning 409.
            t1 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
            s_over = focus_service.start_focus_session(
                engine, title="Over 4h", category="coding", now_utc=t1
            )
            over_4h = t1 + timedelta(seconds=14_401)
            with pytest.raises(ConflictError) as exc_info:
                if trigger_op == "pause":
                    focus_service.pause_focus_session(engine, s_over.id, now_utc=over_4h)
                elif trigger_op == "complete":
                    focus_service.complete_focus_session(
                        engine, s_over.id, idempotency_key=str(uuid4()), now_utc=over_4h
                    )
                else:
                    focus_service.cancel_focus_session(engine, s_over.id, now_utc=over_4h)
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "SESSION_NEEDS_REVIEW"

            # Verify DB persisted needs_review, closed segment, and raw_elapsed_seconds baseline.
            with create_session_factory(engine)() as db_sess:
                stored = focus_service.get_focus_session_detail(db_sess, s_over.id)
                assert stored.status == "needs_review"
                assert stored.interruption_reason == "segment_exceeded_4h"
                assert stored.total_active_seconds == 14_401
                assert stored.segments[0].ended_at == over_4h
                assert stored.segments[0].duration_seconds == 14_401

            # Direct cancel on needs_review must fail per Q2-A.
            with pytest.raises(ConflictError) as err_cancel:
                focus_service.cancel_focus_session(engine, s_over.id, now_utc=over_4h)
            assert err_cancel.value.code == "SESSION_NEEDS_REVIEW"
        finally:
            engine.dispose()

    def test_valid_segment_cumulative_int32_overflow_rolls_back_with_422(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "valid_overflow.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs = FocusSession(
                    policy_id=policy_id,
                    title="Near Int32 Cap",
                    category="coding",
                    session_mode="manual_online",
                    status="active",
                    started_at=t0 - timedelta(days=1),
                    total_active_seconds=POSTGRES_INT32_MAX - 10,
                )
                session.add(fs)
                session.flush()
                session.add(
                    FocusSessionSegment(
                        focus_session_id=fs.id,
                        segment_index=1,
                        started_at=t0,
                        ended_at=None,
                        duration_seconds=None,
                    )
                )
                fs_id = fs.id

            snap_before = _snapshot_all_tables(engine)
            t_close = t0 + timedelta(seconds=60)  # Valid segment (<= 14,400s), total overflows!

            for fn in (
                lambda: focus_service.pause_focus_session(engine, fs_id, now_utc=t_close),
                lambda: focus_service.complete_focus_session(
                    engine, fs_id, idempotency_key=str(uuid4()), now_utc=t_close
                ),
                lambda: focus_service.cancel_focus_session(engine, fs_id, now_utc=t_close),
            ):
                with pytest.raises(ValidationError) as err:
                    fn()
                assert err.value.status_code == 422
                assert err.value.code == "VALIDATION_ERROR"
                assert _snapshot_all_tables(engine) == snap_before
        finally:
            engine.dispose()

    def test_extreme_interruption_clamps_bounded_review_baseline_cleanly(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "clamp_recovery.db")
        engine = build_engine(db_url)
        try:
            policy_id = policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            with immediate_transaction(engine) as session:
                fs = FocusSession(
                    policy_id=policy_id,
                    title="Prior Plus Huge Jump",
                    category="coding",
                    session_mode="manual_online",
                    status="active",
                    started_at=t0,
                    total_active_seconds=500,
                )
                session.add(fs)
                session.flush()
                session.add(
                    FocusSessionSegment(
                        focus_session_id=fs.id,
                        segment_index=1,
                        started_at=t0,
                        ended_at=None,
                        duration_seconds=None,
                    )
                )
                fs_id = fs.id

            t_far = t0 + timedelta(seconds=POSTGRES_INT32_MAX + 500)
            recovered = focus_service.recover_interrupted_focus_sessions(engine, now_utc=t_far)
            assert recovered == 1

            with create_session_factory(engine)() as db_sess:
                detail = focus_service.get_focus_session_detail(db_sess, fs_id)
                assert detail.status == "needs_review"
                assert detail.segments[0].duration_seconds == POSTGRES_INT32_MAX
                # Capped total is bounded at POSTGRES_INT32_MAX (differs from 500 + seg_duration).
                assert detail.total_active_seconds == POSTGRES_INT32_MAX

            # Review against bounded baseline works cleanly.
            reviewed = focus_service.review_focus_session(
                engine,
                fs_id,
                action="adjust_and_complete",
                approved_active_seconds=600,
                review_note="Confirmed 10 minutes before multi-year clock jump.",
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(hours=1),
            )
            assert reviewed.review_audit.raw_elapsed_seconds == POSTGRES_INT32_MAX
            assert reviewed.review_audit.approved_active_seconds == 600
            assert reviewed.focus_session.status == "completed"
            assert reviewed.focus_session.reward_seconds_granted == 1200
        finally:
            engine.dispose()

    def test_review_validation_audit_immutability_and_discard(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "review_flows.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
            s1 = focus_service.start_focus_session(
                engine, title="Review Test", category="coding", now_utc=t0
            )
            with pytest.raises(ConflictError):
                focus_service.complete_focus_session(
                    engine,
                    s1.id,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(seconds=15_000),
                )

            # Invalid review payloads rejected before mutating state.
            for kwargs in (
                {"action": "adjust_and_complete", "approved_active_seconds": 100, "review_note": "   "},
                {"action": "adjust_and_complete", "approved_active_seconds": None, "review_note": "Note"},
                {"action": "adjust_and_complete", "approved_active_seconds": -1, "review_note": "Note"},
                {"action": "adjust_and_complete", "approved_active_seconds": True, "review_note": "Note"},
                {"action": "adjust_and_complete", "approved_active_seconds": 15_001, "review_note": "Note"},
                {"action": "discard_session", "approved_active_seconds": 0, "review_note": "Note"},
                {"action": "discard_session", "approved_active_seconds": None, "review_note": ""},
            ):
                with pytest.raises(ValidationError):
                    focus_service.review_focus_session(
                        engine, s1.id, idempotency_key=str(uuid4()), **kwargs  # type: ignore[arg-type]
                    )

            # discard_session sets approved=0, total=0, cancelled, reward=0, writes audit.
            discarded = focus_service.review_focus_session(
                engine,
                s1.id,
                action="discard_session",
                review_note="Forgot timer while away.",
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=15_100),
            )
            assert discarded.focus_session.status == "cancelled"
            assert discarded.focus_session.total_active_seconds == 0
            assert discarded.focus_session.reward_seconds_granted == 0
            assert discarded.reward is None
            assert discarded.review_audit.raw_elapsed_seconds == 15_000
            assert discarded.review_audit.approved_active_seconds == 0

            # Parent FocusSession deletion blocked by FK while review audit exists.
            with pytest.raises(IntegrityError):
                with immediate_transaction(engine) as session:
                    session.execute(
                        text("DELETE FROM focus_sessions WHERE id = :fid"),
                        {"fid": s1.id.hex},
                    )
        finally:
            engine.dispose()


class TestIdempotencyAndWalletIntegration:
    def test_zero_credit_completion_permanent_protection_after_7d_cache_expiry(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "zero_credit_idem.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
            s = focus_service.start_focus_session(
                engine, title="Short Session", category="coding", now_utc=t0
            )
            comp_key = str(uuid4())
            # 59s < 60s threshold -> 0 credits, zero ledger/lot rows!
            res = focus_service.complete_focus_session(
                engine,
                s.id,
                idempotency_key=comp_key,
                now_utc=t0 + timedelta(seconds=59),
            )
            assert res.focus_session.status == "completed"
            assert res.focus_session.reward_seconds_granted == 0
            assert res.reward.credited_seconds == 0
            assert res.reward.threshold_met is False
            assert res.reward.transaction_id is None
            assert res.reward.credit_lot_id is None

            # Within 7 days: identical retry replays 200 OK.
            replay_3d = focus_service.complete_focus_session(
                engine,
                s.id,
                idempotency_key=comp_key,
                now_utc=t0 + timedelta(days=3),
            )
            assert replay_3d.focus_session.id == s.id
            assert replay_3d.reward.credited_seconds == 0

            # After 7-day cache expiry: cache row is pruned, and terminal status blocks double reward!
            after_8d = t0 + timedelta(days=8)
            with pytest.raises(ConflictError) as err_post_7d:
                focus_service.complete_focus_session(
                    engine,
                    s.id,
                    idempotency_key=comp_key,
                    now_utc=after_8d,
                )
            assert err_post_7d.value.code == "INVALID_STATE_TRANSITION"

            with create_session_factory(engine)() as db_sess:
                assert db_sess.execute(select(WalletTransaction)).scalars().all() == []
                assert db_sess.execute(select(CreditLot)).scalars().all() == []
                # Note: the 409 INVALID_STATE_TRANSITION rolled back the lookup prune;
                # subsequent write paths still prune expired records cleanly.
                assert len(db_sess.execute(select(IdempotencyRecord)).scalars().all()) == 1
        finally:
            engine.dispose()

    def test_start_optional_idempotency_7d_replay_mismatch_and_post_7d_expiry(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "start_idem.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
            start_key = str(uuid4())

            first = focus_service.start_focus_session(
                engine,
                title="Idempotent Start",
                category="coding",
                idempotency_key=start_key,
                now_utc=t0,
            )

            # Same key + same payload within 7d replays 201 result (even while session is still active!).
            replay = focus_service.start_focus_session(
                engine,
                title="Idempotent Start",
                category="coding",
                idempotency_key=start_key,
                now_utc=t0 + timedelta(seconds=30),
            )
            assert replay.id == first.id

            # Same key + mismatched payload within 7d -> 409 IDEMPOTENCY_KEY_CONFLICT.
            with pytest.raises(ConflictError) as err_mismatch:
                focus_service.start_focus_session(
                    engine,
                    title="Different Title",
                    category="coding",
                    idempotency_key=start_key,
                    now_utc=t0 + timedelta(seconds=45),
                )
            assert err_mismatch.value.code == "IDEMPOTENCY_KEY_CONFLICT"

            # Pause at t0 + 60s so segment does not exceed 4h across the 8-day jump.
            focus_service.pause_focus_session(engine, first.id, now_utc=t0 + timedelta(seconds=60))

            # After 7 days (cache expired/pruned): no permanent start-key guarantee.
            # With first session still open (paused), retrying with start_key hits ACTIVE_SESSION_EXISTS.
            after_8d = t0 + timedelta(days=8)
            with pytest.raises(ConflictError) as err_open:
                focus_service.start_focus_session(
                    engine,
                    title="Idempotent Start",
                    category="coding",
                    idempotency_key=start_key,
                    now_utc=after_8d,
                )
            assert err_open.value.code == "ACTIVE_SESSION_EXISTS"

            # Once first session is cancelled, reusing expired start_key creates a fresh session.
            focus_service.cancel_focus_session(engine, first.id, now_utc=after_8d + timedelta(seconds=5))
            second = focus_service.start_focus_session(
                engine,
                title="Idempotent Start",
                category="coding",
                idempotency_key=start_key,
                now_utc=after_8d + timedelta(seconds=10),
            )
            assert second.id != first.id
        finally:
            engine.dispose()

    def test_mid_session_policy_update_and_atomic_completion_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "policy_and_rollback.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)
            s = focus_service.start_focus_session(
                engine, title="Policy Update Mid Session", category="coding", now_utc=t0
            )
            # Update policy to 3:1 ratio and 300s cap (Stage 4 immediate reassignment).
            p2 = policy_service.update_active_policy(
                engine,
                earn_ratio_numerator=3,
                earn_ratio_denominator=1,
                max_balance_seconds=300,
                credit_expiry_seconds=3600,
                min_earning_interval_seconds=60,
                now_utc=t0 + timedelta(seconds=30),
            )

            # Simulate failure during store_cached_response -> whole completion rolls back!
            def _boom(*_args: object, **_kwargs: object) -> None:
                raise RuntimeError("cache write boom")

            monkeypatch.setattr(idempotency_service, "store_cached_response", _boom)
            with pytest.raises(RuntimeError, match="cache write boom"):
                focus_service.complete_focus_session(
                    engine,
                    s.id,
                    idempotency_key=str(uuid4()),
                    now_utc=t0 + timedelta(seconds=120),
                )

            with create_session_factory(engine)() as db_sess:
                unchanged = focus_service.get_focus_session_detail(db_sess, s.id)
                assert unchanged.status == "active"
                assert unchanged.total_active_seconds == 0
                assert unchanged.segments[0].ended_at is None
                assert db_sess.execute(select(WalletTransaction)).scalars().all() == []

            monkeypatch.undo()
            completed = focus_service.complete_focus_session(
                engine,
                s.id,
                idempotency_key=str(uuid4()),
                now_utc=t0 + timedelta(seconds=120),
            )
            # 120s * 3 = 360 raw, clamped to P2 cap 300s (forfeited 60s).
            assert completed.focus_session.policy_id == p2.id
            assert completed.reward.raw_reward_seconds == 360
            assert completed.reward.credited_seconds == 300
            assert completed.reward.forfeited_seconds == 60
        finally:
            engine.dispose()

    def test_required_idempotency_header_validation_on_complete_and_review(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "idem_headers.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            started = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={"title": "Header Check", "category": "coding"},
            ).json()
            sid = started["id"]

            # Missing Idempotency-Key -> 400 MISSING_IDEMPOTENCY_KEY.
            no_key = client.post(
                f"/api/v1/sessions/{sid}/complete", headers=_BROWSER_MUTATION_HEADERS
            )
            assert no_key.status_code == 400
            assert no_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            # Blank Idempotency-Key -> 400 MISSING_IDEMPOTENCY_KEY.
            blank_key = client.post(
                f"/api/v1/sessions/{sid}/complete",
                headers={**_BROWSER_MUTATION_HEADERS, "Idempotency-Key": "   "},
            )
            assert blank_key.status_code == 400
            assert blank_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            # Non-v4 Idempotency-Key on /review -> 422 VALIDATION_ERROR.
            bad_review_key = client.post(
                f"/api/v1/sessions/{sid}/review",
                headers={
                    **_BROWSER_MUTATION_HEADERS,
                    "Idempotency-Key": "11111111-2222-1333-8444-555555555555",
                },
                json={"action": "discard_session", "review_note": "Testing"},
            )
            assert bad_review_key.status_code == 422
            assert bad_review_key.json()["error"]["code"] == "VALIDATION_ERROR"


class TestMutualExclusionAndConcurrency:
    def test_adr010_active_entertainment_blocks_start_and_resume_while_paused_allows(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "adr010.db")
        engine = build_engine(db_url)
        try:
            policy_service.initialize_default_policy(engine)
            t0 = datetime(2026, 12, 19, 9, 0, 0, tzinfo=timezone.utc)

            # Active entertainment blocks focus start.
            ent_id = _seed_entertainment_session(engine, status="active")
            with pytest.raises(ConflictError) as err_start:
                focus_service.start_focus_session(
                    engine, title="Blocked", category="coding", now_utc=t0
                )
            assert err_start.value.code == "CONFLICTING_ACTIVE_SESSION"
            assert err_start.value.details["conflicting_entertainment_session_id"] == str(ent_id)

            # Pausing entertainment allows focus start -> pause.
            with immediate_transaction(engine) as session:
                ent = session.get(EntertainmentSession, ent_id)
                assert ent is not None
                ent.status = "paused"
                ent.paused_at = t0

            fs = focus_service.start_focus_session(
                engine, title="Allowed When Ent Paused", category="coding", now_utc=t0
            )
            focus_service.pause_focus_session(engine, fs.id, now_utc=t0 + timedelta(seconds=60))

            # Reactivating entertainment blocks focus resume.
            with immediate_transaction(engine) as session:
                ent = session.get(EntertainmentSession, ent_id)
                assert ent is not None
                ent.status = "active"
                ent.paused_at = None

            with pytest.raises(ConflictError) as err_resume:
                focus_service.resume_focus_session(engine, fs.id, now_utc=t0 + timedelta(seconds=90))
            assert err_resume.value.code == "CONFLICTING_ACTIVE_SESSION"

            # Completing entertainment allows focus resume.
            with immediate_transaction(engine) as session:
                ent = session.get(EntertainmentSession, ent_id)
                assert ent is not None
                ent.status = "completed"
                ent.ended_at = t0 + timedelta(seconds=95)

            resumed = focus_service.resume_focus_session(
                engine, fs.id, now_utc=t0 + timedelta(seconds=100)
            )
            assert resumed.status == "active"
        finally:
            engine.dispose()

    def test_concurrent_starts_and_concurrent_completions_serialize_safely(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "concurrency.db")
        boot_engine = build_engine(db_url)
        policy_service.initialize_default_policy(boot_engine)
        boot_engine.dispose()

        start_barrier = Barrier(4)
        start_engines = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(4)]
        try:
            def _try_start(idx: int) -> UUID | str:
                start_barrier.wait(timeout=10)
                try:
                    res = focus_service.start_focus_session(
                        start_engines[idx],
                        title=f"Worker {idx}",
                        category="coding",
                    )
                    return res.id
                except ConflictError as exc:
                    return exc.code

            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(_try_start, i) for i in range(4)]
                results = [f.result() for f in futures]
        finally:
            for eng in start_engines:
                eng.dispose()

        winners = [r for r in results if isinstance(r, UUID)]
        conflicts = [r for r in results if isinstance(r, str)]
        assert len(winners) == 1
        assert conflicts == ["ACTIVE_SESSION_EXISTS"] * 3
        winner_id = winners[0]

        # Backdate segment so duration >= 60s, then race 4 completions with distinct keys.
        prep_engine = build_engine(db_url)
        t_start = datetime(2026, 12, 19, 8, 0, 0, tzinfo=timezone.utc)
        t_end = t_start + timedelta(seconds=120)
        with immediate_transaction(prep_engine) as session:
            fs = session.get(FocusSession, winner_id)
            assert fs is not None
            fs.started_at = t_start
            seg = fs.segments[0]
            seg.started_at = t_start
        prep_engine.dispose()

        comp_barrier = Barrier(4)
        comp_engines = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(4)]
        try:
            def _try_complete(idx: int) -> int | str:
                comp_barrier.wait(timeout=10)
                try:
                    res = focus_service.complete_focus_session(
                        comp_engines[idx],
                        winner_id,
                        idempotency_key=str(uuid4()),
                        now_utc=t_end,
                    )
                    return res.reward.credited_seconds
                except ConflictError as exc:
                    return exc.code

            with ThreadPoolExecutor(max_workers=4) as pool:
                comp_futures = [pool.submit(_try_complete, i) for i in range(4)]
                comp_results = [f.result() for f in comp_futures]
        finally:
            for eng in comp_engines:
                eng.dispose()

        credited_runs = [r for r in comp_results if isinstance(r, int)]
        comp_conflicts = [r for r in comp_results if isinstance(r, str)]
        assert credited_runs == [240]
        assert comp_conflicts == ["INVALID_STATE_TRANSITION"] * 3

        verify_engine = build_engine(db_url)
        with create_session_factory(verify_engine)() as session:
            assert len(session.execute(select(WalletTransaction)).scalars().all()) == 1
            assert len(session.execute(select(CreditLot)).scalars().all()) == 1
        verify_engine.dispose()


class TestReadOnlyAndSecurity:
    def test_get_endpoints_are_strictly_read_only_and_route_ordering_works(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "readonly_gets.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            engine = app.state.db_engine

            # Idle /current returns 200 with session=null and server UTC as_of (Q4-A).
            snap_idle_before = _snapshot_all_tables(engine)
            idle_resp = client.get("/api/v1/sessions/current", headers=_SAFE_HEADERS)
            assert idle_resp.status_code == 200
            assert idle_resp.json()["session"] is None
            assert idle_resp.json()["as_of"].endswith("Z")
            assert _snapshot_all_tables(engine) == snap_idle_before

            # Start two sessions chronologically (cancel first, keep second open).
            s1 = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={"title": "Session One", "category": "coding"},
            ).json()
            client.post(
                f"/api/v1/sessions/{s1['id']}/cancel", headers=_BROWSER_MUTATION_HEADERS
            )
            s2 = client.post(
                "/api/v1/sessions",
                headers=_BROWSER_MUTATION_HEADERS,
                json={"title": "Session Two", "category": "reading"},
            ).json()

            # Snapshot before read-only GET suite.
            snap_before = _snapshot_all_tables(engine)

            current_resp = client.get("/api/v1/sessions/current", headers=_SAFE_HEADERS)
            assert current_resp.status_code == 200
            assert current_resp.json()["session"]["id"] == s2["id"]

            detail_resp = client.get(f"/api/v1/sessions/{s1['id']}", headers=_SAFE_HEADERS)
            assert detail_resp.status_code == 200
            assert detail_resp.json()["status"] == "cancelled"

            list_all = client.get("/api/v1/sessions", headers=_SAFE_HEADERS).json()
            assert list_all["total"] == 2
            assert [item["id"] for item in list_all["items"]] == [s2["id"], s1["id"]]

            list_filtered = client.get(
                "/api/v1/sessions?status=active&category=reading&limit=1&offset=0",
                headers=_SAFE_HEADERS,
            ).json()
            assert list_filtered["total"] == 1
            assert list_filtered["items"][0]["id"] == s2["id"]

            assert _snapshot_all_tables(engine) == snap_before

            # Valid nonexistent UUIDv4 -> 404 SESSION_NOT_FOUND.
            not_found = client.get(f"/api/v1/sessions/{uuid4()}", headers=_SAFE_HEADERS)
            assert not_found.status_code == 404
            assert not_found.json()["error"]["code"] == "SESSION_NOT_FOUND"

    @pytest.mark.parametrize(
        "bad_id",
        [
            "not-a-uuid",
            "11111111-2222-1333-8444-555555555555",
            " 11111111-2222-4333-8444-555555555555",
            "{11111111-2222-4333-8444-555555555555}",
        ],
    )
    def test_invalid_session_id_rejected_before_opening_transaction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_id: str
    ) -> None:
        db_url = _setup_migrated_db(tmp_path, "bad_uuid.db")
        engine = build_engine(db_url)
        try:
            def _never_open_tx(_eng: Engine) -> object:
                raise AssertionError("immediate_transaction must not be called for invalid session_id")

            monkeypatch.setattr(focus_service, "immediate_transaction", _never_open_tx)

            for fn in (
                lambda: focus_service.pause_focus_session(engine, bad_id),
                lambda: focus_service.resume_focus_session(engine, bad_id),
                lambda: focus_service.complete_focus_session(
                    engine, bad_id, idempotency_key=str(uuid4())
                ),
                lambda: focus_service.cancel_focus_session(engine, bad_id),
                lambda: focus_service.review_focus_session(
                    engine,
                    bad_id,
                    action="discard_session",
                    review_note="Bad ID",
                    idempotency_key=str(uuid4()),
                ),
            ):
                with pytest.raises(ValidationError) as err:
                    fn()
                assert err.value.status_code == 422
                assert err.value.code == "VALIDATION_ERROR"
        finally:
            engine.dispose()

    def test_security_middleware_protects_sessions_endpoints(self, tmp_path: Path) -> None:
        db_url = _setup_migrated_db(tmp_path, "security.db")
        app = main_module.create_app(_make_settings(db_url))

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            no_csrf = client.post(
                "/api/v1/sessions",
                headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:5173"},
                json={"title": "Blocked", "category": "coding"},
            )
            assert no_csrf.status_code == 403

            bad_host = client.get("/api/v1/sessions/current", headers={"Host": "evil.example"})
            assert bad_host.status_code == 403

            bad_method = client.request(
                "PROPFIND", "/api/v1/sessions", headers=_BROWSER_MUTATION_HEADERS
            )
            assert bad_method.status_code == 405

    def test_service_validation_errors_and_tymora_error_envelope_are_json_safe(
        self, tmp_path: Path
    ) -> None:
        import json

        from app.core.exceptions import error_envelope

        db_url = _setup_migrated_db(tmp_path, "service_err_json.db")
        engine = build_engine(db_url)
        try:
            with pytest.raises(ValidationError) as start_err:
                focus_service.start_focus_session(
                    engine,
                    title="Valid",
                    category="coding",
                    notes="n" * 2001,
                )
            start_serialized = json.dumps(
                error_envelope(
                    start_err.value.code,
                    start_err.value.message,
                    start_err.value.details,
                )
            )
            start_payload = json.loads(start_serialized)
            assert "notes must be at most 2000 characters" in str(start_payload)

            with pytest.raises(ValidationError) as review_err:
                focus_service.review_focus_session(
                    engine,
                    uuid4(),
                    action="discard_session",
                    review_note="   ",
                    approved_active_seconds=0,
                    idempotency_key=str(uuid4()),
                )
            review_serialized = json.dumps(
                error_envelope(
                    review_err.value.code,
                    review_err.value.message,
                    review_err.value.details,
                )
            )
            review_payload = json.loads(review_serialized)
            assert "review_note must not be empty" in str(review_payload)
        finally:
            engine.dispose()

        # Verify FastAPI's TymoraError exception handler also safely serializes raw BaseException ctx values.
        app = main_module.create_app(_make_settings(db_url))

        @app.get("/api/v1/_test-raw-ctx-error")
        def _raise_raw_ctx() -> None:
            raise ValidationError(
                "Wrapped validator failure",
                details={"errors": [{"ctx": {"error": ValueError("raw nested exception")}}]},
            )

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            resp = client.get("/api/v1/_test-raw-ctx-error", headers=_SAFE_HEADERS)
            assert resp.status_code == 422
            body = resp.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["details"]["errors"][0]["ctx"]["error"] == "raw nested exception"
