"""Tests for FastAPI lifespan, default RewardPolicy initialization, and DB dependencies."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Annotated
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi import Depends
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.database.dependencies import (
    DatabaseStateError,
    get_db_engine,
    get_db_session,
    get_session_factory,
)
from app.database.session import build_engine, immediate_transaction
import app.main as main_module
from app.models.policy import RewardPolicy
from app.repositories import policy_repository
from app.services.policy_service import (
    DEFAULT_CREDIT_EXPIRY_SECONDS,
    DEFAULT_EARN_RATIO_DENOMINATOR,
    DEFAULT_EARN_RATIO_NUMERATOR,
    DEFAULT_MAX_BALANCE_SECONDS,
    DEFAULT_MIN_EARNING_INTERVAL_SECONDS,
    PolicyInitializationError,
    initialize_default_policy,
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


class TestApplicationLifespan:
    def test_engine_created_only_during_lifespan_and_disposed_on_shutdown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "lifespan.db")
        created_engines: list[Engine] = []
        disposed_engines: list[Engine] = []

        real_build_engine = main_module.build_engine
        real_dispose = Engine.dispose

        def _spy_build_engine(url: str, busy_timeout_ms: int = 5000) -> Engine:
            eng = real_build_engine(url, busy_timeout_ms=busy_timeout_ms)
            created_engines.append(eng)
            return eng

        def _spy_dispose(self_engine: Engine, close: bool = True) -> None:
            disposed_engines.append(self_engine)
            real_dispose(self_engine, close=close)

        monkeypatch.setattr(main_module, "build_engine", _spy_build_engine)
        monkeypatch.setattr(Engine, "dispose", _spy_dispose)

        application = main_module.create_app(_make_settings(db_url))
        assert len(created_engines) == 0
        assert application.state.db_engine is None
        assert application.state.db_session_factory is None
        assert application.state.default_policy_id is None

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            assert len(created_engines) == 1
            assert application.state.db_engine is created_engines[0]
            assert application.state.db_session_factory is not None
            assert application.state.default_policy_id is not None

            health = client.get("/api/v1/health", headers={"Host": "127.0.0.1:8000"})
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "service": "tymora", "version": "0.1.0"}

        assert created_engines[0] in disposed_engines
        assert application.state.db_engine is None
        assert application.state.db_session_factory is None
        assert application.state.default_policy_id is None

    def test_startup_failure_on_unmigrated_database_disposes_engine(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        unmigrated_url = f"sqlite:///{(tmp_path / 'unmigrated.db').as_posix()}"
        disposed: list[Engine] = []
        real_dispose = Engine.dispose

        def _spy_dispose(self_engine: Engine, close: bool = True) -> None:
            disposed.append(self_engine)
            real_dispose(self_engine, close=close)

        monkeypatch.setattr(Engine, "dispose", _spy_dispose)
        application = main_module.create_app(_make_settings(unmigrated_url))

        with pytest.raises(OperationalError, match="no such table: reward_policies"):
            with TestClient(application, base_url="http://127.0.0.1:8000"):
                pass

        assert len(disposed) == 1
        assert application.state.db_engine is None
        assert application.state.db_session_factory is None

    def test_multiple_app_instances_do_not_share_global_engine(self, tmp_path: Path) -> None:
        db_url_a = _migrate_sqlite_db(tmp_path / "app_a.db")
        db_url_b = _migrate_sqlite_db(tmp_path / "app_b.db")

        app_a = main_module.create_app(_make_settings(db_url_a))
        app_b = main_module.create_app(_make_settings(db_url_b))

        with (
            TestClient(app_a, base_url="http://127.0.0.1:8000"),
            TestClient(app_b, base_url="http://127.0.0.1:8000"),
        ):
            assert app_a.state.db_engine is not None
            assert app_b.state.db_engine is not None
            assert app_a.state.db_engine is not app_b.state.db_engine
            assert app_a.state.db_session_factory is not app_b.state.db_session_factory
            assert app_a.state.default_policy_id != app_b.state.default_policy_id


class TestDefaultPolicyInitialization:
    def test_seeds_single_default_policy_and_preserves_across_restarts(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "seed_policy.db")
        settings = _make_settings(db_url)

        app_first = main_module.create_app(settings)
        with TestClient(app_first, base_url="http://127.0.0.1:8000"):
            first_id = app_first.state.default_policy_id

        app_second = main_module.create_app(settings)
        with TestClient(app_second, base_url="http://127.0.0.1:8000"):
            assert app_second.state.default_policy_id == first_id
            with app_second.state.db_session_factory() as session:
                policies = session.execute(select(RewardPolicy)).scalars().all()
                assert len(policies) == 1
                policy = policies[0]
                assert policy.id == first_id
                assert policy.earn_ratio_numerator == DEFAULT_EARN_RATIO_NUMERATOR
                assert policy.earn_ratio_denominator == DEFAULT_EARN_RATIO_DENOMINATOR
                assert policy.max_balance_seconds == DEFAULT_MAX_BALANCE_SECONDS
                assert policy.credit_expiry_seconds == DEFAULT_CREDIT_EXPIRY_SECONDS
                assert policy.min_earning_interval_seconds == DEFAULT_MIN_EARNING_INTERVAL_SECONDS
                assert policy.is_active is True

    def test_preserves_custom_existing_active_policy(self, tmp_path: Path) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "custom_active.db")
        engine = build_engine(db_url)
        custom_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=custom_id, max_balance_seconds=7200, is_active=False))
            session.flush()
            active_id = uuid4()
            session.add(
                RewardPolicy(
                    id=active_id,
                    earn_ratio_numerator=3,
                    earn_ratio_denominator=2,
                    max_balance_seconds=5400,
                    credit_expiry_seconds=86400,
                    min_earning_interval_seconds=120,
                    is_active=True,
                )
            )
        engine.dispose()

        application = main_module.create_app(_make_settings(db_url))
        with TestClient(application, base_url="http://127.0.0.1:8000"):
            assert application.state.default_policy_id == active_id
            with application.state.db_session_factory() as session:
                all_rows = session.execute(select(RewardPolicy)).scalars().all()
                assert len(all_rows) == 2
                active = session.get(RewardPolicy, active_id)
                assert active is not None
                assert active.earn_ratio_numerator == 3
                assert active.earn_ratio_denominator == 2
                assert active.max_balance_seconds == 5400

    def test_fails_startup_when_historical_policies_exist_with_none_active(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "no_active.db")
        engine = build_engine(db_url)
        inactive_id = uuid4()
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(id=inactive_id, max_balance_seconds=3600, is_active=False))
        engine.dispose()

        disposed: list[Engine] = []
        real_dispose = Engine.dispose
        monkeypatch.setattr(
            Engine,
            "dispose",
            lambda self_eng, close=True: (disposed.append(self_eng), real_dispose(self_eng, close=close))[1],
        )

        application = main_module.create_app(_make_settings(db_url))
        with pytest.raises(PolicyInitializationError, match="no active policy"):
            with TestClient(application, base_url="http://127.0.0.1:8000"):
                pass

        assert len(disposed) == 1
        assert application.state.db_engine is None
        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            rows = conn.execute(text("SELECT id, is_active FROM reward_policies")).fetchall()
            assert len(rows) == 1
            assert rows[0][1] == 0
        verify_engine.dispose()

    def test_fails_clearly_when_corrupted_multiple_active_policies_exist(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "multi_active.db")
        engine = build_engine(db_url)
        with immediate_transaction(engine) as session:
            # Simulate legacy/corrupted DB by removing partial unique index in test fixture only.
            session.execute(text("DROP INDEX uq_reward_policies_single_active;"))
            session.add(RewardPolicy(is_active=True))
            session.add(RewardPolicy(is_active=True))

        with pytest.raises(PolicyInitializationError, match="found 2 active policies"):
            initialize_default_policy(engine)
        engine.dispose()

    def test_concurrent_startup_initializers_create_exactly_one_policy(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "concurrent_seed.db")
        barrier = Barrier(4)

        def _initialize_from_independent_engine() -> UUID:
            worker_engine = build_engine(db_url, busy_timeout_ms=5000)
            try:
                barrier.wait(timeout=10)
                return initialize_default_policy(worker_engine)
            finally:
                worker_engine.dispose()

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(_initialize_from_independent_engine) for _ in range(4)]
            results = [future.result() for future in futures]

        assert len(results) == 4
        assert len(set(results)) == 1

        verify_engine = build_engine(db_url, busy_timeout_ms=5000)
        try:
            with verify_engine.connect() as conn:
                total_count = conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one()
                active_rows = conn.execute(
                    text("SELECT id FROM reward_policies WHERE is_active = 1")
                ).scalars().all()
            assert total_count == 1
            assert len(active_rows) == 1
            assert UUID(active_rows[0]) == results[0]
        finally:
            verify_engine.dispose()

    def test_failed_policy_initialization_rolls_back_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "rollback_seed.db")
        application = main_module.create_app(_make_settings(db_url))

        def _failing_create(_session: Session, _policy: RewardPolicy) -> RewardPolicy:
            raise RuntimeError("simulated create_policy failure")

        monkeypatch.setattr(policy_repository, "create_policy", _failing_create)

        with pytest.raises(RuntimeError, match="simulated create_policy failure"):
            with TestClient(application, base_url="http://127.0.0.1:8000"):
                pass

        assert application.state.db_engine is None
        verify_engine = build_engine(db_url)
        with verify_engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one()
        assert count == 0
        verify_engine.dispose()


class TestDatabaseDependencies:
    def test_dependencies_reuse_app_engine_and_close_session_without_implicit_commit(
        self, tmp_path: Path
    ) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "deps.db")
        application = main_module.create_app(_make_settings(db_url))

        observed: dict[str, object] = {"engine_ids": [], "factory_ids": [], "closed": 0}

        @application.get("/api/v1/_deps-probe")
        def _deps_probe(
            engine: Annotated[Engine, Depends(get_db_engine)],
            factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
            session: Annotated[Session, Depends(get_db_session)],
        ) -> dict[str, bool]:
            observed["engine_ids"].append(id(engine))  # type: ignore[union-attr]
            observed["factory_ids"].append(id(factory))  # type: ignore[union-attr]

            real_close = session.close

            def _tracked_close() -> None:
                observed["closed"] = int(observed["closed"]) + 1  # type: ignore[arg-type]
                real_close()

            session.close = _tracked_close  # type: ignore[method-assign]
            # Stage an uncommitted inactive policy row; dependency teardown must not commit it.
            session.add(RewardPolicy(max_balance_seconds=9999, is_active=False))
            session.flush()
            return {"ok": True}

        with TestClient(application, base_url="http://127.0.0.1:8000") as client:
            for _ in range(2):
                resp = client.get("/api/v1/_deps-probe", headers={"Host": "127.0.0.1:8000"})
                assert resp.status_code == 200
                assert resp.json() == {"ok": True}

            assert observed["engine_ids"] == [
                id(application.state.db_engine),
                id(application.state.db_engine),
            ]
            assert observed["factory_ids"] == [
                id(application.state.db_session_factory),
                id(application.state.db_session_factory),
            ]
            assert observed["closed"] == 2

            # Verify staged writes were NOT committed by dependency teardown.
            with application.state.db_session_factory() as check_session:
                total = policy_repository.count_policies(check_session)
                assert total == 1

    def test_dependencies_fail_clearly_when_app_state_missing(self, tmp_path: Path) -> None:
        db_url = _migrate_sqlite_db(tmp_path / "missing_state.db")
        application = main_module.create_app(_make_settings(db_url))

        @application.get("/api/v1/_missing-state-probe")
        def _probe(
            _engine: Annotated[Engine, Depends(get_db_engine)],
        ) -> dict[str, bool]:
            return {"ok": True}

        # Bypass lifespan context manager so app.state.db_engine remains uninitialized (None).
        client = TestClient(application, base_url="http://127.0.0.1:8000")
        with pytest.raises(DatabaseStateError, match="not initialized"):
            client.get("/api/v1/_missing-state-probe", headers={"Host": "127.0.0.1:8000"})
