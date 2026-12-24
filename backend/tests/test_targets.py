"""Focused Stage 3.3 PR D (T4) tests: enforcement targets and canonical snapshots."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import encrypt_device_secret, generate_device_secret
from app.core.jcs import canonicalize_jcs
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.enforcement import EnforcementDevice, EnforcementTargetSnapshot
from app.services import target_service
from app.services.target_service import TargetInputSpec

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}
EMPTY_SHA256 = hashlib.sha256(b"[]").hexdigest()


def _setup_app(
    tmp_path: Path, *, allow_trusted_local_services: bool = False
) -> tuple[TestClient, str]:
    db_path = tmp_path / "targets.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    settings = Settings(
        _env_file=None,
        env="test",
        database_url=db_url,
        allow_trusted_local_services=allow_trusted_local_services,
    )
    app = create_app(settings)
    return TestClient(app, base_url="http://127.0.0.1:8000"), db_url


def _seed_device(engine, *, status: str = "active", revoke_reason: str | None = None) -> UUID:
    now = utc_now()
    device_id = uuid4()
    cipher = encrypt_device_secret(
        plaintext=generate_device_secret(),
        master_key=b"\x11" * 32,
        key_id="master-v1",
        device_id=device_id,
    )
    with immediate_transaction(engine) as session:
        session.add(
            EnforcementDevice(
                id=device_id,
                display_name="Laptop",
                status=status,
                credential_ciphertext=cipher,
                credential_key_id="master-v1",
                credential_version=1,
                created_at=now,
                revoked_at=now if status == "revoked" else None,
                revoke_reason=revoke_reason if status == "revoked" else None,
                target_version=0,
                target_hash=EMPTY_SHA256,
            )
        )
    return device_id


class TestEnforcementTargetsAndSnapshots:
    def test_create_replace_noop_revert_and_snapshot_immutability(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id = _seed_device(engine)

            # Initial GET: version 0, empty hash, no targets.
            r0 = client.get(f"/api/v1/devices/{device_id}/targets", headers=BROWSER_GET_HEADERS)
            assert r0.status_code == 200
            assert r0.json()["target_version"] == 0
            assert r0.json()["target_hash"] == EMPTY_SHA256
            assert r0.json()["targets"] == []
            assert "credential_ciphertext" not in r0.text
            assert "credential_key_id" not in r0.text

            # First PUT (intentionally unsorted order + one disabled target).
            payload_a = {
                "targets": [
                    {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                    {"target_key": "Discord.exe", "display_name": "Discord", "enabled": True, "force_terminate": True},
                    {"target_key": "unused.exe", "display_name": "Unused", "enabled": False, "force_terminate": False},
                ]
            }
            ra = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json=payload_a,
            )
            assert ra.status_code == 200
            body_a = ra.json()
            assert body_a["changed"] is True
            assert body_a["target_version"] == 1

            expected_canonical = canonicalize_jcs(
                [
                    {"display_name": "Discord", "force_terminate": True, "target_key": "Discord.exe"},
                    {"display_name": "Steam", "force_terminate": False, "target_key": "steam.exe"},
                ]
            )
            expected_hash_a = hashlib.sha256(expected_canonical).hexdigest()
            assert body_a["target_hash"] == expected_hash_a

            # Re-sending identical enabled target set while dropping the disabled target
            # persists the mutable removal WITHOUT bumping target_version or snapshot.
            ra_drop_disabled = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "Discord.exe", "display_name": "Discord", "enabled": True, "force_terminate": True},
                        {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                    ]
                },
            )
            assert ra_drop_disabled.status_code == 200
            assert ra_drop_disabled.json()["changed"] is True
            assert ra_drop_disabled.json()["target_version"] == 1
            assert ra_drop_disabled.json()["target_hash"] == expected_hash_a
            assert [t["target_key"] for t in ra_drop_disabled.json()["targets"]] == [
                "Discord.exe",
                "steam.exe",
            ]

            # Re-sending identical full configuration -> strict zero-write no-op.
            ra_noop = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                        {"target_key": "Discord.exe", "display_name": "Discord", "enabled": True, "force_terminate": True},
                    ]
                },
            )
            assert ra_noop.status_code == 200
            assert ra_noop.json()["changed"] is False
            assert ra_noop.json()["target_version"] == 1
            assert ra_noop.json()["target_hash"] == expected_hash_a

            # Change targets -> version 2.
            rb = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False}
                    ]
                },
            )
            assert rb.status_code == 200
            assert rb.json()["changed"] is True
            assert rb.json()["target_version"] == 2
            hash_b = rb.json()["target_hash"]
            assert hash_b != expected_hash_a

            # Revert to original hash A -> ALLOWED, creates NEW version 3 and new immutable snapshot!
            rc = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json=payload_a,
            )
            assert rc.status_code == 200
            assert rc.json()["changed"] is True
            assert rc.json()["target_version"] == 3
            assert rc.json()["target_hash"] == expected_hash_a

            with Session(engine) as sess:
                snaps = sess.execute(
                    select(EnforcementTargetSnapshot)
                    .where(EnforcementTargetSnapshot.device_id == device_id)
                    .order_by(EnforcementTargetSnapshot.version.asc())
                ).scalars().all()
                assert [(s.version, s.hash) for s in snaps] == [
                    (1, expected_hash_a),
                    (2, hash_b),
                    (3, expected_hash_a),
                ]
                assert snaps[0].canonical_json == expected_canonical.decode("utf-8")

    @pytest.mark.parametrize(
        "bad_key",
        [
            "C:\\Program Files\\app.exe",
            "/usr/bin/vlc",
            "vlc.exe --fullscreen",
            "app.exe; rm -rf /",
            "app.exe | cat",
            "../evil.exe",
            "   ",
            "app.exe ",
            "bad$key",
            "bad*key",
        ],
    )
    def test_rejects_invalid_executable_identities(self, tmp_path: Path, bad_key: str) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id = _seed_device(engine)
            resp = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={"targets": [{"target_key": bad_key, "display_name": "Bad"}]},
            )
            assert resp.status_code == 422

    def test_rejects_duplicate_target_keys_case_insensitive(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id = _seed_device(engine)
            resp = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "Steam.exe", "display_name": "Steam"},
                        {"target_key": "steam.exe", "display_name": "Steam Dup"},
                    ]
                },
            )
            assert resp.status_code == 422

    def test_missing_revoked_device_and_auth_isolation(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            revoked_id = _seed_device(engine, status="revoked", revoke_reason="decommission")

            # Missing device
            assert (
                client.get(f"/api/v1/devices/{uuid4()}/targets", headers=BROWSER_GET_HEADERS).status_code
                == 404
            )
            assert (
                client.put(
                    f"/api/v1/devices/{uuid4()}/targets",
                    headers=BROWSER_MUT_HEADERS,
                    json={"targets": []},
                ).status_code
                == 404
            )

            # Revoked device read allowed, write rejected 409 DEVICE_REVOKED
            assert (
                client.get(f"/api/v1/devices/{revoked_id}/targets", headers=BROWSER_GET_HEADERS).status_code
                == 200
            )
            r_rev = client.put(
                f"/api/v1/devices/{revoked_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={"targets": [{"target_key": "a.exe", "display_name": "A"}]},
            )
            assert r_rev.status_code == 409
            assert r_rev.json()["error"]["code"] == "DEVICE_REVOKED"

            # Non-browser GET and PUT rejected even when allow_trusted_local_services=True
            assert (
                client.get(f"/api/v1/devices/{revoked_id}/targets", headers={"Host": "127.0.0.1:8000"}).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/devices/{revoked_id}/targets",
                    headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1"},
                    json={"targets": []},
                ).status_code
                == 403
            )

    def test_concurrent_target_updates_serialize_cleanly(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id = _seed_device(engine)
            barrier = Barrier(4)

            def _update(idx: int) -> tuple[int, bool]:
                barrier.wait()
                view = target_service.replace_device_targets(
                    engine,
                    device_id=device_id,
                    targets=[
                        TargetInputSpec(
                            target_key=f"app{idx}.exe",
                            display_name=f"App {idx}",
                            enabled=True,
                            force_terminate=False,
                        )
                    ],
                )
                return view.target_version, bool(view.changed)

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(_update, range(4)))
            assert sorted(v for v, _ in results) == [1, 2, 3, 4]
            assert all(changed for _, changed in results)
            with Session(engine) as sess:
                snaps = sess.execute(
                    select(EnforcementTargetSnapshot).where(
                        EnforcementTargetSnapshot.device_id == device_id
                    )
                ).scalars().all()
                assert len(snaps) == 4

    def test_disabled_only_add_update_remove_preserves_version_and_snapshot(
        self, tmp_path: Path
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id = _seed_device(engine)

            # Seed one enabled target (v1, 1 snapshot).
            r1 = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False}
                    ]
                },
            )
            assert r1.status_code == 200
            v1_hash = r1.json()["target_hash"]
            assert r1.json()["target_version"] == 1
            assert r1.json()["changed"] is True

            # 1. Add disabled target -> persisted (changed=True), snapshot/version unchanged.
            r_add = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                        {"target_key": "unused.exe", "display_name": "Unused", "enabled": False, "force_terminate": False},
                    ]
                },
            )
            assert r_add.status_code == 200
            assert r_add.json()["changed"] is True
            assert r_add.json()["target_version"] == 1
            assert r_add.json()["target_hash"] == v1_hash
            by_key = {t["target_key"]: t for t in r_add.json()["targets"]}
            assert by_key["unused.exe"]["display_name"] == "Unused"
            assert by_key["unused.exe"]["enabled"] is False
            assert by_key["unused.exe"]["force_terminate"] is False

            # 2. Update disabled target metadata (display_name + force_terminate) -> persisted, version/hash unchanged.
            r_upd = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                        {"target_key": "unused.exe", "display_name": "Unused App", "enabled": False, "force_terminate": True},
                    ]
                },
            )
            assert r_upd.status_code == 200
            assert r_upd.json()["changed"] is True
            assert r_upd.json()["target_version"] == 1
            assert r_upd.json()["target_hash"] == v1_hash

            # Confirm GET reflects persisted disabled-target metadata.
            r_get = client.get(f"/api/v1/devices/{device_id}/targets", headers=BROWSER_GET_HEADERS)
            assert r_get.status_code == 200
            got_by_key = {t["target_key"]: t for t in r_get.json()["targets"]}
            assert got_by_key["unused.exe"]["display_name"] == "Unused App"
            assert got_by_key["unused.exe"]["force_terminate"] is True

            # 3. Identical full config -> strict zero-write no-op (changed=False).
            r_same = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "unused.exe", "display_name": "Unused App", "enabled": False, "force_terminate": True},
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                    ]
                },
            )
            assert r_same.status_code == 200
            assert r_same.json()["changed"] is False
            assert r_same.json()["target_version"] == 1
            assert r_same.json()["target_hash"] == v1_hash

            # 4. Remove disabled target -> persisted (changed=True), snapshot/version unchanged.
            r_rm = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False}
                    ]
                },
            )
            assert r_rm.status_code == 200
            assert r_rm.json()["changed"] is True
            assert r_rm.json()["target_version"] == 1
            assert r_rm.json()["target_hash"] == v1_hash
            assert [t["target_key"] for t in r_rm.json()["targets"]] == ["vlc.exe"]

            # Confirm still exactly 1 immutable snapshot row throughout all disabled-only edits.
            with Session(engine) as sess:
                snaps = sess.execute(
                    select(EnforcementTargetSnapshot).where(
                        EnforcementTargetSnapshot.device_id == device_id
                    )
                ).scalars().all()
                assert len(snaps) == 1
                assert snaps[0].version == 1
                assert snaps[0].hash == v1_hash
