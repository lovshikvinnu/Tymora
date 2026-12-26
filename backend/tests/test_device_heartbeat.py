"""Focused Stage 3.4 PR C tests: authenticated device heartbeat and health reporting."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
import secrets
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.agent_enrollment import reset_enrollment_rate_limiters
from app.core.config import Settings
from app.core.crypto import (
    b64url_encode,
    build_canonical_hmac_message,
    compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
    decode_device_secret,
)
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import to_utc_iso, utc_now
from app.database.session import build_engine
from app.main import create_app
from app.models.debt import DebtLot
from app.models.enforcement import EnforcementDevice
from app.models.entertainment import EntertainmentSession
from app.models.wallet import WalletTransaction
from app.repositories import enforcement_repository
from app.services import device_service

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}
FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "hmac_secret",
        "credential_ciphertext",
        "credential_key_id",
        "token_verifier",
        "signing_private_key",
        "enrollment_token",
        "nonce",
    }
)


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int | float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _setup_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allow_trusted_local_services: bool = False,
) -> tuple[TestClient, _FakeClock, str]:
    reset_enrollment_rate_limiters()
    clock = _FakeClock(utc_now().replace(microsecond=0))
    monkeypatch.setattr(device_service, "utc_now", clock.now)

    db_path = tmp_path / "pr_c_heartbeat.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    master_key = secrets.token_bytes(32)
    root_priv = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()

    hmac_path = tmp_path / "hmac.key"
    hmac_path.write_bytes(master_key)
    sign_path = tmp_path / "sign.pem"
    sign_path.write_bytes(
        online_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    root_path = tmp_path / "root_pub.pem"
    root_path.write_bytes(
        root_priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    cert, sig = create_signing_certificate(
        root_private_key=root_priv,
        kid="signing-v1",
        online_public_key=online_priv.public_key(),
        not_before=clock.current - timedelta(hours=1),
        not_after=clock.current + timedelta(days=30),
    )
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(json.dumps({"certificate": cert, "root_signature": sig}), encoding="utf-8")
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=clock.current - timedelta(hours=1),
        expires_at=clock.current + timedelta(days=30),
        revoked_kids=[],
    )
    rev_path = tmp_path / "rev.json"
    rev_path.write_text(
        json.dumps({"revocation_list": rev_list, "root_signature": rev_sig}),
        encoding="utf-8",
    )

    settings = Settings(
        _env_file=None,
        env="test",
        database_url=db_url,
        allow_trusted_local_services=allow_trusted_local_services,
        hmac_master_key_id="master-v1",
        hmac_master_key_file=str(hmac_path),
        signing_key_id="signing-v1",
        signing_private_key_file=str(sign_path),
        signing_certificate_file=str(cert_path),
        root_public_key_file=str(root_path),
        key_revocation_list_file=str(rev_path),
    )
    return TestClient(create_app(settings), base_url="http://127.0.0.1:8000"), clock, db_url


def _enroll_device(client: TestClient, *, display_name: str = "Agent PC") -> tuple[str, str, bytes]:
    engine = client.app.state.db_engine  # type: ignore[attr-defined]
    tok = device_service.create_enrollment_token(engine, created_by="owner")
    resp = client.post(
        "/api/v1/agent/enrollments",
        headers={"Host": "127.0.0.1:8000"},
        json={"enrollment_token": tok.enrollment_token, "display_name": display_name},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return body["device_id"], body["hmac_secret"], decode_device_secret(body["hmac_secret"])


def _configure_targets(
    client: TestClient, device_id: str, targets: list[dict[str, object]]
) -> dict[str, str]:
    resp = client.put(
        f"/api/v1/devices/{device_id}/targets",
        headers=BROWSER_MUT_HEADERS,
        json={"targets": targets},
    )
    assert resp.status_code == 200, resp.text
    return {t["target_key"]: t["id"] for t in resp.json()["targets"]}


def _signed_agent_request(
    client: TestClient,
    *,
    method: str,
    path: str,
    device_id: str,
    secret: bytes,
    clock: _FakeClock,
    raw_body: bytes = b"",
    timestamp: int | None = None,
    nonce: str | None = None,
):
    ts = int(clock.current.timestamp()) if timestamp is None else timestamp
    nonce_val = nonce or b64url_encode(secrets.token_bytes(16))
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=b"",
        timestamp=ts,
        nonce_b64=nonce_val,
        body=raw_body,
    )
    sig = compute_hmac_signature(secret=secret, message=msg)
    headers = {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": nonce_val,
        "X-Tymora-Signature": sig,
    }
    if raw_body:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=raw_body if raw_body else None, headers=headers)


def _get_device_item(client: TestClient, device_id: str) -> dict[str, object]:
    listing = client.get("/api/v1/devices", headers=BROWSER_GET_HEADERS)
    assert listing.status_code == 200, listing.text
    for item in listing.json()["devices"]:
        if item["device_id"] == device_id:
            return item
    raise AssertionError(f"Device {device_id} missing from GET /api/v1/devices")


class TestHeartbeatAuthenticationAndValidation:
    def test_valid_hmac_raw_body_replay_skew_unknown_and_revoked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch, allow_trusted_local_services=True)
        with client:
            dev_id, secret_b64, secret = _enroll_device(client, display_name="Auth PC")
            target_map = _configure_targets(
                client,
                dev_id,
                [
                    {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                    {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                ],
            )
            t_steam, t_vlc = target_map["steam.exe"], target_map["vlc.exe"]

            # Browser CSRF-only call rejected (agent HMAC endpoint only).
            r_browser = client.post(
                "/api/v1/agent/heartbeat",
                headers=BROWSER_MUT_HEADERS,
                json={"health_state": "healthy", "pending_report_count": 0, "active_target_ids": []},
            )
            assert r_browser.status_code == 401
            assert r_browser.json()["error"]["code"] == "AGENT_AUTH_FAILED"

            # Valid raw JSON body with non-canonical whitespace signs byte-exactly; no Idempotency-Key required.
            raw_body = (
                f'{{  "health_state" : "healthy", "pending_report_count": 3, '
                f'"active_target_ids": ["{t_vlc}", "{t_steam}"]  }}'
            ).encode("utf-8")
            replay_nonce = b64url_encode(secrets.token_bytes(16))
            r_ok = _signed_agent_request(
                client,
                method="POST",
                path="/api/v1/agent/heartbeat",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                raw_body=raw_body,
                nonce=replay_nonce,
            )
            assert r_ok.status_code == 200, r_ok.text
            assert r_ok.headers.get("cache-control") == "no-store"
            body = r_ok.json()
            assert body["device_id"] == dev_id
            assert body["last_heartbeat_at"] == to_utc_iso(clock.current)
            assert body["health_state"] == "healthy"
            assert body["pending_report_count"] == 3
            assert body["active_target_ids"] == sorted([t_steam, t_vlc])
            assert secret_b64 not in r_ok.text
            assert replay_nonce not in r_ok.text

            # Exact nonce replay rejected.
            r_replay = _signed_agent_request(
                client,
                method="POST",
                path="/api/v1/agent/heartbeat",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                raw_body=raw_body,
                nonce=replay_nonce,
            )
            assert r_replay.status_code == 401
            assert r_replay.json()["error"]["code"] == "REPLAY_DETECTED"

            # Timestamp skew (> 60s) rejected.
            r_skew = _signed_agent_request(
                client,
                method="POST",
                path="/api/v1/agent/heartbeat",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                raw_body=raw_body,
                timestamp=int(clock.current.timestamp()) - 61,
            )
            assert r_skew.status_code == 401
            assert r_skew.json()["error"]["code"] == "AGENT_AUTH_FAILED"

            # Unknown device rejected.
            r_unknown = _signed_agent_request(
                client,
                method="POST",
                path="/api/v1/agent/heartbeat",
                device_id=str(uuid4()),
                secret=secret,
                clock=clock,
                raw_body=raw_body,
            )
            assert r_unknown.status_code == 401

            # Revoked (decommission) and compromised devices both rejected (403 DEVICE_REVOKED).
            for reason in ("decommission", "compromise"):
                d_id, _, d_sec = _enroll_device(client, display_name=f"Rev-{reason}")
                assert client.post(
                    f"/api/v1/devices/{d_id}/revoke",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                    json={"reason": reason},
                ).status_code == 200
                r_rev = _signed_agent_request(
                    client,
                    method="POST",
                    path="/api/v1/agent/heartbeat",
                    device_id=d_id,
                    secret=d_sec,
                    clock=clock,
                    raw_body=b'{"health_state":"healthy","pending_report_count":0,"active_target_ids":[]}',
                )
                assert r_rev.status_code == 403
                assert r_rev.json()["error"]["code"] == "DEVICE_REVOKED"

    def test_schema_bounds_duplicates_and_target_ownership_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch)
        with client:
            dev1_id, _, sec1 = _enroll_device(client, display_name="Dev-1")
            dev2_id, _, _ = _enroll_device(client, display_name="Dev-2")
            t1 = _configure_targets(
                client,
                dev1_id,
                [
                    {"target_key": "enabled.exe", "display_name": "Enabled", "enabled": True, "force_terminate": False},
                    {"target_key": "disabled.exe", "display_name": "Disabled", "enabled": False, "force_terminate": False},
                ],
            )
            t2 = _configure_targets(
                client,
                dev2_id,
                [{"target_key": "other.exe", "display_name": "Other", "enabled": True, "force_terminate": False}],
            )

            bad_payloads: list[dict[str, object]] = [
                # Extra / forbidden privacy-sensitive / client-timestamp fields
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [], "process_name": "chrome.exe"},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [], "executable_path": "C:/a.exe"},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [], "window_title": "Secret"},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [], "last_heartbeat_at": "2026-01-01T00:00:00Z"},
                # Invalid health states
                {"health_state": "offline", "pending_report_count": 0, "active_target_ids": []},
                {"health_state": "unknown", "pending_report_count": 0, "active_target_ids": []},
                # Pending report count bounds and strict int (reject bool, float, str)
                {"health_state": "healthy", "pending_report_count": -1, "active_target_ids": []},
                {"health_state": "healthy", "pending_report_count": 100001, "active_target_ids": []},
                {"health_state": "healthy", "pending_report_count": True, "active_target_ids": []},
                {"health_state": "healthy", "pending_report_count": False, "active_target_ids": []},
                {"health_state": "healthy", "pending_report_count": 1.0, "active_target_ids": []},
                {"health_state": "healthy", "pending_report_count": "1", "active_target_ids": []},
                # Duplicate target IDs (exact and case-insensitive) and > 256 targets
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [t1["enabled.exe"], t1["enabled.exe"]]},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [t1["enabled.exe"], t1["enabled.exe"].upper()]},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [str(uuid4()) for _ in range(257)]},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": ["not-a-uuid"]},
                # Unknown, disabled, and cross-device targets
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [str(uuid4())]},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [t1["disabled.exe"]]},
                {"health_state": "healthy", "pending_report_count": 0, "active_target_ids": [t2["other.exe"]]},
            ]
            for payload in bad_payloads:
                raw = json.dumps(payload).encode("utf-8")
                res = _signed_agent_request(
                    client,
                    method="POST",
                    path="/api/v1/agent/heartbeat",
                    device_id=dev1_id,
                    secret=sec1,
                    clock=clock,
                    raw_body=raw,
                )
                assert res.status_code == 422, f"Expected 422 for {payload!r}, got {res.status_code}: {res.text}"

            # None of the rejected heartbeats persisted a heartbeat snapshot.
            item = _get_device_item(client, dev1_id)
            assert item["last_heartbeat_at"] is None
            assert item["is_online"] is False
            assert item["is_stale"] is True
            assert item["health_status"] == "offline"
            assert item["pending_report_count"] is None
            assert item["active_target_ids"] == []


class TestHeartbeatPersistenceHealthAndRegressions:
    def test_owner_device_health_states_120s_boundary_stale_and_last_seen_separation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch)
        with client:
            dev_id, secret_b64, secret = _enroll_device(client, display_name="Main PC")
            target_map = _configure_targets(
                client,
                dev_id,
                [{"target_key": "game.exe", "display_name": "Game", "enabled": True, "force_terminate": False}],
            )
            game_id = target_map["game.exe"]

            # Never-seen device: offline & stale, no fabricated pending_report_count.
            initial = _get_device_item(client, dev_id)
            assert initial["last_seen_at"] is None
            assert initial["last_heartbeat_at"] is None
            assert initial["is_online"] is False
            assert initial["is_stale"] is True
            assert initial["health_status"] == "offline"
            assert initial["pending_report_count"] is None
            assert initial["active_target_ids"] == []

            # Report each allowed health state.
            for state, pending, actives in (
                ("recovering", 2, []),
                ("needs_attention", 5, [game_id]),
                ("healthy", 1, [game_id]),
            ):
                hb_time = clock.current
                res = _signed_agent_request(
                    client,
                    method="POST",
                    path="/api/v1/agent/heartbeat",
                    device_id=dev_id,
                    secret=secret,
                    clock=clock,
                    raw_body=json.dumps(
                        {
                            "health_state": state,
                            "pending_report_count": pending,
                            "active_target_ids": actives,
                        }
                    ).encode("utf-8"),
                )
                assert res.status_code == 200, res.text
                item = _get_device_item(client, dev_id)
                assert item["health_status"] == state
                assert item["is_online"] is True
                assert item["is_stale"] is False
                assert item["last_heartbeat_at"] == to_utc_iso(hb_time)
                assert item["pending_report_count"] == pending
                assert item["active_target_ids"] == actives
                assert secret_b64 not in json.dumps(item)
                for key in FORBIDDEN_SECRET_KEYS:
                    assert key not in item

            hb_anchor = clock.current

            # Calling GET /api/v1/agent/state at +60s updates last_seen_at ONLY — NOT last_heartbeat_at.
            clock.advance(60)
            state_res = _signed_agent_request(
                client,
                method="GET",
                path="/api/v1/agent/state",
                device_id=dev_id,
                secret=secret,
                clock=clock,
            )
            assert state_res.status_code == 200, state_res.text
            item_60 = _get_device_item(client, dev_id)
            assert item_60["last_seen_at"] == to_utc_iso(clock.current)
            assert item_60["last_heartbeat_at"] == to_utc_iso(hb_anchor)
            assert item_60["is_online"] is True
            assert item_60["health_status"] == "healthy"

            # Exact 120s boundary -> still online and not stale.
            clock.advance(60)
            item_120 = _get_device_item(client, dev_id)
            assert item_120["is_online"] is True
            assert item_120["is_stale"] is False
            assert item_120["health_status"] == "healthy"

            # 121s -> offline & stale, retaining last known metadata explicitly marked stale.
            clock.advance(1)
            item_121 = _get_device_item(client, dev_id)
            assert item_121["is_online"] is False
            assert item_121["is_stale"] is True
            assert item_121["health_status"] == "offline"
            assert item_121["last_heartbeat_at"] == to_utc_iso(hb_anchor)
            assert item_121["pending_report_count"] == 1
            assert item_121["active_target_ids"] == [game_id]

            # Fresh heartbeat followed immediately by revoke -> revoked device is offline/stale.
            r_fresh = _signed_agent_request(
                client,
                method="POST",
                path="/api/v1/agent/heartbeat",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                raw_body=b'{"health_state":"healthy","pending_report_count":4,"active_target_ids":[]}',
            )
            assert r_fresh.status_code == 200
            assert _get_device_item(client, dev_id)["is_online"] is True

            assert client.post(
                f"/api/v1/devices/{dev_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            ).status_code == 200
            rev_item = _get_device_item(client, dev_id)
            assert rev_item["status"] == "revoked"
            assert rev_item["is_online"] is False
            assert rev_item["is_stale"] is True
            assert rev_item["health_status"] == "offline"
            assert rev_item["pending_report_count"] == 4

    def test_heartbeat_rollback_concurrency_and_zero_unrelated_mutations(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, db_url = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, _, _ = _enroll_device(client, display_name="Stable PC")
            target_map = _configure_targets(
                client,
                dev_id,
                [{"target_key": "app.exe", "display_name": "App", "enabled": True, "force_terminate": False}],
            )
            app_id = target_map["app.exe"]

            with Session(engine) as s:
                before = s.get(EnforcementDevice, UUID(dev_id))
                assert before is not None
                before_snapshot = (
                    before.id,
                    before.display_name,
                    before.status,
                    bytes(before.credential_ciphertext),
                    before.credential_key_id,
                    before.credential_version,
                    before.replaced_device_id,
                    before.target_version,
                    before.target_hash,
                    before.last_seen_at,
                )

            # Atomic rollback on simulated failure inside BEGIN IMMEDIATE.
            def _boom(*_args, **_kwargs):
                raise RuntimeError("simulated target lookup failure")

            orig_lookup = enforcement_repository.get_targets_by_ids
            monkeypatch.setattr(enforcement_repository, "get_targets_by_ids", _boom)
            with pytest.raises(RuntimeError, match="simulated target lookup failure"):
                device_service.record_device_heartbeat(
                    engine,
                    device_id=dev_id,
                    health_state="needs_attention",
                    pending_report_count=99,
                    active_target_ids=[app_id],
                )
            monkeypatch.setattr(enforcement_repository, "get_targets_by_ids", orig_lookup)

            with Session(engine) as s:
                after_fail = s.get(EnforcementDevice, UUID(dev_id))
                assert after_fail is not None
                assert after_fail.last_heartbeat_at is None
                assert after_fail.reported_health_state is None
                assert after_fail.pending_report_count is None
                assert after_fail.active_target_ids is None

            # Concurrent heartbeats across separate SQLAlchemy engines serialize cleanly.
            workers = 6
            worker_engines = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier = Barrier(workers)
            states = ["healthy", "recovering", "needs_attention"]

            def _worker(idx: int) -> int:
                we = worker_engines[idx]
                barrier.wait()
                res = device_service.record_device_heartbeat(
                    we,
                    device_id=dev_id,
                    health_state=states[idx % len(states)],
                    pending_report_count=idx,
                    active_target_ids=[app_id] if idx % 2 == 0 else [],
                    now_utc=clock.current + timedelta(seconds=idx),
                )
                return res.pending_report_count

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    counts = list(pool.map(_worker, range(workers)))
            finally:
                for we in worker_engines:
                    we.dispose()

            assert sorted(counts) == list(range(workers))

            # Unrelated device fields and all accounting tables remain completely untouched.
            with Session(engine) as s:
                after = s.get(EnforcementDevice, UUID(dev_id))
                assert after is not None
                assert (
                    after.id,
                    after.display_name,
                    after.status,
                    bytes(after.credential_ciphertext),
                    after.credential_key_id,
                    after.credential_version,
                    after.replaced_device_id,
                    after.target_version,
                    after.target_hash,
                    after.last_seen_at,
                ) == before_snapshot
                assert after.last_heartbeat_at is not None
                assert after.reported_health_state in states
                assert after.pending_report_count in range(workers)
                assert s.execute(select(EntertainmentSession)).all() == []
                assert s.execute(select(WalletTransaction)).all() == []
                assert s.execute(select(DebtLot)).all() == []

            # PR B rename still works and preserves heartbeat snapshot fields untouched.
            rename = client.patch(
                f"/api/v1/devices/{dev_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"display_name": "Renamed Stable PC"},
            )
            assert rename.status_code == 200
            renamed_item = _get_device_item(client, dev_id)
            assert renamed_item["display_name"] == "Renamed Stable PC"
            assert renamed_item["last_heartbeat_at"] is not None
