"""Stage 3.4 PR C Migration 0009 (device_heartbeat_health) tests."""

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
REV_0008 = "0008_device_management_audits"
REV_0009 = "0009_device_heartbeat_health"
NOW = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
TS = NOW.strftime("%Y-%m-%d %H:%M:%S")
HB_COLUMNS = {
    "last_heartbeat_at",
    "reported_health_state",
    "pending_report_count",
    "active_target_ids",
}


def _cfg(path: Path) -> tuple[Config, str]:
    url = f"sqlite:///{path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg, url


def _seed_device(conn, *, display_name: str = "HB Laptop") -> str:
    device_id = uuid4().hex
    conn.execute(
        text(
            "INSERT INTO enforcement_devices "
            "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
            "created_at, last_seen_at, target_version, target_hash) "
            "VALUES (:id, :name, 'active', :cipher, 'master-v1', 1, :ts, :ts, 0, :hash)"
        ),
        {
            "id": device_id,
            "name": display_name,
            "cipher": b"ciphertext-not-a-secret",
            "ts": TS,
            "hash": "a" * 64,
        },
    )
    return device_id


def test_0009_upgrade_preserves_0008_data_and_matches_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "upgrade_0009.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0008)

    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn, display_name="Existing PC")
        conn.execute(
            text(
                "INSERT INTO device_management_audits "
                "(id, device_id, action, previous_display_name, new_display_name, "
                "actor_reference, idempotency_key, created_at) "
                "VALUES (:id, :device, 'display_name_changed', 'Old', 'Existing PC', "
                "'owner', :key, :ts)"
            ),
            {"id": uuid4().hex, "device": device_id, "key": str(uuid4()), "ts": TS},
        )
    engine.dispose()

    command.upgrade(cfg, REV_0009)

    engine = build_engine(url)
    cols = {c["name"] for c in inspect(engine).get_columns("enforcement_devices")}
    assert HB_COLUMNS.issubset(cols)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0009
        row = conn.execute(
            text(
                "SELECT id, display_name, last_seen_at, last_heartbeat_at, "
                "reported_health_state, pending_report_count, active_target_ids "
                "FROM enforcement_devices"
            )
        ).one()
        assert row[0] == device_id
        assert row[1] == "Existing PC"
        assert row[2] is not None
        assert row[3:] == (None, None, None, None)
        assert conn.execute(text("SELECT COUNT(*) FROM device_management_audits")).scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_0009_check_constraints_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "constraints_0009.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")

    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn)

        # Valid states & bounds succeed.
        for state in ("healthy", "recovering", "needs_attention"):
            conn.execute(
                text(
                    "UPDATE enforcement_devices SET "
                    "last_heartbeat_at = :ts, reported_health_state = :state, "
                    "pending_report_count = 0, active_target_ids = '[]' "
                    "WHERE id = :id"
                ),
                {"ts": TS, "state": state, "id": device_id},
            )
        conn.execute(
            text("UPDATE enforcement_devices SET pending_report_count = 100000 WHERE id = :id"),
            {"id": device_id},
        )

        # Invalid health_state rejected.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text("UPDATE enforcement_devices SET reported_health_state = 'offline' WHERE id = :id"),
                {"id": device_id},
            )
        # Negative and > 100000 pending_report_count rejected.
        for bad_count in (-1, 100001):
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text("UPDATE enforcement_devices SET pending_report_count = :c WHERE id = :id"),
                    {"c": bad_count, "id": device_id},
                )
        # Non-array JSON rejected for active_target_ids.
        for bad_json in ('{"a": 1}', '"not-an-array"', "123"):
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text("UPDATE enforcement_devices SET active_target_ids = :j WHERE id = :id"),
                    {"j": bad_json, "id": device_id},
                )
    engine.dispose()


def test_0009_downgrade_reupgrade_and_refuses_data_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "downgrade_0009.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0009)

    # Clean empty downgrade -> 0008 -> re-upgrade -> 0009.
    command.downgrade(cfg, REV_0008)
    engine = build_engine(url)
    cols_down = {c["name"] for c in inspect(engine).get_columns("enforcement_devices")}
    assert HB_COLUMNS.isdisjoint(cols_down)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0008
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    engine.dispose()

    command.upgrade(cfg, REV_0009)

    # Once any heartbeat column is populated, downgrade MUST refuse to destroy data.
    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn)
        conn.execute(
            text(
                "UPDATE enforcement_devices SET "
                "last_heartbeat_at = :ts, reported_health_state = 'healthy', "
                "pending_report_count = 2, active_target_ids = '[]' "
                "WHERE id = :id"
            ),
            {"ts": TS, "id": device_id},
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="device heartbeat snapshot data would be destroyed"):
        command.downgrade(cfg, REV_0008)

    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0009
        assert conn.execute(
            text("SELECT reported_health_state FROM enforcement_devices")
        ).scalar_one() == "healthy"
    engine.dispose()


def test_0009_rejects_offline_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "offline_0009.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0008)

    with pytest.raises(RuntimeError, match="online-only"):
        command.upgrade(cfg, f"{REV_0008}:{REV_0009}", sql=True)

    command.upgrade(cfg, "head")
    with pytest.raises(RuntimeError, match="online-only"):
        command.downgrade(cfg, f"{REV_0009}:{REV_0008}", sql=True)
