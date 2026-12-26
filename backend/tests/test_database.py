"""Tests for SQLite configuration, transactions, ORM constraints, and Alembic migrations."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.core.constants import POSTGRES_INT32_MAX
from app.core.time import utc_now
from app.database.session import build_engine, create_session_factory, immediate_transaction
from app.models import (
    CreditLot,
    CreditLotReservation,
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
    FocusSession,
    FocusSessionPolicyAudit,
    FocusSessionReviewAudit,
    FocusSessionSegment,
    IdempotencyRecord,
    RewardPolicy,
    WalletAllocation,
    WalletTransaction,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_alembic_config(db_path: Path) -> tuple[Config, str]:
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    return alembic_cfg, db_url


def _run_migrations(db_path: Path, target_revision: str = "head") -> str:
    alembic_cfg, db_url = _make_alembic_config(db_path)
    command.upgrade(alembic_cfg, target_revision)
    return db_url


def _insert_historical_entertainment_session(
    session, *, id, activity_label: str, status: str,
    total_active_seconds: int = 0, credits_deducted_seconds: int | None = None,
    overdraft_seconds: int | None = None,
) -> None:
    """Seed a pre-0007 entertainment row without using the current ORM mapping."""
    now = utc_now()
    session.execute(
        text(
            "INSERT INTO entertainment_sessions "
            "(id, activity_label, notes, status, started_at, paused_at, ended_at, "
            "total_active_seconds, credits_deducted_seconds, overdraft_seconds, created_at, updated_at) "
            "VALUES (:id, :label, NULL, :status, :now, NULL, NULL, :active, :deducted, :overdraft, :now, :now)"
        ),
        {
            "id": id.hex,
            "label": activity_label,
            "status": status,
            "now": now,
            "active": total_active_seconds,
            "deducted": credits_deducted_seconds,
            "overdraft": overdraft_seconds,
        },
    )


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
            "focus_session_policy_audits",
            "entertainment_sessions",
            "entertainment_session_segments",
            "entertainment_session_leases",
            "credit_lot_reservations",
            "entertainment_lease_reports",
            "wallet_transactions",
            "credit_lots",
            "wallet_allocations",
            "idempotency_records",
            "enforcement_devices",
            "enforcement_enrollment_tokens",
            "enforcement_preferences",
            "device_credential_audits",
            "device_management_audits",
            "enforcement_targets",
            "enforcement_target_snapshots",
            "target_temporary_exclusions",
            "target_exclusion_audits",
            "session_commands",
            "session_command_events",
            "lease_recovery_audits",
            "device_request_nonces",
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
            "uq_entertainment_lease_single_unsettled",
            "uq_entertainment_lease_res_idempotency",
            "ix_entertainment_leases_status",
            "ix_credit_lot_res_lot_status",
            "uq_wallet_tx_focus_session",
            "uq_wallet_tx_entertainment_lease",
            "uq_wallet_tx_idempotency",
            "ix_wallet_transactions_created_at",
            "ix_wallet_transactions_entertainment_session",
            "ix_credit_lots_fifo",
            "ix_device_credential_audits_device_created",
            "ix_device_management_audits_device_created",
            "ix_enforcement_targets_device_enabled",
            "ix_target_snapshots_device_hash",
            "uq_target_exclusions_single_non_terminal",
            "ix_target_exclusions_device_status",
            "ix_target_exclusions_device_target",
            "ix_target_exclusion_audits_exclusion_occurred",
            "ix_target_exclusion_audits_device_occurred",
            "ix_target_exclusion_audits_op_idempotency",
            "uq_session_commands_single_unresolved",
            "ix_session_commands_device_status",
            "ix_session_command_events_command_occurred",
            "ix_lease_recovery_audits_lease",
            "ix_lease_recovery_audits_session",
            "ix_device_request_nonces_expires_at",
            "ix_wallet_allocations_lot",
        }
        assert expected_indexes.issubset(index_names)
        policy_audit_uqs = {
            uq["name"] for uq in inspector.get_unique_constraints("focus_session_policy_audits")
        }
        assert "uq_focus_policy_audit_session_seq" in policy_audit_uqs
        lease_uqs = {
            uq["name"] for uq in inspector.get_unique_constraints("entertainment_session_leases")
        }
        assert "uq_entertainment_lease_session_seq" in lease_uqs
        res_uqs = {
            uq["name"] for uq in inspector.get_unique_constraints("credit_lot_reservations")
        }
        assert "uq_credit_lot_res_lease_lot" in res_uqs
        report_uqs = {
            uq["name"] for uq in inspector.get_unique_constraints("entertainment_lease_reports")
        }
        assert {
            "uq_entertainment_lease_reports_idempotency",
            "uq_entertainment_lease_reports_lease",
            "uq_entertainment_lease_reports_tx",
        }.issubset(report_uqs)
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

    def test_build_engine_rejects_async_and_non_sqlite_urls(self) -> None:
        with pytest.raises(ValueError, match="synchronous SQLite"):
            build_engine("postgresql://user:pass@localhost:5432/tymora")
        with pytest.raises(ValueError, match="synchronous drivers"):
            build_engine("sqlite+aiosqlite:///./data/ignored.db")

    def test_wallet_transaction_sign_invariant_enforced_at_runtime(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "sign_runtime.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)
        engine = build_engine(db_url)

        with immediate_transaction(engine) as session:
            session.add(WalletTransaction(transaction_type="earn", amount_seconds=60))
            session.add(WalletTransaction(transaction_type="spend", amount_seconds=-30))
            session.add(WalletTransaction(transaction_type="expire", amount_seconds=-10))

        for bad_type, bad_amount in [("earn", -1), ("spend", 1), ("expire", 1), ("earn", 0)]:
            with pytest.raises(IntegrityError):
                with immediate_transaction(engine) as session:
                    session.add(
                        WalletTransaction(
                            transaction_type=bad_type,
                            amount_seconds=bad_amount,
                        )
                    )

        engine.dispose()

    def test_review_audit_relationship_has_no_delete_orphan_and_fk_blocks_parent_delete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert "delete-orphan" not in FocusSession.review_audits.property.cascade
        assert "delete" not in FocusSession.review_audits.property.cascade

        db_path = tmp_path / "audit_fk.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)
        engine = build_engine(db_url)
        session_factory = create_session_factory(engine)

        policy_id = uuid4()
        focus_id = uuid4()
        audit_id = uuid4()
        now = utc_now()

        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True))
            session.flush()
            session.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy_id,
                    title="Audited session",
                    category="coding",
                    session_mode="manual_online",
                    status="cancelled",
                )
            )
            session.flush()
            session.add(
                FocusSessionReviewAudit(
                    id=audit_id,
                    focus_session_id=focus_id,
                    action="discard_session",
                    previous_status="needs_review",
                    raw_elapsed_seconds=15000,
                    approved_active_seconds=0,
                    review_note="Interrupted overnight.",
                    reviewed_at=now,
                )
            )

        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                parent = session.get(FocusSession, focus_id)
                assert parent is not None
                session.delete(parent)

        with session_factory() as session:
            assert session.get(FocusSession, focus_id) is not None
            assert session.get(FocusSessionReviewAudit, audit_id) is not None

        engine.dispose()

    def test_migration_0002_populated_upgrade_and_downgrade_preserves_data_and_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "populated_0002.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        # Start at Migration 0001 and populate linked parent/child records.
        command.upgrade(alembic_cfg, "89e152c6d99e")
        engine = build_engine(db_url)
        now = utc_now()

        policy_id = uuid4()
        focus_id = uuid4()
        ent_id = uuid4()
        earn_tx_id = uuid4()
        spend_tx_id = uuid4()
        expire_tx_id = uuid4()
        lot_id = uuid4()
        spend_alloc_id = uuid4()
        expire_alloc_id = uuid4()

        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True))
            session.flush()
            session.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy_id,
                    title="Deep Focus",
                    category="engineering",
                    session_mode="manual_online",
                    status="completed",
                    total_active_seconds=600,
                    reward_seconds_granted=1200,
                )
            )
            _insert_historical_entertainment_session(
                session, id=ent_id, activity_label="Podcast", status="completed",
                total_active_seconds=300, credits_deducted_seconds=300, overdraft_seconds=0,
            )
            session.flush()
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, :fsid, NULL, :pid, 'earn', 1200, NULL, :ikey, :ts)"
                ),
                {
                    "id": earn_tx_id.hex,
                    "fsid": focus_id.hex,
                    "pid": policy_id.hex,
                    "ikey": "11111111-1111-4111-8111-111111111111",
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.flush()
            session.add(
                CreditLot(
                    id=lot_id,
                    earn_transaction_id=earn_tx_id,
                    initial_seconds=1200,
                    remaining_seconds=0,
                    expires_at=now + timedelta(hours=48),
                    status="expired",
                    created_at=now,
                )
            )
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, NULL, :esid, NULL, 'spend', -300, NULL, :ikey, :ts)"
                ),
                {
                    "id": spend_tx_id.hex,
                    "esid": ent_id.hex,
                    "ikey": "22222222-2222-4222-8222-222222222222",
                    "ts": (now + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, NULL, NULL, NULL, 'expire', -900, NULL, NULL, :ts)"
                ),
                {
                    "id": expire_tx_id.hex,
                    "ts": (now + timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.flush()
            session.add(
                WalletAllocation(
                    id=spend_alloc_id,
                    transaction_id=spend_tx_id,
                    credit_lot_id=lot_id,
                    seconds_deducted=300,
                )
            )
            session.add(
                WalletAllocation(
                    id=expire_alloc_id,
                    transaction_id=expire_tx_id,
                    credit_lot_id=lot_id,
                    seconds_deducted=900,
                )
            )
        engine.dispose()

        # Upgrade specifically to 0002 and verify schema, indexes, FKs, and seeded records.
        command.upgrade(alembic_cfg, "0002_wallet_tx_sign_invariant")

        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            rev = MigrationContext.configure(conn).get_current_revision()
            assert rev == "0002_wallet_tx_sign_invariant"

            wt_ddl = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'wallet_transactions'"
                )
            ).scalar_one()
            assert "ck_wallet_transactions_nonzero" in wt_ddl
            assert "ck_wallet_transactions_sign" in wt_ddl

            wt_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'wallet_transactions' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "WHERE focus_session_id IS NOT NULL" in wt_indexes["uq_wallet_tx_focus_session"]
            assert (
                "WHERE entertainment_session_id IS NOT NULL"
                in wt_indexes["uq_wallet_tx_entertainment_session"]
            )
            assert "WHERE idempotency_key IS NOT NULL" in wt_indexes["uq_wallet_tx_idempotency"]
            assert "ix_wallet_transactions_created_at" in wt_indexes

            fks = {
                row[2]
                for row in conn.execute(text("PRAGMA foreign_key_list('wallet_transactions')")).fetchall()
            }
            assert fks == {"focus_sessions", "entertainment_sessions", "reward_policies"}

        with verify_engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT amount_seconds FROM wallet_transactions WHERE id = :id"),
                    {"id": earn_tx_id.hex},
                ).scalar_one()
                == 1200
            )
            assert (
                conn.execute(
                    text("SELECT amount_seconds FROM wallet_transactions WHERE id = :id"),
                    {"id": spend_tx_id.hex},
                ).scalar_one()
                == -300
            )
            assert (
                conn.execute(
                    text("SELECT amount_seconds FROM wallet_transactions WHERE id = :id"),
                    {"id": expire_tx_id.hex},
                ).scalar_one()
                == -900
            )

        session_factory = create_session_factory(verify_engine)
        with session_factory() as session:
            assert session.get(FocusSession, focus_id) is not None
            assert session.get(RewardPolicy, policy_id) is not None
            assert session.get(CreditLot, lot_id).earn_transaction_id == earn_tx_id
            assert session.get(WalletAllocation, spend_alloc_id).seconds_deducted == 300
            assert session.get(WalletAllocation, expire_alloc_id).seconds_deducted == 900
        verify_engine.dispose()

        # Downgrade 1 revision and verify sign constraint is removed while rows & FKs survive.
        command.downgrade(alembic_cfg, "-1")
        downgraded_engine = build_engine(db_url)
        with downgraded_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert MigrationContext.configure(conn).get_current_revision() == "89e152c6d99e"
            wt_ddl_down = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'wallet_transactions'"
                )
            ).scalar_one()
            assert "ck_wallet_transactions_sign" not in wt_ddl_down
            assert "ck_wallet_transactions_nonzero" in wt_ddl_down
            tx_count = conn.execute(text("SELECT COUNT(*) FROM wallet_transactions")).scalar_one()
            lot_count = conn.execute(text("SELECT COUNT(*) FROM credit_lots")).scalar_one()
            alloc_count = conn.execute(text("SELECT COUNT(*) FROM wallet_allocations")).scalar_one()
            assert (tx_count, lot_count, alloc_count) == (3, 1, 2)
        downgraded_engine.dispose()

        # Re-upgrade to 0002 and verify constraint returns cleanly.
        command.upgrade(alembic_cfg, "0002_wallet_tx_sign_invariant")
        reupgraded_engine = build_engine(db_url)
        with reupgraded_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert MigrationContext.configure(conn).get_current_revision() == "0002_wallet_tx_sign_invariant"
            wt_ddl_up = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'wallet_transactions'"
                )
            ).scalar_one()
            assert "ck_wallet_transactions_sign" in wt_ddl_up
        reupgraded_engine.dispose()

    def test_migration_0002_fails_clearly_on_invalid_historical_data_without_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "invalid_0002.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "89e152c6d99e")
        engine = build_engine(db_url)
        bad_id = uuid4()
        good_id = uuid4()

        now = utc_now()
        with immediate_transaction(engine) as session:
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, NULL, NULL, NULL, 'earn', :amt, :desc, NULL, :ts)"
                ),
                [
                    {
                        "id": bad_id.hex,
                        "amt": -500,
                        "desc": "Corrupted historical sign",
                        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    {
                        "id": good_id.hex,
                        "amt": 1000,
                        "desc": "Valid historical earn",
                        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                ],
            )
        engine.dispose()

        with pytest.raises(RuntimeError, match="ck_wallet_transactions_sign"):
            command.upgrade(alembic_cfg, "head")

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert MigrationContext.configure(conn).get_current_revision() == "89e152c6d99e"
            tables = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table'")
                ).scalars().all()
            )
            assert "_alembic_tmp_wallet_transactions" not in tables

            bad_amt = conn.execute(
                text("SELECT amount_seconds FROM wallet_transactions WHERE id = :id"),
                {"id": bad_id.hex},
            ).scalar_one()
            good_amt = conn.execute(
                text("SELECT amount_seconds FROM wallet_transactions WHERE id = :id"),
                {"id": good_id.hex},
            ).scalar_one()
            assert bad_amt == -500
            assert good_amt == 1000
        check_engine.dispose()

    def test_ordinary_runtime_connections_enforce_foreign_keys_after_migrations(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "runtime_fk.db"
        monkeypatch.setenv("TYMORA_DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
        db_url = _run_migrations(db_path)

        engine = build_engine(db_url)
        for _ in range(3):
            with engine.connect() as conn:
                assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
        engine.dispose()

    def test_migration_env_invalidates_and_disposes_on_fk_restore_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sqlite3

        from sqlalchemy.engine import Connection, Engine

        import app.database.session as session_module

        db_path = tmp_path / "fk_restore_fail.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        state = {"invalidated": False, "disposed": False}
        real_create_engine = session_module.create_engine
        real_invalidate = Connection.invalidate
        real_dispose = Engine.dispose

        class _FailingRestoreCursor(sqlite3.Cursor):
            def execute(self, sql: str, *args: object, **kwargs: object) -> sqlite3.Cursor:
                if "PRAGMA foreign_keys = ON" in sql:
                    # Only fail on the post-migration restore inside env.py, not initial connect.
                    if getattr(self.connection, "_migration_disabled_once", False):
                        raise RuntimeError("simulated PRAGMA restore failure")
                result = super().execute(sql, *args, **kwargs)  # type: ignore[arg-type]
                if "PRAGMA foreign_keys = OFF" in sql:
                    self.connection._migration_disabled_once = True  # type: ignore[attr-defined]
                return result

        class _FailingRestoreConn(sqlite3.Connection):
            def cursor(self, factory: object = None) -> sqlite3.Cursor:  # type: ignore[override]
                return super().cursor(factory or _FailingRestoreCursor)

        def _create_engine_with_factory(url: str, **kwargs: object) -> Engine:
            connect_args = dict(kwargs.get("connect_args") or {})  # type: ignore[arg-type]
            connect_args["factory"] = _FailingRestoreConn
            kwargs["connect_args"] = connect_args
            return real_create_engine(url, **kwargs)  # type: ignore[arg-type]

        def _spy_invalidate(self_conn: Connection) -> None:
            state["invalidated"] = True
            real_invalidate(self_conn)

        def _spy_dispose(self_engine: Engine, close: bool = True) -> None:
            state["disposed"] = True
            real_dispose(self_engine, close=close)

        monkeypatch.setattr(session_module, "create_engine", _create_engine_with_factory)
        monkeypatch.setattr(Connection, "invalidate", _spy_invalidate)
        monkeypatch.setattr(Engine, "dispose", _spy_dispose)

        with pytest.raises(RuntimeError, match="Failed to restore SQLite PRAGMA foreign_keys=ON"):
            command.upgrade(alembic_cfg, "head")

        assert state["invalidated"] is True
        assert state["disposed"] is True

    def test_migration_0002_rejects_offline_sql_generation_clearly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        db_path = tmp_path / "offline_0002.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        output_buf = io.StringIO()
        alembic_cfg.output_buffer = output_buf
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        with pytest.raises(
            RuntimeError,
            match="0002_wallet_tx_sign_invariant requires online execution.*validates existing wallet_transactions",
        ):
            command.upgrade(alembic_cfg, "head", sql=True)

        generated_sql = output_buf.getvalue()
        assert "ck_wallet_transactions_sign" not in generated_sql
        assert "version_num='0002_wallet_tx_sign_invariant'" not in generated_sql

    def test_migration_0003_populated_upgrade_downgrade_and_runtime_constraints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "populated_0003.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        # Upgrade to 0002 and seed realistic policy + session + wallet records (including max int32 boundary).
        command.upgrade(alembic_cfg, "0002_wallet_tx_sign_invariant")
        engine = build_engine(db_url)
        now = utc_now()
        p1_id = uuid4()
        p2_id = uuid4()
        focus_id = uuid4()
        earn_tx_id = uuid4()

        with immediate_transaction(engine) as session:
            session.add(
                RewardPolicy(
                    id=p1_id,
                    earn_ratio_numerator=POSTGRES_INT32_MAX,
                    earn_ratio_denominator=POSTGRES_INT32_MAX,
                    max_balance_seconds=POSTGRES_INT32_MAX,
                    credit_expiry_seconds=POSTGRES_INT32_MAX,
                    min_earning_interval_seconds=POSTGRES_INT32_MAX,
                    is_active=False,
                    created_at=now - timedelta(hours=1),
                )
            )
            session.add(RewardPolicy(id=p2_id, is_active=True, created_at=now))
            session.flush()
            session.add(
                FocusSession(
                    id=focus_id,
                    policy_id=p2_id,
                    title="Architecture Study",
                    category="coding",
                    session_mode="manual_online",
                    status="active",
                    started_at=now,
                )
            )
            session.flush()
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, :fsid, NULL, :pid, 'earn', 120, NULL, :ikey, :ts)"
                ),
                {
                    "id": earn_tx_id.hex,
                    "fsid": focus_id.hex,
                    "pid": p2_id.hex,
                    "ikey": str(uuid4()),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
        engine.dispose()

        # Upgrade to 0003 and verify schema, partial unique index, FKs, and rows.
        command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")

        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0003_focus_policy_reassignment_audit"
            )

            rp_ddl = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reward_policies'"
                )
            ).scalar_one()
            for constraint_name in (
                "ck_reward_policies_ratio_num",
                "ck_reward_policies_ratio_num_max",
                "ck_reward_policies_ratio_den",
                "ck_reward_policies_ratio_den_max",
                "ck_reward_policies_max_balance",
                "ck_reward_policies_max_balance_max",
                "ck_reward_policies_expiry",
                "ck_reward_policies_expiry_max",
                "ck_reward_policies_min_interval",
                "ck_reward_policies_min_interval_max",
            ):
                assert constraint_name in rp_ddl

            rp_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'reward_policies' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "WHERE is_active = 1" in rp_indexes["uq_reward_policies_single_active"]

            audit_ddl = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'focus_session_policy_audits'"
                )
            ).scalar_one()
            assert "ck_focus_policy_audits_sequence" in audit_ddl
            assert "ck_focus_policy_audits_distinct_policies" in audit_ddl
            assert "ck_focus_policy_audits_reason_nonempty" in audit_ddl
            assert "uq_focus_policy_audit_session_seq" in audit_ddl

            audit_fks = {
                row[2]
                for row in conn.execute(
                    text("PRAGMA foreign_key_list('focus_session_policy_audits')")
                ).fetchall()
            }
            assert audit_fks == {"focus_sessions", "reward_policies"}

        # Runtime check constraints & append-only FK restrictions on 0003 schema.
        assert "delete-orphan" not in FocusSession.policy_audits.property.cascade
        assert "delete" not in FocusSession.policy_audits.property.cascade

        for bad_kwargs in (
            {"earn_ratio_numerator": POSTGRES_INT32_MAX + 1},
            {"earn_ratio_denominator": POSTGRES_INT32_MAX + 1},
            {"max_balance_seconds": POSTGRES_INT32_MAX + 1},
            {"credit_expiry_seconds": POSTGRES_INT32_MAX + 1},
            {"min_earning_interval_seconds": POSTGRES_INT32_MAX + 1},
        ):
            with pytest.raises(IntegrityError):
                with immediate_transaction(verify_engine) as session:
                    session.add(RewardPolicy(is_active=False, **bad_kwargs))

        # Valid audit row succeeds; invalid sequence / duplicate / identical policies / blank reason fail.
        with immediate_transaction(verify_engine) as session:
            session.add(
                FocusSessionPolicyAudit(
                    focus_session_id=focus_id,
                    sequence_number=1,
                    previous_policy_id=p1_id,
                    new_policy_id=p2_id,
                    reason="policy_updated_immediate_application",
                    reassigned_at=now,
                    created_at=now,
                )
            )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionPolicyAudit(
                        focus_session_id=focus_id,
                        sequence_number=0,
                        previous_policy_id=p1_id,
                        new_policy_id=p2_id,
                        reason="policy_updated_immediate_application",
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionPolicyAudit(
                        focus_session_id=focus_id,
                        sequence_number=1,
                        previous_policy_id=p1_id,
                        new_policy_id=p2_id,
                        reason="policy_updated_immediate_application",
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionPolicyAudit(
                        focus_session_id=focus_id,
                        sequence_number=2,
                        previous_policy_id=p2_id,
                        new_policy_id=p2_id,
                        reason="policy_updated_immediate_application",
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionPolicyAudit(
                        focus_session_id=focus_id,
                        sequence_number=2,
                        previous_policy_id=p1_id,
                        new_policy_id=p2_id,
                        reason="   ",
                    )
                )

        # Parent FocusSession deletion is blocked by FK while audit row exists.
        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.execute(text("DELETE FROM focus_sessions WHERE id = :fid"), {"fid": focus_id.hex})

        verify_engine.dispose()

        # Downgrade 0003 -> 0002 and verify audit table dropped, max constraints removed, index/rows intact.
        command.downgrade(alembic_cfg, "-1")
        downgraded_engine = build_engine(db_url)
        with downgraded_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0002_wallet_tx_sign_invariant"
            )
            tables = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table'")
                ).scalars().all()
            )
            assert "focus_session_policy_audits" not in tables
            rp_ddl_down = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reward_policies'"
                )
            ).scalar_one()
            assert "ck_reward_policies_ratio_num_max" not in rp_ddl_down
            assert "ck_reward_policies_ratio_num" in rp_ddl_down
            rp_indexes_down = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'reward_policies' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "WHERE is_active = 1" in rp_indexes_down["uq_reward_policies_single_active"]
            assert conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one() == 2
        downgraded_engine.dispose()

        # Re-upgrade cleanly to 0003.
        command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")

    def test_migration_0003_fails_clearly_on_invalid_historical_data_without_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "invalid_0003.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0002_wallet_tx_sign_invariant")
        engine = build_engine(db_url)
        bad_policy_id = uuid4()
        with immediate_transaction(engine) as session:
            # Raw insert bypassing ORM upper-bound CheckConstraint on 0002 schema.
            session.execute(
                text(
                    "INSERT INTO reward_policies "
                    "(id, earn_ratio_numerator, earn_ratio_denominator, max_balance_seconds, "
                    "credit_expiry_seconds, min_earning_interval_seconds, is_active, created_at) "
                    "VALUES (:id, 2, 1, :max_bal, 172800, 60, 1, '2026-12-19 10:00:00')"
                ),
                {"id": bad_policy_id.hex, "max_bal": POSTGRES_INT32_MAX + 1},
            )
        engine.dispose()

        with pytest.raises(RuntimeError, match="0003_focus_policy_reassignment_audit.*2147483647"):
            command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0002_wallet_tx_sign_invariant"
            )
            tables = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table'")
                ).scalars().all()
            )
            assert "_alembic_tmp_reward_policies" not in tables
            assert "focus_session_policy_audits" not in tables
            row_bal = conn.execute(
                text("SELECT max_balance_seconds FROM reward_policies WHERE id = :id"),
                {"id": bad_policy_id.hex},
            ).scalar_one()
            assert row_bal == POSTGRES_INT32_MAX + 1
        check_engine.dispose()

    def test_migration_0003_rejects_offline_sql_generation_clearly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        db_path = tmp_path / "offline_0003.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        # Bring online DB to 0002 first, then test offline SQL generation from 0002 -> 0003.
        command.upgrade(alembic_cfg, "0002_wallet_tx_sign_invariant")

        output_buf = io.StringIO()
        alembic_cfg.output_buffer = output_buf

        with pytest.raises(
            RuntimeError,
            match="0003_focus_policy_reassignment_audit requires online execution.*validates existing reward_policies",
        ):
            command.upgrade(
                alembic_cfg,
                "0002_wallet_tx_sign_invariant:0003_focus_policy_reassignment_audit",
                sql=True,
            )

        generated_sql = output_buf.getvalue()
        assert "focus_session_policy_audits" not in generated_sql
        assert "version_num='0003_focus_policy_reassignment_audit'" not in generated_sql

    def test_migration_0004_populated_upgrade_downgrade_and_runtime_constraints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "populated_0004.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")
        engine = build_engine(db_url)
        now = utc_now()
        policy_id = uuid4()
        completed_focus_id = uuid4()
        active_focus_id = uuid4()
        closed_seg_id = uuid4()
        open_seg_id = uuid4()
        audit_id = uuid4()

        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True, created_at=now))
            session.flush()
            session.add(
                FocusSession(
                    id=completed_focus_id,
                    policy_id=policy_id,
                    title="Completed Boundary",
                    category="coding",
                    session_mode="manual_online",
                    status="completed",
                    started_at=now - timedelta(hours=1),
                    ended_at=now,
                    total_active_seconds=POSTGRES_INT32_MAX,
                    reward_seconds_granted=0,
                )
            )
            session.flush()
            session.add(
                FocusSessionSegment(
                    id=closed_seg_id,
                    focus_session_id=completed_focus_id,
                    segment_index=1,
                    started_at=now - timedelta(hours=1),
                    ended_at=now,
                    duration_seconds=POSTGRES_INT32_MAX,
                )
            )
            session.add(
                FocusSessionReviewAudit(
                    id=audit_id,
                    focus_session_id=completed_focus_id,
                    action="adjust_and_complete",
                    previous_status="needs_review",
                    raw_elapsed_seconds=POSTGRES_INT32_MAX,
                    approved_active_seconds=POSTGRES_INT32_MAX,
                    review_note="Exact int32 max boundary test",
                    reviewed_at=now,
                    created_at=now,
                )
            )
            session.add(
                FocusSession(
                    id=active_focus_id,
                    policy_id=policy_id,
                    title="Open Null Segment",
                    category="reading",
                    session_mode="manual_online",
                    status="active",
                    started_at=now,
                    total_active_seconds=0,
                )
            )
            session.flush()
            session.add(
                FocusSessionSegment(
                    id=open_seg_id,
                    focus_session_id=active_focus_id,
                    segment_index=1,
                    started_at=now,
                    ended_at=None,
                    duration_seconds=None,
                )
            )
        engine.dispose()

        # Upgrade to 0004 and verify constraints, partial unique indexes, NULL preservation, and FKs.
        command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")

        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0004_focus_persisted_duration_bounds"
            )

            fs_ddl = conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_sessions'")
            ).scalar_one()
            seg_ddl = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_session_segments'"
                )
            ).scalar_one()
            rev_ddl = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_session_review_audits'"
                )
            ).scalar_one()
            assert "ck_focus_sessions_active_secs_max" in fs_ddl
            assert "ck_focus_segments_duration_max" in seg_ddl
            assert "ck_focus_review_audits_raw_max" in rev_ddl
            assert "ck_focus_review_audits_approved_max" in rev_ddl

            fs_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'focus_sessions' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            seg_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'focus_session_segments' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "WHERE status IN ('active', 'paused', 'needs_review')" in fs_indexes["uq_focus_sessions_single_open"]
            assert "WHERE ended_at IS NULL" in seg_indexes["uq_focus_segment_single_open"]

            open_dur = conn.execute(
                text("SELECT duration_seconds FROM focus_session_segments WHERE id = :sid"),
                {"sid": open_seg_id.hex},
            ).scalar_one()
            assert open_dur is None

        # Runtime IntegrityError checks for > POSTGRES_INT32_MAX across all 4 duration columns.
        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSession(
                        policy_id=policy_id,
                        title="Too Big Total",
                        category="coding",
                        session_mode="manual_online",
                        status="completed",
                        total_active_seconds=POSTGRES_INT32_MAX + 1,
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionSegment(
                        focus_session_id=completed_focus_id,
                        segment_index=2,
                        started_at=now,
                        ended_at=now,
                        duration_seconds=POSTGRES_INT32_MAX + 1,
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionReviewAudit(
                        focus_session_id=completed_focus_id,
                        action="adjust_and_complete",
                        previous_status="needs_review",
                        raw_elapsed_seconds=POSTGRES_INT32_MAX + 1,
                        approved_active_seconds=100,
                        review_note="Overflow raw",
                    )
                )

        with pytest.raises(IntegrityError):
            with immediate_transaction(verify_engine) as session:
                session.add(
                    FocusSessionReviewAudit(
                        focus_session_id=completed_focus_id,
                        action="adjust_and_complete",
                        previous_status="needs_review",
                        raw_elapsed_seconds=100,
                        approved_active_seconds=POSTGRES_INT32_MAX + 1,
                        review_note="Overflow approved",
                    )
                )
        verify_engine.dispose()

        # Downgrade 0004 -> 0003 and verify upper constraints dropped while rows, NULL, and indexes survive.
        command.downgrade(alembic_cfg, "-1")
        downgraded_engine = build_engine(db_url)
        with downgraded_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0003_focus_policy_reassignment_audit"
            )
            fs_ddl_down = conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_sessions'")
            ).scalar_one()
            seg_ddl_down = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_session_segments'"
                )
            ).scalar_one()
            rev_ddl_down = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'focus_session_review_audits'"
                )
            ).scalar_one()
            assert "ck_focus_sessions_active_secs_max" not in fs_ddl_down
            assert "ck_focus_segments_duration_max" not in seg_ddl_down
            assert "ck_focus_review_audits_raw_max" not in rev_ddl_down
            assert "ck_focus_review_audits_approved_max" not in rev_ddl_down
            fs_indexes_down = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'focus_sessions' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            seg_indexes_down = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'focus_session_segments' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "WHERE status IN ('active', 'paused', 'needs_review')" in fs_indexes_down["uq_focus_sessions_single_open"]
            assert "WHERE ended_at IS NULL" in seg_indexes_down["uq_focus_segment_single_open"]
            assert conn.execute(text("SELECT COUNT(*) FROM focus_sessions")).scalar_one() == 2
        downgraded_engine.dispose()

        # Re-upgrade cleanly to 0004.
        command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")

    def test_migration_0004_fails_clearly_on_invalid_historical_data_without_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "invalid_0004.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")
        engine = build_engine(db_url)
        now = utc_now()
        policy_id = uuid4()
        bad_focus_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True, created_at=now))
            session.flush()
            session.execute(
                text(
                    "INSERT INTO focus_sessions "
                    "(id, policy_id, title, category, session_mode, is_self_reported, "
                    "verification_status, status, started_at, total_active_seconds, "
                    "created_at, updated_at) "
                    "VALUES (:id, :pid, 'Corrupted Duration', 'coding', 'manual_online', 1, "
                    "'self_reported', 'completed', :ts, :secs, :ts, :ts)"
                ),
                {
                    "id": bad_focus_id.hex,
                    "pid": policy_id.hex,
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "secs": POSTGRES_INT32_MAX + 1,
                },
            )
        engine.dispose()

        with pytest.raises(RuntimeError, match="0004_focus_persisted_duration_bounds.*2147483647"):
            command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0003_focus_policy_reassignment_audit"
            )
            tables = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table'")
                ).scalars().all()
            )
            assert "_alembic_tmp_focus_sessions" not in tables
            stored_secs = conn.execute(
                text("SELECT total_active_seconds FROM focus_sessions WHERE id = :id"),
                {"id": bad_focus_id.hex},
            ).scalar_one()
            assert stored_secs == POSTGRES_INT32_MAX + 1
        check_engine.dispose()

    def test_migration_0004_rejects_offline_sql_generation_clearly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        db_path = tmp_path / "offline_0004.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0003_focus_policy_reassignment_audit")

        output_buf = io.StringIO()
        alembic_cfg.output_buffer = output_buf

        with pytest.raises(
            RuntimeError,
            match="0004_focus_persisted_duration_bounds requires online execution.*validates existing focus_sessions",
        ):
            command.upgrade(
                alembic_cfg,
                "0003_focus_policy_reassignment_audit:0004_focus_persisted_duration_bounds",
                sql=True,
            )

        generated_sql = output_buf.getvalue()
        assert "ck_focus_sessions_active_secs_max" not in generated_sql
        assert "version_num='0004_focus_persisted_duration_bounds'" not in generated_sql

    def test_migration_0005_populated_upgrade_downgrade_and_runtime_constraints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "populated_0005.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        # Upgrade to 0004 and seed populated historical data including a legacy spend tx.
        command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")
        engine = build_engine(db_url)
        now = utc_now()
        policy_id = uuid4()
        focus_id = uuid4()
        ent1_id = uuid4()
        ent2_id = uuid4()
        earn_tx_id = uuid4()
        legacy_spend_tx_id = uuid4()
        lot_id = uuid4()
        alloc_id = uuid4()

        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True, created_at=now))
            session.flush()
            session.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy_id,
                    title="Deep Focus 0005",
                    category="engineering",
                    session_mode="manual_online",
                    status="completed",
                    started_at=now - timedelta(minutes=20),
                    ended_at=now,
                    total_active_seconds=1200,
                    reward_seconds_granted=2400,
                )
            )
            _insert_historical_entertainment_session(
                session, id=ent1_id, activity_label="Legacy Movie", status="completed",
                total_active_seconds=300, credits_deducted_seconds=300, overdraft_seconds=0,
            )
            _insert_historical_entertainment_session(
                session, id=ent2_id, activity_label="Multi-Lease Video", status="completed",
                total_active_seconds=60, credits_deducted_seconds=60, overdraft_seconds=0,
            )
            session.flush()
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, :fsid, NULL, :pid, 'earn', 2400, NULL, :ikey, :ts)"
                ),
                {
                    "id": earn_tx_id.hex,
                    "fsid": focus_id.hex,
                    "pid": policy_id.hex,
                    "ikey": str(uuid4()),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, NULL, :esid, NULL, 'spend', -300, 'legacy spend', :ikey, :ts)"
                ),
                {
                    "id": legacy_spend_tx_id.hex,
                    "esid": ent1_id.hex,
                    "ikey": str(uuid4()),
                    "ts": (now + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.flush()
            session.add(
                CreditLot(
                    id=lot_id,
                    earn_transaction_id=earn_tx_id,
                    initial_seconds=2400,
                    remaining_seconds=2100,
                    expires_at=now + timedelta(hours=48),
                    status="active",
                    created_at=now,
                )
            )
            session.flush()
            session.add(
                WalletAllocation(
                    id=alloc_id,
                    transaction_id=legacy_spend_tx_id,
                    credit_lot_id=lot_id,
                    seconds_deducted=300,
                )
            )
        engine.dispose()

        # Upgrade to 0005 and verify schema, indexes, pragmas, FKs, and legacy rows.
        command.upgrade(alembic_cfg, "0005_wallet_fifo_and_lease_reservations")

        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode;")).scalar_one() == "wal"
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0005_wallet_fifo_and_lease_reservations"
            )

            wt_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'wallet_transactions' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "uq_wallet_tx_entertainment_session" not in wt_indexes
            assert "WHERE entertainment_lease_id IS NOT NULL" in wt_indexes["uq_wallet_tx_entertainment_lease"]
            assert "WHERE focus_session_id IS NOT NULL" in wt_indexes["uq_wallet_tx_focus_session"]
            assert "WHERE idempotency_key IS NOT NULL" in wt_indexes["uq_wallet_tx_idempotency"]
            assert "ix_wallet_transactions_entertainment_session" in wt_indexes

            lease_indexes = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'entertainment_session_leases' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert (
                "WHERE status IN ('active', 'unsettled_missing')"
                in lease_indexes["uq_entertainment_lease_single_unsettled"]
            )
            assert (
                "WHERE reservation_idempotency_key IS NOT NULL"
                in lease_indexes["uq_entertainment_lease_res_idempotency"]
            )

            wt_fks = {
                row[2]
                for row in conn.execute(text("PRAGMA foreign_key_list('wallet_transactions')")).fetchall()
            }
            assert wt_fks == {
                "focus_sessions",
                "entertainment_sessions",
                "entertainment_session_leases",
                "reward_policies",
            }

        session_factory = create_session_factory(verify_engine)
        with session_factory() as ro_session:
            legacy_tx = ro_session.get(WalletTransaction, legacy_spend_tx_id)
            assert legacy_tx is not None
            assert legacy_tx.amount_seconds == -300
            assert legacy_tx.entertainment_lease_id is None
            assert ro_session.get(CreditLot, lot_id).remaining_seconds == 2100
            assert ro_session.get(WalletAllocation, alloc_id).seconds_deducted == 300

        # Downgrade 0005 -> 0004 succeeds cleanly while zero Stage 3.1 / multi-spend rows exist.
        verify_engine.dispose()
        command.downgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")
        downgraded_engine = build_engine(db_url)
        with downgraded_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert conn.execute(text("PRAGMA foreign_key_check;")).fetchall() == []
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0004_focus_persisted_duration_bounds"
            )
            tables = set(
                conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table'")
                ).scalars().all()
            )
            assert "entertainment_session_leases" not in tables
            assert "credit_lot_reservations" not in tables
            assert "entertainment_lease_reports" not in tables
            wt_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('wallet_transactions')")).fetchall()
            }
            assert "entertainment_lease_id" not in wt_cols
            wt_indexes_down = dict(
                conn.execute(
                    text(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'wallet_transactions' AND sql IS NOT NULL"
                    )
                ).fetchall()
            )
            assert "uq_wallet_tx_entertainment_session" in wt_indexes_down
            assert conn.execute(text("SELECT COUNT(*) FROM wallet_transactions")).scalar_one() == 2
        downgraded_engine.dispose()

        # Re-upgrade to 0005 and verify runtime constraints on the new tables & indexes.
        command.upgrade(alembic_cfg, "0005_wallet_fifo_and_lease_reservations")
        rt_engine = build_engine(db_url)
        lease1_id = uuid4()
        lease2_id = uuid4()
        spend1_id = uuid4()
        spend2_id = uuid4()
        with immediate_transaction(rt_engine) as session:
            session.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, "
                    "authorized_seconds, status, reservation_idempotency_key, issued_at, "
                    "expires_at, created_at, updated_at) "
                    "VALUES (:id, :esid, 1, 'wallet', 30, 'settled', :rkey, :iat, :eat, :ts, :ts)"
                ),
                {
                    "id": lease1_id.hex,
                    "esid": ent2_id.hex,
                    "rkey": str(uuid4()),
                    "iat": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "eat": (now + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, "
                    "authorized_seconds, status, reservation_idempotency_key, issued_at, "
                    "expires_at, created_at, updated_at) "
                    "VALUES (:id, :esid, 2, 'wallet', 30, 'unsettled_missing', :rkey, :iat, :eat, :ts, :ts)"
                ),
                {
                    "id": lease2_id.hex,
                    "esid": ent2_id.hex,
                    "rkey": str(uuid4()),
                    "iat": (now + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S"),
                    "eat": (now + timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.flush()
            session.add(
                WalletTransaction(
                    id=spend1_id,
                    entertainment_session_id=ent2_id,
                    entertainment_lease_id=lease1_id,
                    transaction_type="spend",
                    amount_seconds=-30,
                    idempotency_key=str(uuid4()),
                    created_at=now + timedelta(seconds=30),
                )
            )
            session.add(
                WalletTransaction(
                    id=spend2_id,
                    entertainment_session_id=ent2_id,
                    entertainment_lease_id=lease2_id,
                    transaction_type="spend",
                    amount_seconds=-30,
                    idempotency_key=str(uuid4()),
                    created_at=now + timedelta(seconds=60),
                )
            )

        # Second active lease on a session that already has unsettled_missing lease is rejected.
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.execute(
                    text(
                        "INSERT INTO entertainment_session_leases "
                        "(id, entertainment_session_id, sequence_number, entitlement_type, "
                        "authorized_seconds, status, issued_at, expires_at, created_at, updated_at) "
                        "VALUES (:id, :esid, 3, 'wallet', 30, 'active', :iat, :eat, :ts, :ts)"
                    ),
                    {
                        "id": uuid4().hex,
                        "esid": ent2_id.hex,
                        "iat": (now + timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S"),
                        "eat": (now + timedelta(seconds=90)).strftime("%Y-%m-%d %H:%M:%S"),
                        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )

        # Duplicate sequence_number per session rejected.
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.execute(
                    text(
                        "INSERT INTO entertainment_session_leases "
                        "(id, entertainment_session_id, sequence_number, entitlement_type, "
                        "authorized_seconds, status, issued_at, expires_at, created_at, updated_at) "
                        "VALUES (:id, :esid, 1, 'wallet', 10, 'settled', :iat, :eat, :ts, :ts)"
                    ),
                    {
                        "id": uuid4().hex,
                        "esid": ent2_id.hex,
                        "iat": now.strftime("%Y-%m-%d %H:%M:%S"),
                        "eat": (now + timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S"),
                        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                )

        # Duplicate spend transaction for same entertainment_lease_id rejected.
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.add(
                    WalletTransaction(
                        entertainment_session_id=ent2_id,
                        entertainment_lease_id=lease1_id,
                        transaction_type="spend",
                        amount_seconds=-10,
                        idempotency_key=str(uuid4()),
                    )
                )

        # CHECK constraint enforcement on credit_lot_reservations and entertainment_lease_reports.
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.add(
                    CreditLotReservation(
                        lease_id=lease2_id,
                        credit_lot_id=lot_id,
                        reserved_seconds=30,
                        consumed_seconds=5,
                        released_seconds=0,
                        status="active",
                        resolved_at=None,
                    )
                )
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.add(
                    CreditLotReservation(
                        lease_id=lease2_id,
                        credit_lot_id=lot_id,
                        reserved_seconds=30,
                        consumed_seconds=10,
                        released_seconds=10,
                        status="partially_consumed",
                        resolved_at=now,
                    )
                )
        with pytest.raises(IntegrityError):
            with immediate_transaction(rt_engine) as session:
                session.add(
                    EntertainmentLeaseReport(
                        lease_id=lease1_id,
                        reported_active_seconds=0,
                        idempotency_key=str(uuid4()),
                        settlement_outcome="settled_zero",
                        wallet_transaction_id=spend1_id,
                        reported_at=now,
                    )
                )
        rt_engine.dispose()

    def test_migration_0005_refuses_destructive_downgrade_with_stage31_or_multi_spend_data(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Case A: Stage 3.1 lease/reservation/report/lease-linked tx refuses downgrade.
        db_a = tmp_path / "block_downgrade_stage31.db"
        cfg_a, url_a = _make_alembic_config(db_a)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_a)
        command.upgrade(cfg_a, "0005_wallet_fifo_and_lease_reservations")
        engine_a = build_engine(url_a)
        now = utc_now()
        policy_id = uuid4()
        focus_id = uuid4()
        ent_id = uuid4()
        earn_tx_id = uuid4()
        lot_id = uuid4()
        lease_id = uuid4()
        spend_tx_id = uuid4()

        with immediate_transaction(engine_a) as session:
            session.add(RewardPolicy(id=policy_id, is_active=True, created_at=now))
            session.flush()
            session.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy_id,
                    title="Focus",
                    category="coding",
                    session_mode="manual_online",
                    status="completed",
                    total_active_seconds=60,
                    reward_seconds_granted=120,
                )
            )
            _insert_historical_entertainment_session(
                session, id=ent_id, activity_label="Gaming", status="completed",
                total_active_seconds=20, credits_deducted_seconds=20, overdraft_seconds=0,
            )
            session.flush()
            session.add(
                WalletTransaction(
                    id=earn_tx_id,
                    focus_session_id=focus_id,
                    policy_id=policy_id,
                    transaction_type="earn",
                    amount_seconds=120,
                    idempotency_key=str(uuid4()),
                    created_at=now,
                )
            )
            session.flush()
            session.add(
                CreditLot(
                    id=lot_id,
                    earn_transaction_id=earn_tx_id,
                    initial_seconds=120,
                    remaining_seconds=100,
                    expires_at=now + timedelta(hours=48),
                    status="active",
                    created_at=now,
                )
            )
            session.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, "
                    "authorized_seconds, status, issued_at, expires_at, created_at, updated_at) "
                    "VALUES (:id, :esid, 1, 'wallet', 30, 'settled', :iat, :eat, :ts, :ts)"
                ),
                {
                    "id": lease_id.hex,
                    "esid": ent_id.hex,
                    "iat": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "eat": (now + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.flush()
            session.add(
                CreditLotReservation(
                    lease_id=lease_id,
                    credit_lot_id=lot_id,
                    reserved_seconds=30,
                    consumed_seconds=20,
                    released_seconds=10,
                    status="partially_consumed",
                    created_at=now,
                    resolved_at=now + timedelta(seconds=20),
                )
            )
            session.add(
                WalletTransaction(
                    id=spend_tx_id,
                    entertainment_session_id=ent_id,
                    entertainment_lease_id=lease_id,
                    transaction_type="spend",
                    amount_seconds=-20,
                    idempotency_key=str(uuid4()),
                    created_at=now + timedelta(seconds=20),
                )
            )
            session.flush()
            session.add(
                EntertainmentLeaseReport(
                    lease_id=lease_id,
                    reported_active_seconds=20,
                    idempotency_key=str(uuid4()),
                    settlement_outcome="settled_spend",
                    wallet_transaction_id=spend_tx_id,
                    reported_at=now + timedelta(seconds=20),
                )
            )
        engine_a.dispose()

        with pytest.raises(RuntimeError, match="Cannot downgrade 0005_wallet_fifo_and_lease_reservations"):
            command.downgrade(cfg_a, "0004_focus_persisted_duration_bounds")

        check_a = build_engine(url_a)
        with check_a.connect() as conn:
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0005_wallet_fifo_and_lease_reservations"
            )
            assert conn.execute(text("SELECT COUNT(*) FROM credit_lot_reservations")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM entertainment_lease_reports")).scalar_one() == 1
        check_a.dispose()

        # Case B: Multiple spend rows on one entertainment_session_id (without lease rows) also blocks downgrade.
        db_b = tmp_path / "block_downgrade_multispend.db"
        cfg_b, url_b = _make_alembic_config(db_b)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_b)
        command.upgrade(cfg_b, "0005_wallet_fifo_and_lease_reservations")
        engine_b = build_engine(url_b)
        ent_b_id = uuid4()
        with immediate_transaction(engine_b) as session:
            _insert_historical_entertainment_session(
                session, id=ent_b_id,
                activity_label="Multi-spend without lease rows", status="completed",
            )
            session.flush()
            session.add(
                WalletTransaction(
                    entertainment_session_id=ent_b_id,
                    transaction_type="spend",
                    amount_seconds=-15,
                    idempotency_key=str(uuid4()),
                )
            )
            session.add(
                WalletTransaction(
                    entertainment_session_id=ent_b_id,
                    transaction_type="spend",
                    amount_seconds=-20,
                    idempotency_key=str(uuid4()),
                )
            )
        engine_b.dispose()

        with pytest.raises(RuntimeError, match="multi_spend_sessions=1"):
            command.downgrade(cfg_b, "0004_focus_persisted_duration_bounds")

    def test_migration_0005_fails_clearly_on_invalid_historical_data_without_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "invalid_0005.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")
        engine = build_engine(db_url)
        now = utc_now()
        bad_lot_id = uuid4()
        earn_tx_id = uuid4()
        with immediate_transaction(engine) as session:
            session.execute(text("PRAGMA ignore_check_constraints = ON"))
            session.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, focus_session_id, entertainment_session_id, policy_id, transaction_type, "
                    "amount_seconds, description, idempotency_key, created_at) "
                    "VALUES (:id, NULL, NULL, NULL, 'earn', 100, NULL, NULL, :ts)"
                ),
                {"id": earn_tx_id.hex, "ts": now.strftime("%Y-%m-%d %H:%M:%S")},
            )
            session.execute(
                text(
                    "INSERT INTO credit_lots "
                    "(id, earn_transaction_id, initial_seconds, remaining_seconds, expires_at, "
                    "status, created_at, updated_at) "
                    "VALUES (:id, :txid, 100, 150, :exp, 'active', :ts, :ts)"
                ),
                {
                    "id": bad_lot_id.hex,
                    "txid": earn_tx_id.hex,
                    "exp": (now + timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S"),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                },
            )
            session.execute(text("PRAGMA ignore_check_constraints = OFF"))
        engine.dispose()

        with pytest.raises(RuntimeError, match="Cannot apply migration 0005_wallet_fifo_and_lease_reservations"):
            command.upgrade(alembic_cfg, "head")

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0004_focus_persisted_duration_bounds"
            )
            rem = conn.execute(
                text("SELECT remaining_seconds FROM credit_lots WHERE id = :id"),
                {"id": bad_lot_id.hex},
            ).scalar_one()
            assert rem == 150
        check_engine.dispose()

    def test_migration_0005_rejects_offline_sql_generation_clearly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        db_path = tmp_path / "offline_0005.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, "0004_focus_persisted_duration_bounds")

        output_buf = io.StringIO()
        alembic_cfg.output_buffer = output_buf

        with pytest.raises(
            RuntimeError,
            match="0005_wallet_fifo_and_lease_reservations requires online execution",
        ):
            command.upgrade(
                alembic_cfg,
                "0004_focus_persisted_duration_bounds:0005_wallet_fifo_and_lease_reservations",
                sql=True,
            )

        generated_sql = output_buf.getvalue()
        assert "entertainment_session_leases" not in generated_sql
        assert "version_num='0005_wallet_fifo_and_lease_reservations'" not in generated_sql

    def test_migration_0005_rejects_mismatched_partial_indexes_on_upgrade_and_downgrade(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Case 1: Wrong indexed column with expected index name & WHERE substring fails safely on upgrade.
        db_cols = tmp_path / "bad_idx_cols.db"
        cfg_cols, url_cols = _make_alembic_config(db_cols)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_cols)
        command.upgrade(cfg_cols, "0004_focus_persisted_duration_bounds")
        eng_cols = build_engine(url_cols)
        with eng_cols.begin() as conn:
            conn.execute(text("DROP INDEX uq_wallet_tx_focus_session"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX uq_wallet_tx_focus_session "
                    "ON wallet_transactions (policy_id) "
                    "WHERE focus_session_id IS NOT NULL"
                )
            )
        eng_cols.dispose()

        with pytest.raises(RuntimeError, match="uq_wallet_tx_focus_session.*columns="):
            command.upgrade(cfg_cols, "head")

        check_cols = build_engine(url_cols)
        with check_cols.connect() as conn:
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0004_focus_persisted_duration_bounds"
            )
            assert (
                conn.execute(
                    text(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='entertainment_session_leases'"
                    )
                ).scalar_one_or_none()
                is None
            )
        check_cols.dispose()

        # Case 2: Non-unique index with expected name & columns fails safely on upgrade.
        db_nonuniq = tmp_path / "bad_idx_nonuniq.db"
        cfg_nonuniq, url_nonuniq = _make_alembic_config(db_nonuniq)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_nonuniq)
        command.upgrade(cfg_nonuniq, "0004_focus_persisted_duration_bounds")
        eng_nonuniq = build_engine(url_nonuniq)
        with eng_nonuniq.begin() as conn:
            conn.execute(text("DROP INDEX uq_wallet_tx_focus_session"))
            conn.execute(
                text(
                    "CREATE INDEX uq_wallet_tx_focus_session "
                    "ON wallet_transactions (focus_session_id) "
                    "WHERE focus_session_id IS NOT NULL"
                )
            )
        eng_nonuniq.dispose()

        with pytest.raises(RuntimeError, match="uq_wallet_tx_focus_session.*unique="):
            command.upgrade(cfg_nonuniq, "head")

        # Case 3: Swapped column order on composite uq_wallet_tx_idempotency fails safely on upgrade.
        db_order = tmp_path / "bad_idx_order.db"
        cfg_order, url_order = _make_alembic_config(db_order)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_order)
        command.upgrade(cfg_order, "0004_focus_persisted_duration_bounds")
        eng_order = build_engine(url_order)
        with eng_order.begin() as conn:
            conn.execute(text("DROP INDEX uq_wallet_tx_idempotency"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX uq_wallet_tx_idempotency "
                    "ON wallet_transactions (idempotency_key, transaction_type) "
                    "WHERE idempotency_key IS NOT NULL"
                )
            )
        eng_order.dispose()

        with pytest.raises(RuntimeError, match="uq_wallet_tx_idempotency.*columns="):
            command.upgrade(cfg_order, "head")

        # Case 4: Extra predicate condition on uq_wallet_tx_entertainment_lease fails safely on downgrade.
        db_down = tmp_path / "bad_idx_downgrade.db"
        cfg_down, url_down = _make_alembic_config(db_down)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_down)
        command.upgrade(cfg_down, "0005_wallet_fifo_and_lease_reservations")
        eng_down = build_engine(url_down)
        with eng_down.begin() as conn:
            conn.execute(text("DROP INDEX uq_wallet_tx_entertainment_lease"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX uq_wallet_tx_entertainment_lease "
                    "ON wallet_transactions (entertainment_lease_id) "
                    "WHERE entertainment_lease_id IS NOT NULL AND 1 = 1"
                )
            )
        eng_down.dispose()

        with pytest.raises(RuntimeError, match="uq_wallet_tx_entertainment_lease.*where="):
            command.downgrade(cfg_down, "0004_focus_persisted_duration_bounds")

        check_down = build_engine(url_down)
        with check_down.connect() as conn:
            assert (
                MigrationContext.configure(conn).get_current_revision()
                == "0005_wallet_fifo_and_lease_reservations"
            )
        check_down.dispose()
