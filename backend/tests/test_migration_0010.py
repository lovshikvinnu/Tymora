"""Stage 3.4 PR D Migration 0010 (enforcement_preferences) tests."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.database.session import build_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
REV_0009 = "0009_device_heartbeat_health"
REV_0010 = "0010_enforcement_preferences"
NOW = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
TS = NOW.strftime("%Y-%m-%d %H:%M:%S")


def _cfg(path: Path) -> tuple[Config, str]:
    url = f"sqlite:///{path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg, url


def test_0010_upgrade_seeds_single_default_row_and_preserves_0009_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "upgrade_0010.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0009)

    engine = build_engine(url)
    device_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO enforcement_devices "
                "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
                "created_at, target_version, target_hash, last_heartbeat_at, reported_health_state, "
                "pending_report_count, active_target_ids) "
                "VALUES (:id, 'Existing PC', 'active', :cipher, 'master-v1', 1, :ts, 0, :hash, :ts, 'healthy', 1, '[]')"
            ),
            {"id": device_id, "cipher": b"ciphertext", "ts": TS, "hash": "a" * 64},
        )
    engine.dispose()

    command.upgrade(cfg, REV_0010)

    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0010
        assert conn.execute(text("SELECT COUNT(*) FROM enforcement_preferences")).scalar_one() == 1
        row = conn.execute(
            text(
                "SELECT id, schema_version, revision, exhaustion_mode, "
                "save_warning_seconds, close_wait_seconds, "
                "notify_low_balance, notify_exhaustion, notify_save_work, "
                "notify_extension_debt, notify_agent_health, notify_connectivity, "
                "notify_temporary_exclusion, default_extension_seconds "
                "FROM enforcement_preferences"
            )
        ).one()
        assert tuple(row) == (1, 1, 1, "close_and_lock", 30, 30, 1, 1, 1, 1, 1, 1, 1, 300)
        assert conn.execute(
            text("SELECT id, reported_health_state FROM enforcement_devices")
        ).one() == (device_id, "healthy")
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_0010_check_constraints_reject_invalid_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "constraints_0010.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")

    engine = build_engine(url)
    with engine.begin() as conn:
        # Singleton id = 1 enforced.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_preferences "
                    "(id, schema_version, revision, exhaustion_mode, save_warning_seconds, close_wait_seconds, "
                    "notify_low_balance, notify_exhaustion, notify_save_work, notify_extension_debt, "
                    "notify_agent_health, notify_connectivity, notify_temporary_exclusion, "
                    "default_extension_seconds, updated_at) "
                    "VALUES (2, 1, 1, 'close_and_lock', 30, 30, 1, 1, 1, 1, 1, 1, 1, 300, :ts)"
                ),
                {"ts": TS},
            )

        invalid_updates = [
            ("schema_version = 2", {}),
            ("revision = 0", {}),
            ("exhaustion_mode = 'allow_forever'", {}),
            ("save_warning_seconds = -1", {}),
            ("save_warning_seconds = 121", {}),
            ("close_wait_seconds = -1", {}),
            ("close_wait_seconds = 121", {}),
            ("default_extension_seconds = 0", {}),
            ("default_extension_seconds = 901", {}),
            ("notify_low_balance = 2", {}),
            ("notify_exhaustion = -1", {}),
            ("notify_save_work = 2", {}),
            ("notify_extension_debt = 2", {}),
            ("notify_agent_health = 2", {}),
            ("notify_connectivity = 2", {}),
            ("notify_temporary_exclusion = 2", {}),
        ]
        for set_clause, params in invalid_updates:
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text(f"UPDATE enforcement_preferences SET {set_clause} WHERE id = 1"),
                    params,
                )
    engine.dispose()


def test_0010_downgrade_reupgrade_and_refuses_user_modified_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "downgrade_0010.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0010)

    # Untouched default row allows clean downgrade -> 0009 and re-upgrade -> 0010 -> head.
    command.downgrade(cfg, REV_0009)
    engine = build_engine(url)
    assert "enforcement_preferences" not in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0009
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    engine.dispose()

    command.upgrade(cfg, REV_0010)

    # Once modified, downgrade MUST refuse to discard user preferences.
    engine = build_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE enforcement_preferences SET "
                "exhaustion_mode = 'keep_open_during_grace', revision = 2 "
                "WHERE id = 1"
            )
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="user-modified enforcement preferences would be destroyed"):
        command.downgrade(cfg, REV_0009)

    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0010
        assert conn.execute(
            text("SELECT exhaustion_mode, revision FROM enforcement_preferences WHERE id = 1")
        ).one() == ("keep_open_during_grace", 2)
    engine.dispose()


def test_0010_rejects_offline_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "offline_0010.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0009)

    with pytest.raises(RuntimeError, match="online-only"):
        command.upgrade(cfg, f"{REV_0009}:{REV_0010}", sql=True)

    command.upgrade(cfg, REV_0010)
    with pytest.raises(RuntimeError, match="online-only"):
        command.downgrade(cfg, f"{REV_0010}:{REV_0009}", sql=True)
