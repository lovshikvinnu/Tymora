"""Stage 3.3 T1 database foundation and Migration 0007 tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.database.session import build_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
REV_0006 = "0006_debt_accounting_and_extensions"
REV_0007 = "0007_stage_3_3_agent_commands_and_recovery"
NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
TS = NOW.strftime("%Y-%m-%d %H:%M:%S")


def _cfg(path: Path) -> tuple[Config, str]:
    url = f"sqlite:///{path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg, url


def _seed_device_session_lease(conn, *, lease_sequence: int = 1) -> tuple[str, str, str]:
    device_id, session_id, lease_id = uuid4().hex, uuid4().hex, uuid4().hex
    conn.execute(
        text(
            "INSERT INTO enforcement_devices "
            "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
            "created_at, target_version, target_hash) "
            "VALUES (:id, 'Test laptop', 'active', :cipher, 'master-v1', 1, :ts, 0, :hash)"
        ),
        {"id": device_id, "cipher": b"ciphertext-not-a-real-secret", "ts": TS, "hash": "a" * 64},
    )
    conn.execute(
        text(
            "INSERT INTO entertainment_sessions "
            "(id, device_id, activity_label, status, started_at, total_active_seconds, created_at, updated_at) "
            "VALUES (:id, :device, 'YouTube', 'active', :ts, 0, :ts, :ts)"
        ),
        {"id": session_id, "device": device_id, "ts": TS},
    )
    conn.execute(
        text(
            "INSERT INTO entertainment_session_leases "
            "(id, entertainment_session_id, device_id, sequence_number, entitlement_type, authorized_seconds, "
            "status, issued_at, expires_at, created_at, updated_at) "
            "VALUES (:id, :session, :device, :seq, 'wallet', 30, 'active', :ts, :expires, :ts, :ts)"
        ),
        {"id": lease_id, "session": session_id, "device": device_id, "seq": lease_sequence,
         "ts": TS, "expires": (NOW + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")},
    )
    return device_id, session_id, lease_id


def test_0007_preserves_historical_rows_and_existing_indexes(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "preserve.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0006)
    engine = build_engine(url)
    session_id, lease_id = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO entertainment_sessions "
                "(id, activity_label, status, started_at, total_active_seconds, created_at, updated_at) "
                "VALUES (:id, 'Legacy', 'paused', :ts, 12, :ts, :ts)"
            ), {"id": session_id, "ts": TS}
        )
        conn.execute(
            text(
                "INSERT INTO entertainment_session_leases "
                "(id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, "
                "status, issued_at, expires_at, created_at, updated_at) "
                "VALUES (:id, :session, 1, 'wallet', 30, 'settled', :ts, :expires, :ts, :ts)"
            ), {"id": lease_id, "session": session_id, "ts": TS,
                "expires": (NOW + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")}
        )
        before = {
            row[0]: row[1]
            for row in conn.execute(
                text("SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name IN "
                     "('entertainment_sessions', 'entertainment_session_leases')")
            )
        }
    engine.dispose()

    command.upgrade(cfg, "head")
    engine = build_engine(url)
    with engine.connect() as conn:
        after = {
            row[0]: row[1]
            for row in conn.execute(
                text("SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name IN "
                     "('entertainment_sessions', 'entertainment_session_leases')")
            )
        }
        assert before == after
        assert conn.execute(text("SELECT id, device_id FROM entertainment_sessions")).one() == (session_id, None)
        assert conn.execute(text("SELECT id, device_id FROM entertainment_session_leases")).one() == (lease_id, None)
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    engine.dispose()


def test_0007_constraints_and_foreign_keys(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "constraints.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")
    engine = build_engine(url)
    with engine.begin() as conn:
        device_id, session_id, lease_id = _seed_device_session_lease(conn)
        command_id = uuid4().hex
        conn.execute(
            text(
                "INSERT INTO session_commands "
                "(id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, "
                "idempotency_key, request_hash, created_at) "
                "VALUES (:id, :session, :device, :lease, 1, 'pause', 'pending', 'cmd-1', :hash, :ts)"
            ), {"id": command_id, "session": session_id, "device": device_id,
                "lease": lease_id, "hash": "b" * 64, "ts": TS}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO session_commands "
                    "(id, entertainment_session_id, device_id, sequence_number, command_type, status, "
                    "idempotency_key, request_hash, created_at) "
                    "VALUES (:id, :session, :device, 2, 'stop', 'pending', 'cmd-2', :hash, :ts)"
                ), {"id": uuid4().hex, "session": session_id, "device": device_id,
                    "hash": "c" * 64, "ts": TS}
            )
        # Enrollment token expiry and redemption must be a valid pair.
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_enrollment_tokens "
                    "(id, token_verifier, created_at, expires_at, redeemed_at, created_by) "
                    "VALUES (:id, :verifier, :ts, :ts, NULL, 'owner')"
                ), {"id": uuid4().hex, "verifier": "e" * 64, "ts": TS}
            )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_enrollment_tokens "
                    "(id, token_verifier, created_at, expires_at, redeemed_at, redeemed_device_id, created_by) "
                    "VALUES (:id, :verifier, :ts, :expires, :ts, NULL, 'owner')"
                ), {"id": uuid4().hex, "verifier": "f" * 64, "ts": TS,
                    "expires": (NOW + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")}
            )

        target_id = uuid4().hex
        conn.execute(
            text(
                "INSERT INTO enforcement_targets "
                "(id, device_id, target_key, display_name, enabled, force_terminate, created_at, updated_at) "
                "VALUES (:id, :device, 'com.example.video', 'Video App', 1, 0, :ts, :ts)"
            ), {"id": target_id, "device": device_id, "ts": TS}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_targets "
                    "(id, device_id, target_key, display_name, enabled, force_terminate, created_at, updated_at) "
                    "VALUES (:id, :device, 'com.example.video', 'Duplicate', 1, 0, :ts, :ts)"
                ), {"id": uuid4().hex, "device": device_id, "ts": TS}
            )
        snapshot_id = uuid4().hex
        conn.execute(
            text(
                "INSERT INTO enforcement_target_snapshots "
                "(id, device_id, version, hash, canonical_json, created_at) "
                "VALUES (:id, :device, 1, :hash, '[]', :ts)"
            ), {"id": snapshot_id, "device": device_id, "hash": "a" * 64, "ts": TS}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_target_snapshots "
                    "(id, device_id, version, hash, canonical_json, created_at) "
                    "VALUES (:id, :device, 1, :hash, '[]', :ts)"
                ), {"id": uuid4().hex, "device": device_id, "hash": "b" * 64, "ts": TS}
            )

        event_id = uuid4().hex
        conn.execute(
            text(
                "INSERT INTO session_command_events "
                "(id, command_id, event_sequence, event_type, occurred_at, actor_class, details) "
                "VALUES (:id, :command, 1, 'created', :ts, 'owner', '{\"source\":\"test\"}')"
            ), {"id": event_id, "command": command_id, "ts": TS}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO session_command_events "
                    "(id, command_id, event_sequence, event_type, occurred_at, actor_class) "
                    "VALUES (:id, :command, 1, 'retry', :ts, 'agent')"
                ), {"id": uuid4().hex, "command": command_id, "ts": TS}
            )

        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO lease_recovery_audits "
                    "(id, entertainment_session_id, lease_id, device_id, action, target_action, entitlement_type, "
                    "previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, "
                    "resolved_at, created_at) "
                    "VALUES (:id, :session, :lease, :device, 'owner_waiver', NULL, 'wallet', 'active', 'cancelled', "
                    "'reviewed', 'owner', 'audit-bad', :ts, :ts)"
                ), {"id": uuid4().hex, "session": session_id, "lease": lease_id,
                    "device": device_id, "ts": TS}
            )
        conn.execute(
            text(
                "INSERT INTO lease_recovery_audits "
                "(id, entertainment_session_id, lease_id, device_id, action, target_action, entitlement_type, "
                "previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, "
                "resolved_at, created_at) "
                "VALUES (:id, :session, :lease, :device, 'owner_waiver', 'pause', 'wallet', 'active', 'cancelled', "
                "'reviewed', 'owner', 'audit-valid', :ts, :ts)"
            ), {"id": uuid4().hex, "session": session_id, "lease": lease_id,
                "device": device_id, "ts": TS}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO lease_recovery_audits "
                    "(id, entertainment_session_id, lease_id, device_id, action, target_action, entitlement_type, "
                    "previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, "
                    "resolved_at, created_at) "
                    "VALUES (:id, :session, :lease, :device, 'evidence_reconciled', NULL, 'wallet', 'active', 'settled', "
                    "'reviewed', 'owner', 'audit-second', :ts, :ts)"
                ), {"id": uuid4().hex, "session": session_id, "lease": lease_id,
                    "device": device_id, "ts": TS}
            )
        conn.execute(
            text(
                "INSERT INTO device_request_nonces "
                "(id, device_id, nonce, request_timestamp, expires_at, created_at) "
                "VALUES (:id, :device, 'nonce-1', :ts, :expires, :ts)"
            ), {"id": uuid4().hex, "device": device_id, "ts": TS,
                "expires": (NOW + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")}
        )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO device_request_nonces "
                    "(id, device_id, nonce, request_timestamp, expires_at, created_at) "
                    "VALUES (:id, :device, 'nonce-1', :ts, :expires, :ts)"
                ), {"id": uuid4().hex, "device": device_id, "ts": TS,
                    "expires": (NOW + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")}
            )
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(text("DELETE FROM enforcement_devices WHERE id=:id"), {"id": device_id})
    engine.dispose()


def test_0007_preflight_rejects_historical_sequence_overflow(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "overflow.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0006)
    engine = build_engine(url)
    with engine.begin() as conn:
        session_id, lease_id = uuid4().hex, uuid4().hex
        conn.execute(
            text(
                "INSERT INTO entertainment_sessions "
                "(id, activity_label, status, started_at, total_active_seconds, created_at, updated_at) "
                "VALUES (:id, 'Legacy', 'completed', :ts, 0, :ts, :ts)"
            ), {"id": session_id, "ts": TS}
        )
        conn.execute(
            text(
                "INSERT INTO entertainment_session_leases "
                "(id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, "
                "status, issued_at, expires_at, created_at, updated_at) "
                "VALUES (:id, :session, 2147483648, 'wallet', 30, 'settled', :ts, :expires, :ts, :ts)"
            ), {"id": lease_id, "session": session_id, "ts": TS,
                "expires": (NOW + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")}
        )
    engine.dispose()
    with pytest.raises(RuntimeError, match="outside the supported 1..2147483647 range"):
        command.upgrade(cfg, "head")
    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0006
        assert "enforcement_devices" not in inspect(conn).get_table_names()
    engine.dispose()


def test_0007_downgrade_removes_only_stage33_schema(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "downgrade.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, REV_0006)
    engine = build_engine(url)
    inspector = inspect(engine)
    assert "enforcement_devices" not in inspector.get_table_names()
    assert "session_commands" not in inspector.get_table_names()
    assert "device_id" not in {c["name"] for c in inspector.get_columns("entertainment_sessions")}
    assert "device_id" not in {c["name"] for c in inspector.get_columns("entertainment_session_leases")}
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    engine.dispose()


def test_0007_downgrade_refuses_to_destroy_stage33_records(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "downgrade_refusal.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0007)
    engine = build_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO enforcement_devices "
                "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
                "created_at, target_version, target_hash) "
                "VALUES (:id, 'Owner laptop', 'active', :cipher, 'master-v1', 1, :ts, 0, :hash)"
            ), {"id": uuid4().hex, "cipher": b"ciphertext", "ts": TS, "hash": "d" * 64}
        )
    engine.dispose()
    with pytest.raises(RuntimeError, match="Stage 3.3 data would be destroyed"):
        command.downgrade(cfg, REV_0006)
    engine = build_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0007
        assert conn.execute(text("SELECT COUNT(*) FROM enforcement_devices")).scalar_one() == 1
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    engine.dispose()


def test_0007_rejects_offline_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    cfg, url = _cfg(tmp_path / "offline.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, REV_0006)
    with pytest.raises(RuntimeError, match="online-only"):
        command.upgrade(cfg, f"{REV_0006}:{REV_0007}", sql=True)

    command.upgrade(cfg, "head")
    with pytest.raises(RuntimeError, match="online-only"):
        command.downgrade(cfg, f"{REV_0007}:{REV_0006}", sql=True)


@pytest.mark.parametrize(
    "bad_hash",
    [
        "g" * 64,
        "A" * 64,
        "a" * 63,
        "a" * 65,
        ("a" * 63) + "\n",
    ],
)
def test_0007_rejects_non_hex_sha256_values(tmp_path: Path, monkeypatch, bad_hash: str) -> None:
    cfg, url = _cfg(tmp_path / f"hex_{abs(hash(bad_hash))}.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")
    engine = build_engine(url)
    with engine.begin() as conn:
        device_id, session_id, lease_id = _seed_device_session_lease(conn)

        # 1. enforcement_devices.target_hash
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_devices "
                    "(id, display_name, status, credential_ciphertext, credential_key_id, credential_version, "
                    "created_at, target_version, target_hash) "
                    "VALUES (:id, 'Bad Hash Device', 'active', :cipher, 'master-v1', 1, :ts, 0, :hash)"
                ),
                {"id": uuid4().hex, "cipher": b"ciphertext", "ts": TS, "hash": bad_hash},
            )

        # 2. enforcement_enrollment_tokens.token_verifier
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_enrollment_tokens "
                    "(id, token_verifier, created_at, expires_at, created_by) "
                    "VALUES (:id, :verifier, :ts, :expires, 'owner')"
                ),
                {
                    "id": uuid4().hex,
                    "verifier": bad_hash,
                    "ts": TS,
                    "expires": (NOW + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
                },
            )

        # 3. enforcement_target_snapshots.hash
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO enforcement_target_snapshots "
                    "(id, device_id, version, hash, canonical_json, created_at) "
                    "VALUES (:id, :device, 1, :hash, '[]', :ts)"
                ),
                {"id": uuid4().hex, "device": device_id, "hash": bad_hash, "ts": TS},
            )

        # 4. session_commands.request_hash
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO session_commands "
                    "(id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, "
                    "idempotency_key, request_hash, created_at) "
                    "VALUES (:id, :session, :device, :lease, 1, 'pause', 'pending', 'cmd-hex', :hash, :ts)"
                ),
                {
                    "id": uuid4().hex,
                    "session": session_id,
                    "device": device_id,
                    "lease": lease_id,
                    "hash": bad_hash,
                    "ts": TS,
                },
            )

        # 5. entertainment_session_leases.target_snapshot_hash (non-NULL rejected; NULL and lowercase hex allowed)
        with conn.begin_nested(), pytest.raises(IntegrityError):
            conn.execute(
                text("UPDATE entertainment_session_leases SET target_snapshot_hash = :hash WHERE id = :id"),
                {"hash": bad_hash, "id": lease_id},
            )

        # Confirm NULL and valid lowercase 64-char hex remain accepted.
        valid_hex = "0123456789abcdef" * 4
        conn.execute(
            text("UPDATE entertainment_session_leases SET target_snapshot_hash = NULL WHERE id = :id"),
            {"id": lease_id},
        )
        conn.execute(
            text("UPDATE entertainment_session_leases SET target_snapshot_hash = :hash WHERE id = :id"),
            {"hash": valid_hex, "id": lease_id},
        )
        assert (
            conn.execute(
                text("SELECT target_snapshot_hash FROM entertainment_session_leases WHERE id = :id"),
                {"id": lease_id},
            ).scalar_one()
            == valid_hex
        )
    engine.dispose()


def test_0007_entity_existence_fks_on_commands_and_recovery_audits(tmp_path: Path, monkeypatch) -> None:
    """Verify T1 entity-existence FKs on session_commands and lease_recovery_audits.

    Cross-row agreement across (entertainment_session_id, device_id, lease_id, command_id)
    is intentionally deferred to T4–T7 transactional checks (BEGIN IMMEDIATE) and T7's
    fail-closed startup integrity scan to preserve nullable historical bindings and
    avoid rebuilding pre-existing Stage 3.1/3.2 partial/expression indexes.
    """
    cfg, url = _cfg(tmp_path / "entity_fks.db")
    monkeypatch.setenv("TYMORA_DATABASE_URL", url)
    command.upgrade(cfg, "head")
    engine = build_engine(url)
    missing = uuid4().hex
    valid_hex = "b" * 64
    with engine.begin() as conn:
        device_id, session_id, lease_id = _seed_device_session_lease(conn)

        # session_commands rejects nonexistent session, device, or lease IDs.
        for bad_session, bad_device, bad_lease in (
            (missing, device_id, lease_id),
            (session_id, missing, lease_id),
            (session_id, device_id, missing),
        ):
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        "INSERT INTO session_commands "
                        "(id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, "
                        "status, idempotency_key, request_hash, created_at) "
                        "VALUES (:id, :session, :device, :lease, 1, 'pause', 'pending', :key, :hash, :ts)"
                    ),
                    {
                        "id": uuid4().hex,
                        "session": bad_session,
                        "device": bad_device,
                        "lease": bad_lease,
                        "key": f"cmd-{uuid4().hex[:8]}",
                        "hash": valid_hex,
                        "ts": TS,
                    },
                )

        # lease_recovery_audits rejects nonexistent session, lease, device, or command IDs.
        for bad_session, bad_lease, bad_device, bad_cmd in (
            (missing, lease_id, device_id, None),
            (session_id, missing, device_id, None),
            (session_id, lease_id, missing, None),
            (session_id, lease_id, device_id, missing),
        ):
            with conn.begin_nested(), pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        "INSERT INTO lease_recovery_audits "
                        "(id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, "
                        "entitlement_type, previous_lease_status, final_lease_status, review_note, "
                        "actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (:id, :session, :lease, :device, :cmd, 'owner_waiver', 'stop', 'wallet', "
                        "'active', 'cancelled', 'reviewed', 'owner', :key, :ts, :ts)"
                    ),
                    {
                        "id": uuid4().hex,
                        "session": bad_session,
                        "lease": bad_lease,
                        "device": bad_device,
                        "cmd": bad_cmd,
                        "key": f"aud-{uuid4().hex[:8]}",
                        "ts": TS,
                    },
                )
    engine.dispose()
