"""Tests for SQLite configuration, transactions, ORM constraints, and Alembic migrations."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.time import utc_now
from app.database.session import build_engine, create_session_factory, immediate_transaction
from app.models import (
    CreditLot,
    EntertainmentSession,
    EntertainmentSessionSegment,
    FocusSession,
    FocusSessionReviewAudit,
    FocusSessionSegment,
    IdempotencyRecord,
    RewardPolicy,
    WalletAllocation,
    WalletTransaction,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_migrations(db_path: Path) -> str:
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


class TestDatabaseInfrastructureAndMigrations:
    def test_alembic_migration_creates_all_tables_and_indexes_and_matches_models(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "fresh_tymora.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
        alembic_cfg.set_main_option("sqlalchemy.url", db_url)
        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)

        engine = build_engine(db_url)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        expected_tables = {
            "alembic_version",
            "reward_policies",
            "focus_sessions",
            "focus_session_segments",
            "focus_session_review_audits",
            "entertainment_sessions",
            "entertainment_session_segments",
            "wallet_transactions",
            "credit_lots",
            "wallet_allocations",
            "idempotency_records",
        }
        assert expected_tables.issubset(tables)

        with engine.connect() as conn:
            index_rows = conn.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'index'")
            ).scalars().all()
            index_names = set(index_rows)

        expected_indexes = {
            "uq_reward_policies_single_active",
            "uq_focus_sessions_single_open",
            "ix_focus_sessions_status",
            "ix_focus_sessions_started_at",
            "uq_focus_segment_single_open",
            "ix_focus_review_audits_session",
            "uq_entertainment_sessions_single_open",
            "ix_entertainment_sessions_status",
            "ix_entertainment_sessions_started_at",
            "uq_entertainment_segment_single_open",
            "uq_wallet_tx_focus_session",
            "uq_wallet_tx_entertainment_session",
            "uq_wallet_tx_idempotency",
            "ix_wallet_transactions_created_at",
            "ix_credit_lots_fifo",
            "ix_wallet_allocations_lot",
        }
        assert expected_indexes.issubset(index_names)
        engine.dispose()

    def test_sqlite_pragmas_enabled_on_every_connection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "pragmas.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)

        engine = build_engine(db_url, busy_timeout_ms=4200)
        with engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar_one()

        assert str(journal_mode).lower() == "wal"
        assert foreign_keys == 1
        assert busy_timeout == 4200
        engine.dispose()

    def test_transaction_commit_and_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "tx.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)
        engine = build_engine(db_url)
        session_factory = create_session_factory(engine)

        policy_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True))

        with session_factory() as session:
            stored = session.get(RewardPolicy, policy_id)
            assert stored is not None

        with pytest.raises(RuntimeError, match="boom"):
            with immediate_transaction(engine) as session:
                session.add(RewardPolicy(is_active=False))
                raise RuntimeError("boom")

        with session_factory() as session:
            count = session.execute(select(RewardPolicy)).scalars().all()
            assert len(count) == 1
        engine.dispose()

    def test_concurrent_immediate_transactions_serialize_safely(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "concurrent.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)
        engine = build_engine(db_url, busy_timeout_ms=5000)

        def _insert_inactive_policy(idx: int) -> None:
            with immediate_transaction(engine) as session:
                session.add(
                    RewardPolicy(
                        earn_ratio_numerator=2 + idx,
                        earn_ratio_denominator=1,
                        is_active=False,
                    )
                )

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_insert_inactive_policy, i) for i in range(8)]
            for future in futures:
                future.result()

        with engine.connect() as conn:
            total = conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one()
        assert total == 8
        engine.dispose()

    def test_foreign_key_and_unique_constraints_enforced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "constraints.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)
        engine = build_engine(db_url)

        # Foreign key violation on missing policy
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    FocusSession(
                        policy_id=uuid4(),
                        title="Invalid FK",
                        category="coding",
                        session_mode="manual_online",
                        status="active",
                    )
                )

        # Single active reward policy partial unique index
        policy_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True))

        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(RewardPolicy(is_active=True))

        # Single open focus session partial unique index
        focus_id = uuid4()
        with immediate_transaction(engine) as session:
            fs = FocusSession(
                id=focus_id,
                policy_id=policy_id,
                title="Deep Work",
                category="coding",
                session_mode="manual_online",
                status="active",
            )
            session.add(fs)
            session.flush()
            session.add(
                FocusSessionSegment(
                    focus_session_id=focus_id,
                    segment_index=1,
                )
            )

        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    FocusSession(
                        policy_id=policy_id,
                        title="Second Open Focus",
                        category="reading",
                        session_mode="manual_offline",
                        status="paused",
                    )
                )

        # Single open segment per focus session
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    FocusSessionSegment(
                        focus_session_id=focus_id,
                        segment_index=2,
                        ended_at=None,
                    )
                )

        # Single open entertainment session partial unique index
        ent_id = uuid4()
        with immediate_transaction(engine) as session:
            ent = EntertainmentSession(
                id=ent_id,
                activity_label="YouTube",
                status="paused",
            )
            session.add(ent)
            session.flush()
            session.add(
                EntertainmentSessionSegment(
                    entertainment_session_id=ent_id,
                    segment_index=1,
                    ended_at=utc_now(),
                    duration_seconds=120,
                )
            )

        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    EntertainmentSession(
                        activity_label="Gaming",
                        status="active",
                    )
                )

        # Check audit, ledger, lot, allocation, and idempotency round-trip + uniqueness
        now = utc_now()
        with immediate_transaction(engine) as session:
            session.add(
                FocusSessionReviewAudit(
                    focus_session_id=focus_id,
                    action="adjust_and_complete",
                    previous_status="needs_review",
                    raw_elapsed_seconds=15000,
                    approved_active_seconds=1200,
                    review_note="Confirmed 20 minutes of work.",
                    reviewed_at=now,
                )
            )
            earn_tx = WalletTransaction(
                focus_session_id=focus_id,
                policy_id=policy_id,
                transaction_type="earn",
                amount_seconds=2400,
                idempotency_key="idem-1",
            )
            session.add(earn_tx)
            session.flush()

            lot = CreditLot(
                earn_transaction_id=earn_tx.id,
                initial_seconds=2400,
                remaining_seconds=2400,
                expires_at=now + timedelta(hours=48),
                status="active",
            )
            session.add(lot)
            session.flush()

            spend_tx = WalletTransaction(
                entertainment_session_id=ent_id,
                transaction_type="spend",
                amount_seconds=-120,
                idempotency_key="idem-2",
            )
            session.add(spend_tx)
            session.flush()

            session.add(
                WalletAllocation(
                    transaction_id=spend_tx.id,
                    credit_lot_id=lot.id,
                    seconds_deducted=120,
                )
            )
            session.add(
                IdempotencyRecord(
                    operation="focus_complete",
                    idempotency_key="key-abc",
                    request_hash="hash-1",
                    response_status=200,
                    response_body="{}",
                    expires_at=now + timedelta(days=7),
                )
            )

        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    IdempotencyRecord(
                        operation="focus_complete",
                        idempotency_key="key-abc",
                        request_hash="hash-2",
                        response_status=200,
                        response_body="{}",
                        expires_at=now + timedelta(days=7),
                    )
                )

        engine.dispose()
