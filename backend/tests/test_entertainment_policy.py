"""Tests for EntertainmentPolicy startup bootstrap and FastAPI lifespan integration."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database.session import build_engine, immediate_transaction
import app.main as main_module
from app.models.policy import EntertainmentPolicy, RewardPolicy
from app.services import entertainment_policy_service
from app.services.entertainment_policy_service import (
    DEFAULT_MAX_EXTENSION_SECONDS,
    DEFAULT_MAX_LEASE_SECONDS,
    DEFAULT_MAX_OUTSTANDING_DEBT_SECONDS,
    EntertainmentPolicyInitializationError,
    initialize_default_entertainment_policy,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _migrate_sqlite_db(db_path: Path) -> str:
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
    )


class TestEntertainmentPolicyBootstrap:
    def test_empty_table_seeds_default_policy_and_persists_after_commit(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_seed.db")
        engine = build_engine(db_url)
        try:
            policy_id = initialize_default_entertainment_policy(engine)
        finally:
            engine.dispose()

        verify_engine = build_engine(db_url)
        try:
            with verify_engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT id, max_extension_seconds, max_outstanding_debt_seconds, "
                        "max_lease_seconds, is_active FROM entertainment_policies"
                    )
                ).fetchall()
            assert len(rows) == 1
            row = rows[0]
            assert UUID(row[0]) == policy_id
            assert row[1] == DEFAULT_MAX_EXTENSION_SECONDS == 900
            assert row[2] == DEFAULT_MAX_OUTSTANDING_DEBT_SECONDS == 3600
            assert row[3] == DEFAULT_MAX_LEASE_SECONDS == 30
            assert row[4] == 1
        finally:
            verify_engine.dispose()

    def test_repeated_initialization_preserves_same_active_policy(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_idempotent.db")
        engine = build_engine(db_url)
        try:
            first_id = initialize_default_entertainment_policy(engine)
            second_id = initialize_default_entertainment_policy(engine)
            assert second_id == first_id
        finally:
            engine.dispose()

        verify_engine = build_engine(db_url)
        try:
            with Session(verify_engine) as session:
                policies = session.execute(select(EntertainmentPolicy)).scalars().all()
                assert len(policies) == 1
                policy = policies[0]
                assert policy.id == first_id
                assert policy.max_extension_seconds == 900
                assert policy.max_outstanding_debt_seconds == 3600
                assert policy.max_lease_seconds == 30
                assert policy.is_active is True
        finally:
            verify_engine.dispose()

    def test_preserves_existing_custom_active_policy_unchanged(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_custom_active.db")
        engine = build_engine(db_url)
        inactive_id = uuid4()
        active_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(
                EntertainmentPolicy(
                    id=inactive_id,
                    max_extension_seconds=600,
                    max_outstanding_debt_seconds=1800,
                    max_lease_seconds=20,
                    is_active=False,
                )
            )
            session.flush()
            session.add(
                EntertainmentPolicy(
                    id=active_id,
                    max_extension_seconds=1200,
                    max_outstanding_debt_seconds=4800,
                    max_lease_seconds=45,
                    is_active=True,
                )
            )
        engine.dispose()

        restart_engine = build_engine(db_url)
        try:
            returned_id = initialize_default_entertainment_policy(restart_engine)
            assert returned_id == active_id
        finally:
            restart_engine.dispose()

        verify_engine = build_engine(db_url)
        try:
            with Session(verify_engine) as session:
                all_rows = session.execute(select(EntertainmentPolicy)).scalars().all()
                assert len(all_rows) == 2
                active = session.get(EntertainmentPolicy, active_id)
                assert active is not None
                assert active.max_extension_seconds == 1200
                assert active.max_outstanding_debt_seconds == 4800
                assert active.max_lease_seconds == 45
                assert active.is_active is True
                inactive = session.get(EntertainmentPolicy, inactive_id)
                assert inactive is not None
                assert inactive.is_active is False
        finally:
            verify_engine.dispose()

    def test_fails_when_historical_rows_exist_with_zero_active_policies(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_no_active.db")
        engine = build_engine(db_url)
        with immediate_transaction(engine) as session:
            session.add(
                EntertainmentPolicy(
                    id=uuid4(),
                    max_extension_seconds=600,
                    max_outstanding_debt_seconds=1800,
                    max_lease_seconds=20,
                    is_active=False,
                )
            )
        try:
            with pytest.raises(
                EntertainmentPolicyInitializationError,
                match="no active policy",
            ):
                initialize_default_entertainment_policy(engine)
        finally:
            engine.dispose()

        verify_engine = build_engine(db_url)
        try:
            with verify_engine.connect() as conn:
                rows = conn.execute(
                    text("SELECT is_active FROM entertainment_policies")
                ).fetchall()
            assert rows == [(0,)]
        finally:
            verify_engine.dispose()

    def test_fails_when_multiple_active_policies_exist(self, tmp_path: Path) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_multi_active.db")
        engine = build_engine(db_url)
        with immediate_transaction(engine) as session:
            # Drop partial unique index in test fixture only to simulate corrupted state.
            session.execute(text("DROP INDEX uq_entertainment_policies_single_active;"))
            session.add(EntertainmentPolicy(is_active=True))
            session.add(EntertainmentPolicy(is_active=True))
        try:
            with pytest.raises(
                EntertainmentPolicyInitializationError,
                match="found 2 active policies",
            ):
                initialize_default_entertainment_policy(engine)
        finally:
            engine.dispose()

    def test_failed_initialization_rolls_back_without_partial_rows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_rollback.db")
        engine = build_engine(db_url)

        def _failing_create(
            _session: Session, _policy: EntertainmentPolicy
        ) -> EntertainmentPolicy:
            raise RuntimeError("simulated entertainment policy insert failure")

        monkeypatch.setattr(
            entertainment_policy_service,
            "_create_entertainment_policy",
            _failing_create,
        )
        try:
            with pytest.raises(
                RuntimeError, match="simulated entertainment policy insert failure"
            ):
                initialize_default_entertainment_policy(engine)
        finally:
            engine.dispose()

        verify_engine = build_engine(db_url)
        try:
            with verify_engine.connect() as conn:
                count = conn.execute(
                    text("SELECT COUNT(*) FROM entertainment_policies")
                ).scalar_one()
            assert count == 0
        finally:
            verify_engine.dispose()

    def test_concurrent_initializers_create_exactly_one_active_default_policy(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_concurrent.db")
        barrier = Barrier(4)

        def _initialize_from_independent_engine() -> UUID:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                return initialize_default_entertainment_policy(worker_engine)
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(_initialize_from_independent_engine) for _ in range(4)
            ]
            results = [future.result() for future in futures]

        assert len(results) == 4
        assert len(set(results)) == 1

        verify_engine = build_engine(db_url, busy_timeout_ms=5000)
        try:
            with verify_engine.connect() as conn:
                total = conn.execute(
                    text("SELECT COUNT(*) FROM entertainment_policies")
                ).scalar_one()
                active_ids = conn.execute(
                    text("SELECT id FROM entertainment_policies WHERE is_active = 1")
                ).scalars().all()
            assert total == 1
            assert len(active_ids) == 1
            assert UUID(active_ids[0]) == results[0]
        finally:
            verify_engine.dispose()


class TestEntertainmentPolicyLifespan:
    def test_lifespan_seeds_both_reward_and_entertainment_policies_in_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_lifespan.db")
        call_order: list[str] = []

        real_reward_init = main_module.initialize_default_policy
        real_ent_init = main_module.initialize_default_entertainment_policy
        real_recover = main_module.recover_interrupted_focus_sessions

        def _spy_reward(eng: Engine) -> UUID:
            call_order.append("reward_policy")
            return real_reward_init(eng)

        def _spy_ent(eng: Engine) -> UUID:
            call_order.append("entertainment_policy")
            return real_ent_init(eng)

        def _spy_recover(eng: Engine) -> None:
            call_order.append("recover_focus")
            real_recover(eng)

        monkeypatch.setattr(main_module, "initialize_default_policy", _spy_reward)
        monkeypatch.setattr(
            main_module, "initialize_default_entertainment_policy", _spy_ent
        )
        monkeypatch.setattr(
            main_module, "recover_interrupted_focus_sessions", _spy_recover
        )

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000"):
            assert call_order == [
                "reward_policy",
                "entertainment_policy",
                "recover_focus",
            ]
            with application.state.db_session_factory() as session:
                reward_rows = session.execute(select(RewardPolicy)).scalars().all()
                ent_rows = session.execute(select(EntertainmentPolicy)).scalars().all()
                assert len(reward_rows) == 1
                assert len(ent_rows) == 1
                assert ent_rows[0].max_extension_seconds == 900
                assert ent_rows[0].max_outstanding_debt_seconds == 3600
                assert ent_rows[0].max_lease_seconds == 30
                assert ent_rows[0].is_active is True

    def test_lifespan_clears_state_and_disposes_engine_on_entertainment_policy_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_lifespan_fail.db")
        engine = build_engine(db_url)
        with immediate_transaction(engine) as session:
            session.add(EntertainmentPolicy(is_active=False))
        engine.dispose()

        disposed: list[Engine] = []
        real_dispose = Engine.dispose
        monkeypatch.setattr(
            Engine,
            "dispose",
            lambda self_eng, close=True: (
                disposed.append(self_eng),
                real_dispose(self_eng, close=close),
            )[1],
        )

        application = main_module.create_app(_make_settings(db_url))
        with pytest.raises(
            EntertainmentPolicyInitializationError, match="no active policy"
        ):
            with TestClient(application, base_url="http://127.0.0.1:8000"):
                pass

        assert len(disposed) == 1
        assert application.state.db_engine is None
        assert application.state.db_session_factory is None
        assert application.state.default_policy_id is None

    def test_no_entertainment_policy_http_endpoints_registered(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "ent_no_routes.db")
        application = main_module.create_app(_make_settings(db_url))
        route_paths = {getattr(route, "path", "") for route in application.routes}
        assert "/api/v1/entertainment-policy" not in route_paths
        assert all("entertainment-policy" not in path for path in route_paths)
