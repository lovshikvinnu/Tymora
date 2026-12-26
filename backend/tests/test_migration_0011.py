"""Stage 3.4 PR E Migration 0011 (temporary_target_exclusions) tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DatabaseError, IntegrityError

from app.database.session import build_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
REV_0010 = "0010_enforcement_preferences"
REV_0011 = "0011_temporary_target_exclusions"
NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(seconds=1800)
TS = NOW.strftime("%Y-%m-%d %H:%M:%S")
TS_LATER = LATER.strftime("%Y-%m-%d %H:%M:%S")


def _cfg(path: Path) -> tuple[Config, str]:
    url = f"sqlite:///{path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg, url


def _seed_device(conn, device_id: str) -> None:
    conn.execute(
        text(
            "INSERT INTO enforcement_devices "
            "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
            "created_at, target_version, target_hash) "
            "VALUES (:id, 'Work PC', 'active', :cipher, 'master-v1', 1, :ts, 0, :hash)"
        ),
        {"id": device_id, "cipher": b"ciphertext", "ts": TS, "hash": "a" * 64},
    )


def _seed_target(conn, target_id: str, device_id: str, key: str = "vlc.exe") -> None:
    conn.execute(
        text(
            "INSERT INTO enforcement_targets "
            "(id, device_id, target_key, display_name, enabled, force_terminate, created_at, updated_at) "
            "VALUES (:id, :device_id, :key, 'VLC', 1, 0, :ts, :ts)"
        ),
        {"id": target_id, "device_id": device_id, "key": key, "ts": TS},
    )


def test_0011_upgrade_creates_tables_indexes_and_preserves_0010_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "upgrade_0011.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0010)

    engine = build_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE enforcement_preferences SET revision = 3, save_warning_seconds = 45 WHERE id = 1"
            )
        )
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)

    engine = build_engine(url)
    tables = set(inspect(engine).get_table_names())
    assert {"target_temporary_exclusions", "target_exclusion_audits"}.issubset(tables)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0011
        assert conn.execute(
            text("SELECT revision, save_warning_seconds FROM enforcement_preferences WHERE id = 1")
        ).one() == (3, 45)
        indexes = set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'")).scalars().all()
        )
        assert {
            "uq_target_exclusions_single_non_terminal",
            "ix_target_exclusions_device_status",
            "ix_target_exclusions_device_target",
            "ix_target_exclusion_audits_exclusion_occurred",
            "ix_target_exclusion_audits_device_occurred",
            "ix_target_exclusion_audits_op_idempotency",
        }.issubset(indexes)
        triggers = set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).scalars().all()
        )
        assert {
            "trg_target_exclusion_audits_no_update",
            "trg_target_exclusion_audits_no_delete",
        }.issubset(triggers)
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
    engine.dispose()


def test_0011_check_constraints_partial_unique_and_target_deletion_survival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "constraints_0011.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")

    engine = build_engine(url)
    dev_id = uuid4().hex
    target_id = uuid4().hex
    excl_id = uuid4().hex
    with engine.begin() as conn:
        _seed_device(conn, dev_id)
        _seed_target(conn, target_id, dev_id)

        # Valid active exclusion
        conn.execute(
            text(
                "INSERT INTO target_temporary_exclusions "
                "(id, device_id, target_id, target_key, target_display_name, status, "
                "duration_seconds, requested_at, effective_at, expires_at, version, updated_at) "
                "VALUES (:id, :dev, :tgt, 'vlc.exe', 'VLC', 'active', 1800, :ts, :ts, :exp, 1, :ts)"
            ),
            {"id": excl_id, "dev": dev_id, "tgt": target_id, "ts": TS, "exp": TS_LATER},
        )
        # Valid audit with operation-scoped non-unique idempotency tuple
        audit_id = uuid4().hex
        conn.execute(
            text(
                "INSERT INTO target_exclusion_audits "
                "(id, exclusion_id, device_id, target_id, target_key, target_display_name, "
                "event_type, previous_status, new_status, actor_reference, operation, idempotency_key, "
                "request_hash, occurred_at) "
                "VALUES (:id, :excl, :dev, :tgt, 'vlc.exe', 'VLC', 'activated', NULL, 'active', "
                "'owner', 'target_exclusion_create', 'idem-1', :hash, :ts)"
            ),
            {"id": audit_id, "excl": excl_id, "dev": dev_id, "tgt": target_id, "hash": "b" * 64, "ts": TS},
        )

        # Database-level append-only triggers reject UPDATE and DELETE on audit rows.
        with conn.begin_nested(), pytest.raises(DatabaseError, match="append-only; UPDATE is prohibited"):
            conn.execute(
                text("UPDATE target_exclusion_audits SET actor_reference = 'tampered' WHERE id = :id"),
                {"id": audit_id},
            )
        with conn.begin_nested(), pytest.raises(DatabaseError, match="append-only; DELETE is prohibited"):
            conn.execute(
                text("DELETE FROM target_exclusion_audits WHERE id = :id"),
                {"id": audit_id},
            )

        # Second non-terminal exclusion for same (device, target) blocked.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_temporary_exclusions "
                    "(id, device_id, target_id, target_key, target_display_name, status, "
                    "duration_seconds, requested_at, version, updated_at) "
                    "VALUES (:id, :dev, :tgt, 'vlc.exe', 'VLC', 'pending_activation', 1800, :ts, 1, :ts)"
                ),
                {"id": uuid4().hex, "dev": dev_id, "tgt": target_id, "ts": TS},
            )

        # Duration != 1800 blocked.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_temporary_exclusions "
                    "(id, device_id, target_id, target_key, target_display_name, status, "
                    "duration_seconds, requested_at, version, updated_at) "
                    "VALUES (:id, :dev, :tgt, 'other.exe', 'Other', 'pending_activation', 900, :ts, 1, :ts)"
                ),
                {"id": uuid4().hex, "dev": dev_id, "tgt": uuid4().hex, "ts": TS},
            )

        # Invalid status blocked.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_temporary_exclusions "
                    "(id, device_id, target_id, target_key, target_display_name, status, "
                    "duration_seconds, requested_at, version, updated_at) "
                    "VALUES (:id, :dev, :tgt, 'other.exe', 'Other', 'permanent', 1800, :ts, 1, :ts)"
                ),
                {"id": uuid4().hex, "dev": dev_id, "tgt": uuid4().hex, "ts": TS},
            )

        # pending_activation with effective_at set blocked.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_temporary_exclusions "
                    "(id, device_id, target_id, target_key, target_display_name, status, "
                    "duration_seconds, requested_at, effective_at, expires_at, version, updated_at) "
                    "VALUES (:id, :dev, :tgt, 'other.exe', 'Other', 'pending_activation', 1800, :ts, :ts, :exp, 1, :ts)"
                ),
                {"id": uuid4().hex, "dev": dev_id, "tgt": uuid4().hex, "ts": TS, "exp": TS_LATER},
            )

        # Invalid idempotency tuple (missing operation / hash) blocked.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_exclusion_audits "
                    "(id, exclusion_id, device_id, target_id, target_key, target_display_name, "
                    "event_type, previous_status, new_status, actor_reference, operation, idempotency_key, "
                    "request_hash, occurred_at) "
                    "VALUES (:id, :excl, :dev, :tgt, 'vlc.exe', 'VLC', 'expired', 'active', 'expired', "
                    "'system', NULL, 'idem-no-op', :hash, :ts)"
                ),
                {"id": uuid4().hex, "excl": excl_id, "dev": dev_id, "tgt": target_id, "hash": "c" * 64, "ts": TS},
            )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO target_exclusion_audits "
                    "(id, exclusion_id, device_id, target_id, target_key, target_display_name, "
                    "event_type, previous_status, new_status, actor_reference, operation, idempotency_key, "
                    "request_hash, occurred_at) "
                    "VALUES (:id, :excl, :dev, :tgt, 'vlc.exe', 'VLC', 'expired', 'active', 'expired', "
                    "'system', 'unknown_op', 'idem-bad-op', :hash, :ts)"
                ),
                {"id": uuid4().hex, "excl": excl_id, "dev": dev_id, "tgt": target_id, "hash": "c" * 64, "ts": TS},
            )

        # Deleting the underlying target row preserves exclusion and audit history intact.
        conn.execute(text("DELETE FROM enforcement_targets WHERE id = :id"), {"id": target_id})
        assert conn.execute(text("SELECT COUNT(*) FROM target_temporary_exclusions")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM target_exclusion_audits")).scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    engine.dispose()


def test_0011_downgrade_reupgrade_and_refuses_history_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "downgrade_0011.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")

    # Empty tables allow clean downgrade -> 0010 -> re-upgrade -> head.
    command.downgrade(cfg, REV_0010)
    engine = build_engine(url)
    tables = set(inspect(engine).get_table_names())
    assert "target_temporary_exclusions" not in tables
    assert "target_exclusion_audits" not in tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0010
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        remaining_triggers = set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).scalars().all()
        )
        assert "trg_target_exclusion_audits_no_update" not in remaining_triggers
        assert "trg_target_exclusion_audits_no_delete" not in remaining_triggers
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)

    # Once real exclusion history exists, downgrade MUST refuse to destroy it.
    engine = build_engine(url)
    dev_id = uuid4().hex
    with engine.begin() as conn:
        _seed_device(conn, dev_id)
        conn.execute(
            text(
                "INSERT INTO target_temporary_exclusions "
                "(id, device_id, target_id, target_key, target_display_name, status, "
                "duration_seconds, requested_at, version, updated_at) "
                "VALUES (:id, :dev, :tgt, 'vlc.exe', 'VLC', 'pending_activation', 1800, :ts, 1, :ts)"
            ),
            {"id": uuid4().hex, "dev": dev_id, "tgt": uuid4().hex, "ts": TS},
        )
    engine.dispose()

    with pytest.raises(RuntimeError, match="exclusion/audit history would be destroyed"):
        command.downgrade(cfg, REV_0010)

    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0011
        assert conn.execute(text("SELECT COUNT(*) FROM target_temporary_exclusions")).scalar_one() == 1
    engine.dispose()


def test_0011_rejects_offline_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, url = _cfg(tmp_path / "offline_0011.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0010)

    with pytest.raises(RuntimeError, match="online-only"):
        command.upgrade(cfg, f"{REV_0010}:{REV_0011}", sql=True)

    command.upgrade(cfg, "head")
    with pytest.raises(RuntimeError, match="online-only"):
        command.downgrade(cfg, f"{REV_0011}:{REV_0010}", sql=True)
