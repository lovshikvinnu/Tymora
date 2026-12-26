"""Stage 3.4 PR B Migration 0008 (device_management_audits) tests."""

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
REV_0007 = "0007_stage_3_3_agent_commands_and_recovery"
REV_0008 = "0008_device_management_audits"
NOW = datetime(2026, 12, 26, 8, 0, 0, tzinfo=timezone.utc)
TS = NOW.strftime("%Y-%m-%d %H:%M:%S")


def _cfg(path: Path) -> tuple[Config, str]:
    url = f"sqlite:///{path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg, url


def _seed_device(conn, *, display_name: str = "Initial Laptop") -> str:
    device_id = uuid4().hex
    conn.execute(
        text(
            "INSERT INTO enforcement_devices "
            "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
            "created_at, target_version, target_hash) "
            "VALUES (:id, :name, 'active', :cipher, 'master-v1', 1, :ts, 0, :hash)"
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


def test_0008_upgrade_schema_metadata_match_and_preserves_0007_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "upgrade_0008.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0007)

    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn, display_name="Legacy Box")
    engine.dispose()

    command.upgrade(cfg, REV_0008)

    engine = build_engine(url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "device_management_audits" in tables

    columns = {c["name"] for c in inspector.get_columns("device_management_audits")}
    assert columns == {
        "id",
        "device_id",
        "action",
        "previous_display_name",
        "new_display_name",
        "actor_reference",
        "idempotency_key",
        "created_at",
    }
    # No secret or credential columns in management audit table.
    assert columns.isdisjoint(
        {"hmac_secret", "credential_ciphertext", "credential_key_id", "credential_version"}
    )

    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0008
        assert conn.execute(
            text("SELECT id, display_name FROM enforcement_devices")
        ).one() == (device_id, "Legacy Box")
        indexes = set(
            conn.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type='index' "
                    "AND tbl_name='device_management_audits'"
                )
            ).scalars().all()
        )
        assert "ix_device_management_audits_device_created" in indexes
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)


def test_0008_constraints_uniqueness_and_foreign_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "constraints_0008.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")

    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn)
        valid_key = str(uuid4())

        # Valid insert succeeds.
        conn.execute(
            text(
                "INSERT INTO device_management_audits "
                "(id, device_id, action, previous_display_name, new_display_name, "
                "actor_reference, idempotency_key, created_at) "
                "VALUES (:id, :device, 'display_name_changed', 'Initial Laptop', 'Renamed Laptop', "
                "'owner', :key, :ts)"
            ),
            {"id": uuid4().hex, "device": device_id, "key": valid_key, "ts": TS},
        )

        # Duplicate idempotency_key rejected.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO device_management_audits "
                    "(id, device_id, action, previous_display_name, new_display_name, "
                    "actor_reference, idempotency_key, created_at) "
                    "VALUES (:id, :device, 'display_name_changed', 'Renamed Laptop', 'Other', "
                    "'owner', :key, :ts)"
                ),
                {"id": uuid4().hex, "device": device_id, "key": valid_key, "ts": TS},
            )

        # Invalid action, blank names, overlong names, blank actor, blank key rejected.
        bad_cases = [
            ("revocation", "Old", "New", "owner", str(uuid4())),
            ("display_name_changed", "   ", "New", "owner", str(uuid4())),
            ("display_name_changed", "Old", "   ", "owner", str(uuid4())),
            ("display_name_changed", "A" * 121, "New", "owner", str(uuid4())),
            ("display_name_changed", "Old", "B" * 121, "owner", str(uuid4())),
            ("display_name_changed", "Old", "New", "   ", str(uuid4())),
            ("display_name_changed", "Old", "New", "owner", "   "),
        ]
        for action, prev_name, new_name, actor, key in bad_cases:
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        "INSERT INTO device_management_audits "
                        "(id, device_id, action, previous_display_name, new_display_name, "
                        "actor_reference, idempotency_key, created_at) "
                        "VALUES (:id, :device, :action, :prev_name, :new_name, :actor, :key, :ts)"
                    ),
                    {
                        "id": uuid4().hex,
                        "device": device_id,
                        "action": action,
                        "prev_name": prev_name,
                        "new_name": new_name,
                        "actor": actor,
                        "key": key,
                        "ts": TS,
                    },
                )

        # Foreign key blocks inserting for unknown device and blocks deleting referenced device (NO ACTION).
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO device_management_audits "
                    "(id, device_id, action, previous_display_name, new_display_name, "
                    "actor_reference, idempotency_key, created_at) "
                    "VALUES (:id, :device, 'display_name_changed', 'Old', 'New', 'owner', :key, :ts)"
                ),
                {"id": uuid4().hex, "device": uuid4().hex, "key": str(uuid4()), "ts": TS},
            )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text("DELETE FROM enforcement_devices WHERE id = :id"),
                {"id": device_id},
            )
    engine.dispose()


def test_0008_downgrade_reupgrade_and_refuses_data_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "downgrade_0008.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0008)

    # Clean empty downgrade -> 0007 -> re-upgrade -> head.
    command.downgrade(cfg, REV_0007)
    engine = build_engine(url)
    assert "device_management_audits" not in inspect(engine).get_table_names()
    assert "enforcement_devices" in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0007
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    engine.dispose()

    command.upgrade(cfg, REV_0008)

    # Once any row exists, downgrade MUST refuse to destroy audit history.
    engine = build_engine(url)
    with engine.begin() as conn:
        device_id = _seed_device(conn)
        conn.execute(
            text(
                "INSERT INTO device_management_audits "
                "(id, device_id, action, previous_display_name, new_display_name, "
                "actor_reference, idempotency_key, created_at) "
                "VALUES (:id, :device, 'display_name_changed', 'Initial Laptop', 'Kept Laptop', "
                "'owner', :key, :ts)"
            ),
            {"id": uuid4().hex, "device": device_id, "key": str(uuid4()), "ts": TS},
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="device management audit data would be destroyed"):
        command.downgrade(cfg, REV_0007)

    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0008
        assert conn.execute(text("SELECT COUNT(*) FROM device_management_audits")).scalar_one() == 1
    engine.dispose()


def test_0008_rejects_offline_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "offline_0008.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0007)

    with pytest.raises(RuntimeError, match="online-only"):
        command.upgrade(cfg, f"{REV_0007}:{REV_0008}", sql=True)

    command.upgrade(cfg, "head")
    with pytest.raises(RuntimeError, match="online-only"):
        command.downgrade(cfg, f"{REV_0008}:{REV_0007}", sql=True)
