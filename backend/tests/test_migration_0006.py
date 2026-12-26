"""Tests for Milestone 3 Stage 3.2 T1: Migration 0006 and ORM foundation."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.constants import POSTGRES_INT32_MAX
from app.database.session import build_engine, create_session_factory, immediate_transaction
from app.models import (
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
    WalletTransaction,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
REV_0005 = "0005_wallet_fifo_and_lease_reservations"
REV_0006 = "0006_debt_accounting_and_extensions"
REV_0007 = "0007_stage_3_3_agent_commands_and_recovery"
REV_0008 = "0008_device_management_audits"
REV_0009 = "0009_device_heartbeat_health"
REV_0010 = "0010_enforcement_preferences"
REV_0011 = "0011_temporary_target_exclusions"


def _make_alembic_config(db_path: Path) -> tuple[Config, str]:
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    return alembic_cfg, db_url


def _utc_now() -> datetime:
    return datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)


def _seed_stage32_graph(session) -> dict[str, object]:
    """Seed one valid linked graph across all Stage 3.2 tables inside an open session."""
    now = _utc_now()

    rp = RewardPolicy(id=uuid4(), is_active=True, created_at=now)
    ep = EntertainmentPolicy(
        id=uuid4(),
        max_extension_seconds=900,
        max_outstanding_debt_seconds=3600,
        max_lease_seconds=30,
        is_active=True,
        created_at=now,
    )
    es = EntertainmentSession(
        id=uuid4(),
        activity_label="YouTube",
        status="active",
        started_at=now,
        total_active_seconds=0,
        created_at=now,
        updated_at=now,
    )
    session.add_all([rp, ep, es])
    session.flush()
    req = EntertainmentExtensionRequest(
        id=uuid4(),
        entertainment_session_id=es.id,
        policy_id=ep.id,
        reward_policy_id=rp.id,
        requested_seconds=900,
        quoted_outstanding_debt_seconds=900,
        quoted_productive_repayment_seconds=450,
        created_at=now,
        expires_at=now + timedelta(seconds=300),
    )
    session.add(req)
    session.flush()
    auth = ExtensionAuthorization(
        id=uuid4(),
        request_id=req.id,
        entertainment_session_id=es.id,
        policy_id=ep.id,
        approved_seconds=900,
        consumed_seconds=0,
        released_seconds=0,
        status="active",
        idempotency_key=str(uuid4()),
        confirmed_at=now,
        created_at=now,
    )
    session.add(auth)
    session.flush()
    lease = EntertainmentSessionLease(
        id=uuid4(),
        entertainment_session_id=es.id,
        extension_authorization_id=auth.id,
        sequence_number=1,
        entitlement_type="extension",
        authorized_seconds=30,
        status="settled",
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
        created_at=now,
        updated_at=now,
    )
    session.add(lease)
    session.flush()
    report = EntertainmentLeaseReport(
        id=uuid4(),
        lease_id=lease.id,
        reported_active_seconds=18,
        idempotency_key=str(uuid4()),
        settlement_outcome="settled_debt",
        wallet_transaction_id=None,
        reported_at=now + timedelta(seconds=18),
        created_at=now + timedelta(seconds=18),
    )
    session.add(report)
    session.flush()
    debt_lot = DebtLot(
        id=uuid4(),
        extension_authorization_id=auth.id,
        lease_report_id=report.id,
        amount_seconds=18,
        created_at=now + timedelta(seconds=18),
    )
    fs = FocusSession(
        id=uuid4(),
        policy_id=rp.id,
        title="Deep Work",
        category="coding",
        session_mode="manual_online",
        is_self_reported=True,
        verification_status="self_reported",
        status="completed",
        started_at=now,
        ended_at=now + timedelta(minutes=10),
        total_active_seconds=600,
        reward_seconds_granted=100,
        created_at=now,
        updated_at=now,
    )
    session.add_all([debt_lot, fs])
    session.flush()
    settlement = FocusRewardSettlement(
        id=uuid4(),
        focus_session_id=fs.id,
        gross_reward_seconds=118,
        debt_repaid_seconds=18,
        wallet_requested_seconds=100,
        wallet_granted_seconds=100,
        cap_forfeited_seconds=0,
        created_at=now + timedelta(minutes=10),
    )
    session.add(settlement)
    session.flush()
    alloc = DebtRepaymentAllocation(
        id=uuid4(),
        settlement_id=settlement.id,
        debt_lot_id=debt_lot.id,
        seconds_repaid=18,
        created_at=now + timedelta(minutes=10),
    )
    session.add(alloc)
    session.flush()
    return {
        "rp": rp,
        "ep": ep,
        "es": es,
        "req": req,
        "auth": auth,
        "lease": lease,
        "report": report,
        "debt_lot": debt_lot,
        "fs": fs,
        "settlement": settlement,
        "alloc": alloc,
    }


def _create_0006_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str):
    db_path = tmp_path / name
    alembic_cfg, db_url = _make_alembic_config(db_path)
    monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)
    command.upgrade(alembic_cfg, "head")
    return alembic_cfg, db_url, build_engine(db_url)


class TestMigration0006SchemaAndLifecycle:
    def test_fresh_upgrade_0005_to_0006_lifecycle_and_metadata_match(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "lifecycle_0006.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)

        command.upgrade(alembic_cfg, REV_0005)
        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)

        engine = build_engine(db_url)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {
            "entertainment_policies",
            "entertainment_extension_requests",
            "extension_authorizations",
            "debt_lots",
            "focus_reward_settlements",
            "debt_repayment_allocations",
        }.issubset(tables)

        lease_cols = {col["name"] for col in inspector.get_columns("entertainment_session_leases")}
        assert "extension_authorization_id" in lease_cols

        with engine.connect() as conn:
            assert MigrationContext.configure(conn).get_current_revision() == REV_0011
            index_names = set(
                conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))
                .scalars()
                .all()
            )
        assert {
            "uq_entertainment_policies_single_active",
            "ix_ext_requests_session",
            "uq_ext_auth_single_active_per_session",
            "ix_extension_authorizations_session",
            "ix_debt_lots_fifo",
            "ix_debt_lots_auth",
            "ix_debt_repayment_alloc_lot",
            "ix_entertainment_leases_ext_auth",
            # Preserved Stage 3.1 indexes:
            "uq_entertainment_lease_single_unsettled",
            "uq_entertainment_lease_res_idempotency",
            "ix_entertainment_leases_status",
        }.issubset(index_names)
        engine.dispose()

        # Clean downgrade -1 -> upgrade head -> check
        command.downgrade(alembic_cfg, "-1")
        engine_down = build_engine(db_url)
        with engine_down.connect() as conn:
            assert MigrationContext.configure(conn).get_current_revision() == REV_0010
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
        engine_down.dispose()

        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)

    def test_preserves_existing_stage31_data_across_0005_to_0006_and_clean_downgrade(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "stage31_preserve.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)
        command.upgrade(alembic_cfg, REV_0005)

        now = _utc_now()
        ts = now.strftime("%Y-%m-%d %H:%M:%S")
        es_id = uuid4()
        lease_spend_id = uuid4()
        lease_zero_id = uuid4()
        tx_spend_id = uuid4()
        report_spend_id = uuid4()
        report_zero_id = uuid4()

        engine = build_engine(db_url)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO entertainment_sessions "
                    "(id, activity_label, status, started_at, total_active_seconds, created_at, updated_at) "
                    "VALUES (:id, 'Game', 'active', :ts, 20, :ts, :ts)"
                ),
                {"id": es_id.hex, "ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, "
                    "status, issued_at, expires_at, created_at, updated_at) "
                    "VALUES (:id, :es, 1, 'wallet', 30, 'settled', :ts, :ts, :ts, :ts)"
                ),
                {"id": lease_spend_id.hex, "es": es_id.hex, "ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, "
                    "status, issued_at, expires_at, created_at, updated_at) "
                    "VALUES (:id, :es, 2, 'wallet', 30, 'settled', :ts, :ts, :ts, :ts)"
                ),
                {"id": lease_zero_id.hex, "es": es_id.hex, "ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO wallet_transactions "
                    "(id, entertainment_session_id, entertainment_lease_id, transaction_type, "
                    "amount_seconds, created_at) "
                    "VALUES (:id, :es, :lease, 'spend', -20, :ts)"
                ),
                {"id": tx_spend_id.hex, "es": es_id.hex, "lease": lease_spend_id.hex, "ts": ts},
            )
            conn.execute(
                text(
                    "INSERT INTO entertainment_lease_reports "
                    "(id, lease_id, reported_active_seconds, idempotency_key, settlement_outcome, "
                    "wallet_transaction_id, reported_at, created_at) "
                    "VALUES (:id, :lease, 20, :key, 'settled_spend', :tx, :ts, :ts)"
                ),
                {
                    "id": report_spend_id.hex,
                    "lease": lease_spend_id.hex,
                    "key": str(uuid4()),
                    "tx": tx_spend_id.hex,
                    "ts": ts,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO entertainment_lease_reports "
                    "(id, lease_id, reported_active_seconds, idempotency_key, settlement_outcome, "
                    "wallet_transaction_id, reported_at, created_at) "
                    "VALUES (:id, :lease, 0, :key, 'settled_zero', NULL, :ts, :ts)"
                ),
                {
                    "id": report_zero_id.hex,
                    "lease": lease_zero_id.hex,
                    "key": str(uuid4()),
                    "ts": ts,
                },
            )
        engine.dispose()

        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            lease_rows = conn.execute(
                text(
                    "SELECT entitlement_type, extension_authorization_id "
                    "FROM entertainment_session_leases ORDER BY sequence_number"
                )
            ).fetchall()
            assert lease_rows == [("wallet", None), ("wallet", None)]
            report_rows = conn.execute(
                text(
                    "SELECT settlement_outcome, reported_active_seconds "
                    "FROM entertainment_lease_reports ORDER BY reported_active_seconds DESC"
                )
            ).fetchall()
            assert report_rows == [("settled_spend", 20), ("settled_zero", 0)]
        check_engine.dispose()

        # Zero Stage 3.2 artifacts exist, so downgrade -1 succeeds and preserves Stage 3.1 rows.
        command.downgrade(alembic_cfg, REV_0005)
        post_down = build_engine(db_url)
        with post_down.connect() as conn:
            assert MigrationContext.configure(conn).get_current_revision() == REV_0005
            assert (
                conn.execute(text("SELECT COUNT(*) FROM entertainment_lease_reports")).scalar_one()
                == 2
            )
        post_down.dispose()

    def test_offline_sql_generation_rejected_for_upgrade_and_downgrade(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "offline_0006.db"
        alembic_cfg, db_url = _make_alembic_config(db_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)
        command.upgrade(alembic_cfg, REV_0005)

        out_up = io.StringIO()
        alembic_cfg.output_buffer = out_up
        with pytest.raises(RuntimeError, match="requires online execution"):
            command.upgrade(alembic_cfg, f"{REV_0005}:{REV_0006}", sql=True)
        assert "debt_lots" not in out_up.getvalue()

        out_down = io.StringIO()
        alembic_cfg.output_buffer = out_down
        with pytest.raises(RuntimeError, match="requires online execution"):
            command.downgrade(alembic_cfg, f"{REV_0006}:{REV_0005}", sql=True)

    def test_preflight_rejects_mismatched_stage31_index_and_existing_extension_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Case 1: Mismatched Stage 3.1 partial unique index predicate
        db_idx = tmp_path / "bad_idx_0006.db"
        cfg_idx, url_idx = _make_alembic_config(db_idx)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_idx)
        command.upgrade(cfg_idx, REV_0005)
        eng_idx = build_engine(url_idx)
        with eng_idx.begin() as conn:
            conn.execute(text("DROP INDEX uq_entertainment_lease_single_unsettled"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX uq_entertainment_lease_single_unsettled "
                    "ON entertainment_session_leases (entertainment_session_id) "
                    "WHERE status = 'active'"
                )
            )
        eng_idx.dispose()

        with pytest.raises(RuntimeError, match="uq_entertainment_lease_single_unsettled"):
            command.upgrade(cfg_idx, "head")

        # Case 2: Existing historical extension lease on 0005
        db_ext = tmp_path / "bad_ext_lease_0006.db"
        cfg_ext, url_ext = _make_alembic_config(db_ext)
        monkeypatch.setenv("TYMORA_DATABASE_URL", url_ext)
        command.upgrade(cfg_ext, REV_0005)
        now_s = _utc_now().strftime("%Y-%m-%d %H:%M:%S")
        es_id = uuid4()
        eng_ext = build_engine(url_ext)
        with eng_ext.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO entertainment_sessions "
                    "(id, activity_label, status, started_at, total_active_seconds, created_at, updated_at) "
                    "VALUES (:id, 'Game', 'active', :ts, 0, :ts, :ts)"
                ),
                {"id": es_id.hex, "ts": now_s},
            )
            conn.execute(
                text(
                    "INSERT INTO entertainment_session_leases "
                    "(id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, "
                    "status, issued_at, expires_at, created_at, updated_at) "
                    "VALUES (:id, :es, 1, 'extension', 30, 'settled', :ts, :ts, :ts, :ts)"
                ),
                {"id": uuid4().hex, "es": es_id.hex, "ts": now_s},
            )
        eng_ext.dispose()

        with pytest.raises(RuntimeError, match="entitlement_type = 'extension'"):
            command.upgrade(cfg_ext, "head")


class TestMigration0006ConstraintsAndInvariants:
    def test_entertainment_policy_bounds_and_single_active(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, _, engine = _create_0006_db(tmp_path, monkeypatch, "policy_checks.db")
        with immediate_transaction(engine) as session:
            session.add(EntertainmentPolicy(is_active=True))

        # Second active policy blocked
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(EntertainmentPolicy(is_active=True))

        # max_outstanding_debt_seconds < max_extension_seconds blocked
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    EntertainmentPolicy(
                        max_extension_seconds=900,
                        max_outstanding_debt_seconds=899,
                        is_active=False,
                    )
                )

        # Overflow > POSTGRES_INT32_MAX blocked
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(
                    EntertainmentPolicy(
                        max_lease_seconds=POSTGRES_INT32_MAX + 1,
                        is_active=False,
                    )
                )

        # Zero rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as session:
                session.add(EntertainmentPolicy(max_extension_seconds=0, is_active=False))
        engine.dispose()

    def test_extension_authorization_state_machine_constraints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, _, engine = _create_0006_db(tmp_path, monkeypatch, "auth_states.db")
        now = _utc_now()

        def _base_ids():
            with immediate_transaction(engine) as s:
                rp = RewardPolicy(is_active=True, created_at=now)
                ep = EntertainmentPolicy(is_active=True, created_at=now)
                es = EntertainmentSession(
                    activity_label="Video", status="completed", started_at=now, ended_at=now
                )
                s.add_all([rp, ep, es])
                s.flush()
                req = EntertainmentExtensionRequest(
                    entertainment_session_id=es.id,
                    policy_id=ep.id,
                    reward_policy_id=rp.id,
                    requested_seconds=900,
                    quoted_outstanding_debt_seconds=900,
                    quoted_productive_repayment_seconds=450,
                    created_at=now,
                    expires_at=now + timedelta(seconds=300),
                )
                s.add(req)
                s.flush()
                return ep.id, es.id, req.id

        ep_id, es_id, req_id = _base_ids()

        def _new_req(session_id: UUID) -> UUID:
            with immediate_transaction(engine) as s:
                rp_id = s.execute(text("SELECT id FROM reward_policies LIMIT 1")).scalar_one()
                req = EntertainmentExtensionRequest(
                    entertainment_session_id=session_id,
                    policy_id=ep_id,
                    reward_policy_id=UUID(rp_id),
                    requested_seconds=900,
                    quoted_outstanding_debt_seconds=900,
                    quoted_productive_repayment_seconds=450,
                    created_at=now,
                    expires_at=now + timedelta(seconds=300),
                )
                s.add(req)
                s.flush()
                return req.id

        # Valid consumed, released, revoked, and active rows
        r_released = _new_req(es_id)
        r_revoked = _new_req(es_id)
        r_active = _new_req(es_id)
        with immediate_transaction(engine) as s:
            s.add(
                ExtensionAuthorization(
                    request_id=req_id,
                    entertainment_session_id=es_id,
                    policy_id=ep_id,
                    approved_seconds=900,
                    consumed_seconds=900,
                    released_seconds=0,
                    status="consumed",
                    idempotency_key=str(uuid4()),
                    confirmed_at=now,
                    released_at=None,
                    resolved_at=now,
                    revocation_reason=None,
                )
            )
        with immediate_transaction(engine) as s:
            s.add(
                ExtensionAuthorization(
                    request_id=r_released,
                    entertainment_session_id=es_id,
                    policy_id=ep_id,
                    approved_seconds=900,
                    consumed_seconds=18,
                    released_seconds=882,
                    status="released",
                    idempotency_key=str(uuid4()),
                    confirmed_at=now,
                    released_at=now,
                    resolved_at=now,
                    revocation_reason=None,
                )
            )
        with immediate_transaction(engine) as s:
            s.add(
                ExtensionAuthorization(
                    request_id=r_revoked,
                    entertainment_session_id=es_id,
                    policy_id=ep_id,
                    approved_seconds=900,
                    consumed_seconds=18,
                    released_seconds=882,
                    status="revoked",
                    idempotency_key=str(uuid4()),
                    confirmed_at=now,
                    released_at=now,
                    resolved_at=now,
                    revocation_reason="owner_revoked",
                )
            )
        with immediate_transaction(engine) as s:
            s.add(
                ExtensionAuthorization(
                    request_id=r_active,
                    entertainment_session_id=es_id,
                    policy_id=ep_id,
                    approved_seconds=900,
                    consumed_seconds=0,
                    released_seconds=0,
                    status="active",
                    idempotency_key=str(uuid4()),
                    confirmed_at=now,
                    released_at=None,
                    resolved_at=None,
                    revocation_reason=None,
                )
            )

        # Second active auth for same session blocked by partial unique index
        bad_req = _new_req(es_id)
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    ExtensionAuthorization(
                        request_id=bad_req,
                        entertainment_session_id=es_id,
                        policy_id=ep_id,
                        approved_seconds=900,
                        consumed_seconds=0,
                        released_seconds=0,
                        status="active",
                        idempotency_key=str(uuid4()),
                        confirmed_at=now,
                    )
                )

        # Invalid state combinations rejected
        invalid_cases = [
            # revoked with blank reason
            dict(consumed_seconds=0, released_seconds=900, status="revoked", released_at=now, resolved_at=now, revocation_reason="   "),
            # revoked with NULL reason
            dict(consumed_seconds=0, released_seconds=900, status="revoked", released_at=now, resolved_at=now, revocation_reason=None),
            # released with non-null reason
            dict(consumed_seconds=0, released_seconds=900, status="released", released_at=now, resolved_at=now, revocation_reason="bad"),
            # released with wrong released_seconds sum
            dict(consumed_seconds=100, released_seconds=700, status="released", released_at=now, resolved_at=now, revocation_reason=None),
            # consumed with released_at set
            dict(consumed_seconds=900, released_seconds=0, status="consumed", released_at=now, resolved_at=now, revocation_reason=None),
            # consumed with consumed < approved
            dict(consumed_seconds=899, released_seconds=0, status="consumed", released_at=None, resolved_at=now, revocation_reason=None),
            # unknown status
            dict(consumed_seconds=0, released_seconds=0, status="expired", released_at=None, resolved_at=None, revocation_reason=None),
        ]
        for kwargs in invalid_cases:
            inv_req = _new_req(es_id)
            with pytest.raises(IntegrityError):
                with immediate_transaction(engine) as s:
                    s.add(
                        ExtensionAuthorization(
                            request_id=inv_req,
                            entertainment_session_id=es_id,
                            policy_id=ep_id,
                            approved_seconds=900,
                            idempotency_key=str(uuid4()),
                            confirmed_at=now,
                            **kwargs,
                        )
                    )
        engine.dispose()

    def test_lease_report_debt_settlement_constraints_and_no_cascade_delete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, _, engine = _create_0006_db(tmp_path, monkeypatch, "debt_constraints.db")
        now = _utc_now()
        with immediate_transaction(engine) as s:
            g = _seed_stage32_graph(s)
            es_id = g["es"].id
            auth_id = g["auth"].id
            report_id = g["report"].id
            fs_id = g["fs"].id
            settlement_id = g["settlement"].id
            debt_lot_id = g["debt_lot"].id
            rp_id = g["rp"].id

        # Wallet lease with non-null extension_authorization_id rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentSessionLease(
                        entertainment_session_id=es_id,
                        extension_authorization_id=auth_id,
                        sequence_number=2,
                        entitlement_type="wallet",
                        authorized_seconds=30,
                        status="settled",
                        issued_at=now,
                        expires_at=now + timedelta(seconds=30),
                    )
                )

        # Extension lease with null extension_authorization_id rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentSessionLease(
                        entertainment_session_id=es_id,
                        extension_authorization_id=None,
                        sequence_number=3,
                        entitlement_type="extension",
                        authorized_seconds=30,
                        status="settled",
                        issued_at=now,
                        expires_at=now + timedelta(seconds=30),
                    )
                )

        # settled_debt with 0 seconds rejected
        with immediate_transaction(engine) as s:
            l2 = EntertainmentSessionLease(
                entertainment_session_id=es_id,
                extension_authorization_id=auth_id,
                sequence_number=4,
                entitlement_type="extension",
                authorized_seconds=30,
                status="settled",
                issued_at=now,
                expires_at=now + timedelta(seconds=30),
            )
            s.add(l2)
            s.flush()
            l2_id = l2.id
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentLeaseReport(
                        lease_id=l2_id,
                        reported_active_seconds=0,
                        idempotency_key=str(uuid4()),
                        settlement_outcome="settled_debt",
                        wallet_transaction_id=None,
                        reported_at=now,
                    )
                )

        # settled_debt with non-null wallet_transaction_id rejected
        with immediate_transaction(engine) as s:
            tx = WalletTransaction(transaction_type="earn", amount_seconds=10, created_at=now)
            s.add(tx)
            s.flush()
            tx_id = tx.id
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentLeaseReport(
                        lease_id=l2_id,
                        reported_active_seconds=10,
                        idempotency_key=str(uuid4()),
                        settlement_outcome="settled_debt",
                        wallet_transaction_id=tx_id,
                        reported_at=now,
                    )
                )

        # Duplicate DebtLot per lease_report rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    DebtLot(
                        extension_authorization_id=auth_id,
                        lease_report_id=report_id,
                        amount_seconds=5,
                        created_at=now,
                    )
                )

        # Duplicate FocusRewardSettlement per focus_session rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    FocusRewardSettlement(
                        focus_session_id=fs_id,
                        gross_reward_seconds=0,
                        debt_repaid_seconds=0,
                        wallet_requested_seconds=0,
                        wallet_granted_seconds=0,
                        cap_forfeited_seconds=0,
                        created_at=now,
                    )
                )

        # Conservation equation violated rejected
        with immediate_transaction(engine) as s:
            fs2 = FocusSession(
                policy_id=rp_id,
                title="Second",
                category="reading",
                session_mode="manual_online",
                status="completed",
                started_at=now,
                ended_at=now,
                total_active_seconds=0,
                reward_seconds_granted=0,
            )
            s.add(fs2)
            s.flush()
            fs2_id = fs2.id
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    FocusRewardSettlement(
                        focus_session_id=fs2_id,
                        gross_reward_seconds=10,
                        debt_repaid_seconds=4,
                        wallet_requested_seconds=5,
                        wallet_granted_seconds=5,
                        cap_forfeited_seconds=0,
                        created_at=now,
                    )
                )

        # Duplicate DebtRepaymentAllocation per (settlement_id, debt_lot_id) rejected
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.add(
                    DebtRepaymentAllocation(
                        settlement_id=settlement_id,
                        debt_lot_id=debt_lot_id,
                        seconds_repaid=1,
                        created_at=now,
                    )
                )

        # No cascade delete on accounting/audit parents
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.execute(
                    text("DELETE FROM extension_authorizations WHERE id = :id"),
                    {"id": auth_id.hex},
                )
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.execute(
                    text("DELETE FROM debt_lots WHERE id = :id"),
                    {"id": debt_lot_id.hex},
                )
        with pytest.raises(IntegrityError):
            with immediate_transaction(engine) as s:
                s.execute(
                    text("DELETE FROM focus_reward_settlements WHERE id = :id"),
                    {"id": settlement_id.hex},
                )
        engine.dispose()


class TestMigration0006DowngradeRefusals:
    @pytest.mark.parametrize(
        "category",
        [
            "policy",
            "request",
            "auth_active",
            "auth_consumed",
            "auth_released",
            "auth_revoked",
            "debt_lot",
            "settlement_zero_gross",
            "repayment_allocation",
            "extension_lease",
            "extension_report_zero",
            "extension_report_debt",
        ],
    )
    def test_downgrade_refuses_every_stage32_artifact_category(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: str
    ) -> None:
        alembic_cfg, db_url, engine = _create_0006_db(tmp_path, monkeypatch, f"refuse_{category}.db")
        now = _utc_now()
        with immediate_transaction(engine) as s:
            if category == "policy":
                s.add(EntertainmentPolicy(is_active=True, created_at=now))
            elif category == "request":
                rp = RewardPolicy(is_active=True, created_at=now)
                ep = EntertainmentPolicy(is_active=True, created_at=now)
                es = EntertainmentSession(activity_label="Vid", status="active", started_at=now)
                s.add_all([rp, ep, es])
                s.flush()
                s.add(
                    EntertainmentExtensionRequest(
                        entertainment_session_id=es.id,
                        policy_id=ep.id,
                        reward_policy_id=rp.id,
                        requested_seconds=900,
                        quoted_outstanding_debt_seconds=900,
                        quoted_productive_repayment_seconds=450,
                        created_at=now,
                        expires_at=now + timedelta(seconds=300),
                    )
                )
            elif category.startswith("auth_"):
                status = category.removeprefix("auth_")
                rp = RewardPolicy(is_active=True, created_at=now)
                ep = EntertainmentPolicy(is_active=True, created_at=now)
                es = EntertainmentSession(activity_label="Vid", status="active", started_at=now)
                s.add_all([rp, ep, es])
                s.flush()
                req = EntertainmentExtensionRequest(
                    entertainment_session_id=es.id,
                    policy_id=ep.id,
                    reward_policy_id=rp.id,
                    requested_seconds=900,
                    quoted_outstanding_debt_seconds=900,
                    quoted_productive_repayment_seconds=450,
                    created_at=now,
                    expires_at=now + timedelta(seconds=300),
                )
                s.add(req)
                s.flush()
                kwargs = {
                    "active": dict(consumed_seconds=0, released_seconds=0, released_at=None, resolved_at=None, revocation_reason=None),
                    "consumed": dict(consumed_seconds=900, released_seconds=0, released_at=None, resolved_at=now, revocation_reason=None),
                    "released": dict(consumed_seconds=100, released_seconds=800, released_at=now, resolved_at=now, revocation_reason=None),
                    "revoked": dict(consumed_seconds=100, released_seconds=800, released_at=now, resolved_at=now, revocation_reason="manual"),
                }[status]
                s.add(
                    ExtensionAuthorization(
                        request_id=req.id,
                        entertainment_session_id=es.id,
                        policy_id=ep.id,
                        approved_seconds=900,
                        status=status,
                        idempotency_key=str(uuid4()),
                        confirmed_at=now,
                        **kwargs,
                    )
                )
            elif category == "settlement_zero_gross":
                rp = RewardPolicy(is_active=True, created_at=now)
                s.add(rp)
                s.flush()
                fs = FocusSession(
                    policy_id=rp.id,
                    title="Short",
                    category="coding",
                    session_mode="manual_online",
                    status="completed",
                    started_at=now,
                    ended_at=now,
                    total_active_seconds=10,
                    reward_seconds_granted=0,
                )
                s.add(fs)
                s.flush()
                s.add(
                    FocusRewardSettlement(
                        focus_session_id=fs.id,
                        gross_reward_seconds=0,
                        debt_repaid_seconds=0,
                        wallet_requested_seconds=0,
                        wallet_granted_seconds=0,
                        cap_forfeited_seconds=0,
                        created_at=now,
                    )
                )
            elif category == "extension_report_zero":
                rp = RewardPolicy(is_active=True, created_at=now)
                ep = EntertainmentPolicy(is_active=True, created_at=now)
                es = EntertainmentSession(activity_label="Vid", status="active", started_at=now)
                s.add_all([rp, ep, es])
                s.flush()
                req = EntertainmentExtensionRequest(
                    entertainment_session_id=es.id,
                    policy_id=ep.id,
                    reward_policy_id=rp.id,
                    requested_seconds=900,
                    quoted_outstanding_debt_seconds=900,
                    quoted_productive_repayment_seconds=450,
                    created_at=now,
                    expires_at=now + timedelta(seconds=300),
                )
                s.add(req)
                s.flush()
                auth = ExtensionAuthorization(
                    request_id=req.id,
                    entertainment_session_id=es.id,
                    policy_id=ep.id,
                    approved_seconds=900,
                    status="active",
                    idempotency_key=str(uuid4()),
                    confirmed_at=now,
                )
                s.add(auth)
                s.flush()
                l2 = EntertainmentSessionLease(
                    entertainment_session_id=es.id,
                    extension_authorization_id=auth.id,
                    sequence_number=1,
                    entitlement_type="extension",
                    authorized_seconds=30,
                    status="settled",
                    issued_at=now,
                    expires_at=now + timedelta(seconds=30),
                )
                s.add(l2)
                s.flush()
                s.add(
                    EntertainmentLeaseReport(
                        lease_id=l2.id,
                        reported_active_seconds=0,
                        idempotency_key=str(uuid4()),
                        settlement_outcome="settled_zero",
                        wallet_transaction_id=None,
                        reported_at=now,
                    )
                )
            elif category in {
                "debt_lot",
                "repayment_allocation",
                "extension_lease",
                "extension_report_debt",
            }:
                _seed_stage32_graph(s)
        engine.dispose()

        with pytest.raises(
            RuntimeError,
            match="Cannot downgrade 0006_debt_accounting_and_extensions",
        ) as exc_info:
            command.downgrade(alembic_cfg, REV_0005)
        if category == "extension_report_zero":
            assert "extension_reports=1" in str(exc_info.value)
            assert "debt_lots=0" in str(exc_info.value)

        check_engine = build_engine(db_url)
        with check_engine.connect() as conn:
            assert MigrationContext.configure(conn).get_current_revision() == REV_0011
            assert conn.execute(text("PRAGMA foreign_keys;")).scalar_one() == 1
        check_engine.dispose()
