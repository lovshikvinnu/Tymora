"""Stage 3.4 PR E comprehensive tests: temporary app exclusions, safe boundaries, snapshots, audits, and security."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select, text

from app.api.v1.agent_enrollment import reset_enrollment_rate_limiters
from app.core.config import Settings
from app.core.crypto import (
    b64url_encode,
    build_canonical_hmac_message,
    compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
    decode_device_secret,
    verify_lease_payload,
)
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import coerce_utc, utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, ExtensionAuthorization
from app.models.enforcement import (
    EnforcementTarget,
    EnforcementTargetSnapshot,
    SessionCommand,
    TargetExclusionAudit,
    TargetTemporaryExclusion,
)
from app.models.entertainment import EntertainmentSession, EntertainmentSessionLease
from app.models.focus import FocusSession
from app.models.policy import RewardPolicy
from app.models.wallet import CreditLot, IdempotencyRecord, WalletTransaction
from app.services import (
    command_service,
    debt_service,
    device_service,
    lease_service,
    policy_service,
    target_exclusion_service,
    target_service,
    wallet_service,
)
from app.services.target_service import TargetInputSpec

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}
EMPTY_SHA256 = hashlib.sha256(b"[]").hexdigest()


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _build_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allow_trusted_local_services: bool = False,
    db_name: str = "exclusions.db",
) -> tuple[TestClient, Settings, Ed25519PrivateKey, _FakeClock]:
    reset_enrollment_rate_limiters()
    clock = _FakeClock(utc_now().replace(microsecond=0))
    for mod in (
        lease_service,
        command_service,
        wallet_service,
        debt_service,
        device_service,
        target_service,
        target_exclusion_service,
    ):
        monkeypatch.setattr(mod, "utc_now", clock.now)

    db_path = tmp_path / db_name
    db_url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    master_key = secrets.token_bytes(32)
    root_priv = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()

    hmac_path = tmp_path / f"{db_name}.hmac.key"
    hmac_path.write_bytes(master_key)
    sign_path = tmp_path / f"{db_name}.sign.pem"
    sign_path.write_bytes(
        online_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    root_path = tmp_path / f"{db_name}.root_pub.pem"
    root_path.write_bytes(
        root_priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    cert, cert_sig = create_signing_certificate(
        root_private_key=root_priv,
        kid="signing-v1",
        online_public_key=online_priv.public_key(),
        not_before=clock.current - timedelta(hours=1),
        not_after=clock.current + timedelta(days=365),
    )
    cert_path = tmp_path / f"{db_name}.cert.json"
    cert_path.write_text(
        json.dumps({"certificate": cert, "root_signature": cert_sig}),
        encoding="utf-8",
    )
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=clock.current - timedelta(hours=1),
        expires_at=clock.current + timedelta(days=365),
        revoked_kids=[],
    )
    rev_path = tmp_path / f"{db_name}.revocation.json"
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
    app = create_app(settings)
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    return client, settings, root_priv, clock


def _enroll_device(client: TestClient, clock: _FakeClock, name: str = "Main PC") -> tuple[str, bytes]:
    tok = device_service.create_enrollment_token(
        client.app.state.db_engine,  # type: ignore[attr-defined]
        created_by="owner",
        now_utc=clock.current,
    )
    res = client.post(
        "/api/v1/agent/enrollments",
        json={"enrollment_token": tok.enrollment_token, "display_name": name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["device_id"], decode_device_secret(body["hmac_secret"])


def _seed_targets(client: TestClient, device_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    res = client.put(
        f"/api/v1/devices/{device_id}/targets",
        headers=BROWSER_MUT_HEADERS,
        json={"targets": items},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _agent_request(
    client: TestClient,
    *,
    method: str,
    path: str,
    device_id: str,
    secret: bytes,
    clock: _FakeClock,
    json_body: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    nonce: str | None = None,
    timestamp: int | None = None,
):
    raw_body = (
        json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        if json_body is not None
        else b""
    )
    ts = int(clock.current.timestamp()) if timestamp is None else timestamp
    actual_nonce = b64url_encode(secrets.token_bytes(16)) if nonce is None else nonce
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=b"",
        timestamp=ts,
        nonce_b64=actual_nonce,
        body=raw_body,
    )
    sig = compute_hmac_signature(secret=secret, message=msg)
    headers = {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": actual_nonce,
        "X-Tymora-Signature": sig,
    }
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=raw_body if json_body is not None else None, headers=headers)


def _seed_wallet_and_active_session(
    client: TestClient, device_id: str, clock: _FakeClock, *, credits_seconds: int = 300
) -> UUID:
    engine = client.app.state.db_engine  # type: ignore[attr-defined]
    with immediate_transaction(engine) as tx:
        policy = tx.execute(
            select(RewardPolicy).where(RewardPolicy.is_active.is_(True))
        ).scalar_one_or_none()
        if policy is None:
            policy = RewardPolicy(id=uuid4(), is_active=True, created_at=clock.current)
            tx.add(policy)
            tx.flush()
        focus_id = uuid4()
        tx.add(
            FocusSession(
                id=focus_id,
                policy_id=policy.id,
                title="Deep work",
                category="coding",
                session_mode="manual_online",
                status="completed",
                started_at=clock.current - timedelta(minutes=30),
                ended_at=clock.current,
                total_active_seconds=1800,
                reward_seconds_granted=credits_seconds,
                created_at=clock.current,
                updated_at=clock.current,
            )
        )
        tx.flush()
        wallet_service.earn_credits_in_tx(
            tx,
            focus_session_id=focus_id,
            policy_id=policy.id,
            requested_reward_seconds=credits_seconds,
            idempotency_key=str(uuid4()),
            now_utc=clock.current,
        )
    res = client.post(
        "/api/v1/entertainment-sessions",
        headers=BROWSER_MUT_HEADERS,
        json={"activity_label": "Gaming", "device_id": device_id},
    )
    assert res.status_code == 201, res.text
    return UUID(res.json()["id"])


def test_immediate_exclusion_fixed_duration_snapshot_and_independent_timers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch)
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                {"target_key": "discord.exe", "display_name": "Discord", "enabled": True, "force_terminate": True},
            ],
        )
        by_key = {t["target_key"]: t for t in seeded["targets"]}
        steam_id = by_key["steam.exe"]["id"]
        vlc_id = by_key["vlc.exe"]["id"]
        v1_hash = seeded["target_hash"]
        assert seeded["target_version"] == 1

        # Request exclusion for Steam -> immediate 201 active, exactly 1800s.
        t0 = clock.current
        k1 = str(uuid4())
        r1 = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": k1},
            json={"target_id": steam_id},
        )
        assert r1.status_code == 201, r1.text
        assert r1.headers["cache-control"] == "no-store"
        assert r1.headers["pragma"] == "no-cache"
        b1 = r1.json()
        assert b1["replayed"] is False
        excl1 = b1["exclusion"]
        assert excl1["status"] == "active"
        assert excl1["duration_seconds"] == 1800
        assert coerce_utc(datetime.fromisoformat(excl1["effective_at"].replace("Z", "+00:00"))) == t0
        assert coerce_utc(datetime.fromisoformat(excl1["expires_at"].replace("Z", "+00:00"))) == t0 + timedelta(seconds=1800)
        assert excl1["remaining_seconds"] == 1800
        assert excl1["effectively_excluded"] is True
        assert excl1["expiry_elapsed"] is False

        # Snapshot version bumped to 2, canonical hash matches [discord.exe, vlc.exe].
        _, expected_hash_v2 = target_service.compute_canonical_target_snapshot(
            [
                TargetInputSpec("vlc.exe", "VLC", True, False),
                TargetInputSpec("discord.exe", "Discord", True, True),
            ]
        )
        assert b1["target_version"] == 2
        assert b1["target_hash"] == expected_hash_v2
        assert b1["target_hash"] != v1_hash

        # Underlying configured target remains enabled=True!
        targets_after = client.get(f"/api/v1/devices/{dev_id}/targets", headers=BROWSER_GET_HEADERS).json()
        steam_cfg = next(t for t in targets_after["targets"] if t["id"] == steam_id)
        assert steam_cfg["enabled"] is True

        # Zero-write no-op on identical PUT /targets while Steam is excluded.
        noop = client.put(
            f"/api/v1/devices/{dev_id}/targets",
            headers=BROWSER_MUT_HEADERS,
            json={
                "targets": [
                    {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                    {"target_key": "vlc.exe", "display_name": "VLC", "enabled": True, "force_terminate": False},
                    {"target_key": "discord.exe", "display_name": "Discord", "enabled": True, "force_terminate": True},
                ]
            },
        )
        assert noop.status_code == 200
        assert noop.json()["changed"] is False
        assert noop.json()["target_version"] == 2
        assert noop.json()["target_hash"] == expected_hash_v2

        # Duplicate non-terminal exclusion for Steam rejected with 409 EXCLUSION_ALREADY_EXISTS.
        dup = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": steam_id},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "EXCLUSION_ALREADY_EXISTS"

        # Exclude VLC 5 minutes later -> independent timer!
        clock.advance(300)
        t1 = clock.current
        r2 = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": vlc_id},
        )
        assert r2.status_code == 201
        b2 = r2.json()
        assert b2["target_version"] == 3
        excl2 = b2["exclusion"]
        assert excl2["remaining_seconds"] == 1800
        assert coerce_utc(datetime.fromisoformat(excl2["expires_at"].replace("Z", "+00:00"))) == t1 + timedelta(seconds=1800)

        # Agent state reflects BOTH exclusions and only discord.exe as effective!
        state_res = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev_id, secret=secret, clock=clock
        )
        assert state_res.status_code == 200
        assert state_res.headers["cache-control"] == "no-store"
        assert state_res.headers["pragma"] == "no-cache"
        st = state_res.json()
        assert st["targets"]["effective_target_keys"] == ["discord.exe"]
        assert st["targets"]["target_version"] == 3
        assert len(st["target_exclusions"]) == 2
        by_excl_key = {e["target_key"]: e for e in st["target_exclusions"]}
        assert by_excl_key["steam.exe"]["remaining_seconds"] == 1500
        assert by_excl_key["vlc.exe"]["remaining_seconds"] == 1800

        # Exact historical snapshot v1 remains immutable.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            snaps = s.execute(
                select(EnforcementTargetSnapshot)
                .where(EnforcementTargetSnapshot.device_id == UUID(dev_id))
                .order_by(EnforcementTargetSnapshot.version.asc())
            ).scalars().all()
            assert [sn.version for sn in snaps] == [1, 2, 3]
            assert snaps[0].hash == v1_hash
            assert snaps[1].hash == expected_hash_v2

        # Early restore Steam -> version 4, Steam returns to effective set while VLC remains excluded.
        restore = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions/{excl1['id']}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={},
        )
        assert restore.status_code == 200
        rb = restore.json()
        assert rb["exclusion"]["status"] == "ended_early"
        assert rb["exclusion"]["end_reason"] == "early_restore"
        assert rb["target_version"] == 4
        _, expected_hash_v4 = target_service.compute_canonical_target_snapshot(
            [
                TargetInputSpec("steam.exe", "Steam", True, False),
                TargetInputSpec("discord.exe", "Discord", True, True),
            ]
        )
        assert rb["target_hash"] == expected_hash_v4


def test_validation_rejects_client_duration_timestamps_unknown_disabled_cross_device_and_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch)
    with client:
        dev1_id, _ = _enroll_device(client, clock, "PC 1")
        dev2_id, _ = _enroll_device(client, clock, "PC 2")
        t1 = _seed_targets(
            client,
            dev1_id,
            [
                {"target_key": "on.exe", "display_name": "On", "enabled": True, "force_terminate": False},
                {"target_key": "off.exe", "display_name": "Off", "enabled": False, "force_terminate": False},
            ],
        )
        t2 = _seed_targets(
            client,
            dev2_id,
            [{"target_key": "other.exe", "display_name": "Other", "enabled": True, "force_terminate": False}],
        )
        on_id = next(x["id"] for x in t1["targets"] if x["target_key"] == "on.exe")
        off_id = next(x["id"] for x in t1["targets"] if x["target_key"] == "off.exe")
        dev2_target_id = t2["targets"][0]["id"]

        # Reject client-supplied duration / timestamps / extra fields.
        for extra in (
            {"duration_seconds": 60},
            {"duration_seconds": 1800},
            {"effective_at": "2026-12-26T00:00:00Z"},
            {"expires_at": "2026-12-27T00:00:00Z"},
            {"unexpected": True},
        ):
            r = client.post(
                f"/api/v1/devices/{dev1_id}/target-exclusions",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"target_id": on_id, **extra},
            )
            assert r.status_code == 422, f"Expected 422 for {extra}, got {r.status_code}: {r.text}"

        # Reject missing Idempotency-Key.
        no_key = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers=BROWSER_MUT_HEADERS,
            json={"target_id": on_id},
        )
        assert no_key.status_code == 400
        assert no_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

        # Reject invalid device UUID.
        bad_dev = client.get("/api/v1/devices/not-a-uuid/target-exclusions", headers=BROWSER_GET_HEADERS)
        assert bad_dev.status_code == 422

        # Reject unknown target.
        unk = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": str(uuid4())},
        )
        assert unk.status_code == 404
        assert unk.json()["error"]["code"] == "TARGET_NOT_FOUND"

        # Reject cross-device target.
        cross = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": dev2_target_id},
        )
        assert cross.status_code == 404
        assert cross.json()["error"]["code"] == "TARGET_NOT_FOUND"

        # Reject disabled target.
        dis = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": off_id},
        )
        assert dis.status_code == 409
        assert dis.json()["error"]["code"] == "TARGET_DISABLED"

        # Revoke device 1 -> reject mutations with 403 DEVICE_REVOKED.
        device_service.revoke_device(
            client.app.state.db_engine,  # type: ignore[attr-defined]
            device_id=dev1_id,
            reason="decommission",
            review_note="test revoke",
            actor_reference="owner",
            idempotency_key=str(uuid4()),
            now_utc=clock.current,
        )
        rev_res = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": on_id},
        )
        assert rev_res.status_code == 403
        assert rev_res.json()["error"]["code"] == "DEVICE_REVOKED"


def test_safe_boundary_pending_activation_lease_immutability_expiry_and_renewal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, root_priv, clock = _build_env(tmp_path, monkeypatch)
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "game.exe", "display_name": "Game", "enabled": True, "force_terminate": True},
                {"target_key": "video.exe", "display_name": "Video", "enabled": True, "force_terminate": False},
            ],
        )
        game_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "game.exe")
        v1_hash = seeded["target_hash"]
        _seed_wallet_and_active_session(client, dev_id, clock, credits_seconds=600)

        # Issue initial signed lease (binds v1_hash).
        r_lease1 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={},
            idempotency_key=str(uuid4()),
        )
        assert r_lease1.status_code == 200, r_lease1.text
        lease1 = r_lease1.json()["next_lease"]
        assert lease1["target_snapshot_hash"] == v1_hash
        assert lease1["contract"]["payload"]["target_snapshot_hash"] == v1_hash
        # Verify signed lease contract against the app's active online signing public key.
        online_pub = client.app.state.crypto_context.signing_private_key.public_key()  # type: ignore[attr-defined]
        verify_lease_payload(
            public_key=online_pub,
            payload=lease1["contract"]["payload"],
            signature_b64=lease1["contract"]["signature"],
        )

        # Request exclusion while Lease 1 is active -> 202 pending_activation, countdown NOT running!
        r_pend = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": game_id},
        )
        assert r_pend.status_code == 202, r_pend.text
        pb = r_pend.json()
        assert pb["exclusion"]["status"] == "pending_activation"
        assert pb["exclusion"]["effective_at"] is None
        assert pb["exclusion"]["expires_at"] is None
        assert pb["exclusion"]["remaining_seconds"] is None
        assert pb["exclusion"]["effectively_excluded"] is False
        assert pb["target_version"] == 1
        assert pb["target_hash"] == v1_hash

        # Advance 15 seconds: countdown still NOT started while pending; lease 1 untouched!
        clock.advance(15)
        listed = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert listed["exclusions"][0]["status"] == "pending_activation"
        assert listed["exclusions"][0]["remaining_seconds"] is None
        assert listed["target_hash"] == v1_hash

        # Renew lease (settles lease 1 -> safe boundary -> activates exclusion -> issues lease 2 on FRESH hash!).
        clock.advance(15)
        activated_at = clock.current
        r_lease2 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={
                "prior_report": {
                    "lease_id": lease1["lease_id"],
                    "sequence_number": lease1["sequence_number"],
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 30,
                }
            },
            idempotency_key=str(uuid4()),
        )
        assert r_lease2.status_code == 200, r_lease2.text
        lease2 = r_lease2.json()["next_lease"]
        _, v2_hash = target_service.compute_canonical_target_snapshot(
            [TargetInputSpec("video.exe", "Video", True, False)]
        )
        assert lease2["target_snapshot_hash"] == v2_hash
        assert lease2["target_version"] == 2
        assert lease2["contract"]["payload"]["target_snapshot_hash"] == v2_hash

        # Lease 1 row in DB kept its immutable v1_hash!
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            l1_row = s.get(EntertainmentSessionLease, UUID(lease1["lease_id"]))
            assert l1_row is not None and l1_row.target_snapshot_hash == v1_hash

        # Timer started at activated_at (NOT request time).
        listed2 = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        excl = listed2["exclusions"][0]
        assert excl["status"] == "active"
        assert coerce_utc(datetime.fromisoformat(excl["effective_at"].replace("Z", "+00:00"))) == activated_at
        assert coerce_utc(datetime.fromisoformat(excl["expires_at"].replace("Z", "+00:00"))) == activated_at + timedelta(seconds=1800)

        # Request early restore while Lease 2 is active -> 202 pending_restoration; Lease 2 immutable!
        clock.advance(1)
        r_rest = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions/{excl['id']}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={},
        )
        assert r_rest.status_code == 202, r_rest.text
        assert r_rest.json()["exclusion"]["status"] == "pending_restoration"
        assert r_rest.json()["exclusion"]["restoration_reason"] == "early_restore"
        assert r_rest.json()["exclusion"]["effectively_excluded"] is True
        assert r_rest.json()["target_hash"] == v2_hash

        # Renew lease -> settles Lease 2 -> reconciles pending_restoration -> issues Lease 3 on v3_hash (game.exe restored)!
        clock.advance(30)
        r_lease3 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={
                "prior_report": {
                    "lease_id": lease2["lease_id"],
                    "sequence_number": lease2["sequence_number"],
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 30,
                }
            },
            idempotency_key=str(uuid4()),
        )
        assert r_lease3.status_code == 200, r_lease3.text
        lease3 = r_lease3.json()["next_lease"]
        assert lease3["target_snapshot_hash"] == v1_hash  # same canonical targets as v1
        assert lease3["target_version"] == 3  # new snapshot version!

        # Verify Lease 2 stayed immutable with v2_hash.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            l2_row = s.get(EntertainmentSessionLease, UUID(lease2["lease_id"]))
            assert l2_row is not None and l2_row.target_snapshot_hash == v2_hash
            audits = s.execute(
                select(TargetExclusionAudit)
                .where(TargetExclusionAudit.exclusion_id == UUID(excl["id"]))
                .order_by(TargetExclusionAudit.occurred_at.asc(), TargetExclusionAudit.id.asc())
            ).scalars().all()
            assert [a.event_type for a in audits] == [
                "requested_pending",
                "activated",
                "restoration_requested",
                "ended_early",
            ]


def test_expiry_boundary_restart_survival_and_read_only_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="expiry.db")
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [{"target_key": "media.exe", "display_name": "Media", "enabled": True, "force_terminate": False}],
        )
        media_id = seeded["targets"][0]["id"]
        v1_hash = seeded["target_hash"]

        created = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": media_id},
        )
        assert created.status_code == 201
        v2_hash = created.json()["target_hash"]
        assert v2_hash == EMPTY_SHA256

        # Advance 1799s (1s before expiry): still active, remaining=1, expiry_elapsed=False.
        clock.advance(1799)
        pre = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert pre["exclusions"][0]["status"] == "active"
        assert pre["exclusions"][0]["remaining_seconds"] == 1
        assert pre["exclusions"][0]["expiry_elapsed"] is False

        # Advance 1s (exact 1800s expiry): simulate app restart with fresh create_app().
        clock.advance(1)
    restarted = TestClient(create_app(settings), base_url="http://127.0.0.1:8000")
    with restarted:
        # Read-only GET must NOT mutate DB status, yet clearly reports expiry_elapsed=True, remaining_seconds=0!
        get_after = restarted.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert get_after["exclusions"][0]["status"] == "active"
        assert get_after["exclusions"][0]["remaining_seconds"] == 0
        assert get_after["exclusions"][0]["expiry_elapsed"] is True
        assert get_after["exclusions"][0]["effectively_excluded"] is True
        assert get_after["target_version"] == 2

        # Agent GET /state is also strictly read-only and does NOT mutate DB.
        agent_state = _agent_request(
            restarted, method="GET", path="/api/v1/agent/state", device_id=dev_id, secret=secret, clock=clock
        ).json()
        assert agent_state["target_exclusions"][0]["status"] == "active"
        assert agent_state["target_exclusions"][0]["expiry_elapsed"] is True
        assert agent_state["targets"]["target_version"] == 2

        # Now start a session and request lease renewal -> safe boundary expires the exclusion BEFORE issuing lease!
        _seed_wallet_and_active_session(restarted, dev_id, clock, credits_seconds=300)
        renew = _agent_request(
            restarted,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={},
            idempotency_key=str(uuid4()),
        )
        assert renew.status_code == 200, renew.text
        issued = renew.json()["next_lease"]
        assert issued["target_version"] == 3
        assert issued["target_snapshot_hash"] == v1_hash

        final_list = restarted.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert final_list["exclusions"][0]["status"] == "expired"
        assert final_list["exclusions"][0]["end_reason"] == "expired"


def test_command_completion_and_report_reconcile_pending_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="cmd_reconcile.db")
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [{"target_key": "app.exe", "display_name": "App", "enabled": True, "force_terminate": False}],
        )
        app_id = seeded["targets"][0]["id"]
        session_id = _seed_wallet_and_active_session(client, dev_id, clock, credits_seconds=300)

        lease1 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={},
            idempotency_key=str(uuid4()),
        ).json()["next_lease"]

        # Create pending exclusion while lease1 is active.
        pend = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": app_id},
        )
        assert pend.status_code == 202

        # Owner pauses session -> creates durable command; completing it reconciles the pending exclusion.
        pause_res = client.post(
            f"/api/v1/entertainment-sessions/{session_id}/pause",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
        )
        assert pause_res.status_code in (200, 202), pause_res.text
        cmd_id = pause_res.json()["command_id"]

        clock.advance(10)
        comp = _agent_request(
            client,
            method="POST",
            path=f"/api/v1/agent/commands/{cmd_id}/complete",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={
                "command_id": cmd_id,
                "device_id": dev_id,
                "enforcement_stopped": True,
                "final_report": {
                    "lease_id": lease1["lease_id"],
                    "entertainment_session_id": str(session_id),
                    "sequence_number": lease1["sequence_number"],
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
            },
            idempotency_key=str(uuid4()),
        )
        assert comp.status_code == 200, comp.text

        after = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert after["exclusions"][0]["status"] == "active"
        assert after["target_version"] == 2
        assert after["target_hash"] == EMPTY_SHA256


def test_idempotency_replay_conflict_and_post_7day_cache_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="idem_prune.db")
    with client:
        dev_id, _ = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "a.exe", "display_name": "A", "enabled": True, "force_terminate": False},
                {"target_key": "b.exe", "display_name": "B", "enabled": True, "force_terminate": False},
            ],
        )
        a_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "a.exe")
        b_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "b.exe")

        key = str(uuid4())
        r1 = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key},
            json={"target_id": a_id},
        )
        assert r1.status_code == 201
        excl_id = r1.json()["exclusion"]["id"]

        # Normal cached replay.
        r_rep = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key},
            json={"target_id": a_id},
        )
        assert r_rep.status_code == 201
        assert r_rep.json()["replayed"] is True
        assert r_rep.json()["exclusion"]["id"] == excl_id

        # Same key + different payload -> 409 IDEMPOTENCY_KEY_CONFLICT.
        r_conf = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key},
            json={"target_id": b_id},
        )
        assert r_conf.status_code == 409
        assert r_conf.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # Simulate 8 days passing and idempotency_records cache pruned.
        clock.advance(8 * 86400)
        engine = client.app.state.db_engine  # type: ignore[attr-defined]
        with immediate_transaction(engine) as tx:
            tx.execute(text("DELETE FROM idempotency_records"))

        # Retry same key + same payload AFTER cache prune -> clean replay, NO 500 IntegrityError, NO duplicate audit!
        r_post_prune = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key},
            json={"target_id": a_id},
        )
        assert r_post_prune.status_code == 200
        assert r_post_prune.json()["replayed"] is True
        assert r_post_prune.json()["exclusion"]["id"] == excl_id

        # Retry same key + different payload AFTER cache prune -> 409 IDEMPOTENCY_KEY_CONFLICT!
        r_post_prune_conf = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key},
            json={"target_id": b_id},
        )
        assert r_post_prune_conf.status_code == 409
        assert r_post_prune_conf.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            assert s.execute(select(func.count(TargetExclusionAudit.id))).scalar_one() == 1


def test_target_removal_and_disable_cancel_exclusions_and_preserve_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="target_cancel.db")
    with client:
        dev_id, _ = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "rm.exe", "display_name": "RemoveMe", "enabled": True, "force_terminate": False},
                {"target_key": "dis.exe", "display_name": "DisableMe", "enabled": True, "force_terminate": False},
            ],
        )
        rm_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "rm.exe")
        dis_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "dis.exe")

        client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": rm_id},
        )
        client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": dis_id},
        )

        # Remove rm.exe and disable dis.exe via PUT /targets.
        upd = client.put(
            f"/api/v1/devices/{dev_id}/targets",
            headers=BROWSER_MUT_HEADERS,
            json={
                "targets": [
                    {"target_key": "dis.exe", "display_name": "DisableMe", "enabled": False, "force_terminate": False}
                ]
            },
        )
        assert upd.status_code == 200
        assert upd.json()["target_hash"] == EMPTY_SHA256

        listed = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        by_key = {e["target_key"]: e for e in listed["exclusions"]}
        assert by_key["rm.exe"]["status"] == "cancelled"
        assert by_key["rm.exe"]["end_reason"] == "target_removed"
        assert by_key["dis.exe"]["status"] == "cancelled"
        assert by_key["dis.exe"]["end_reason"] == "target_disabled"

        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            # rm.exe target row deleted, yet audit rows survived!
            assert s.get(EnforcementTarget, UUID(rm_id)) is None
            audits = s.execute(select(TargetExclusionAudit)).scalars().all()
            assert len(audits) == 4
            assert sorted(a.event_type for a in audits) == ["activated", "activated", "cancelled", "cancelled"]


def test_concurrent_exclusion_requests_serialize_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="concurrent_excl.db")
    with client:
        dev_id, _ = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [{"target_key": "race.exe", "display_name": "Race", "enabled": True, "force_terminate": False}],
        )
        target_id = seeded["targets"][0]["id"]
        engine = client.app.state.db_engine  # type: ignore[attr-defined]
        barrier = Barrier(2)

        def _worker() -> int:
            barrier.wait()
            try:
                res = target_exclusion_service.request_exclusion(
                    engine,
                    device_id=dev_id,
                    target_id=target_id,
                    idempotency_key=str(uuid4()),
                    now_utc=clock.current,
                )
                return res.status_code
            except Exception as exc:
                return getattr(exc, "status_code", 500)

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(lambda _: _worker(), range(2)))

        assert codes == [201, 409]
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            assert s.execute(select(func.count(TargetTemporaryExclusion.id))).scalar_one() == 1
            assert s.execute(select(func.count(TargetExclusionAudit.id))).scalar_one() == 1


def test_owner_browser_only_security_agent_isolation_and_zero_accounting_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, _root_priv, clock = _build_env(
        tmp_path, monkeypatch, allow_trusted_local_services=True, db_name="sec_excl.db"
    )
    with client:
        dev1_id, secret1 = _enroll_device(client, clock, "PC 1")
        dev2_id, secret2 = _enroll_device(client, clock, "PC 2")
        t1 = _seed_targets(
            client,
            dev1_id,
            [{"target_key": "p1.exe", "display_name": "P1", "enabled": True, "force_terminate": False}],
        )
        t1_id = t1["targets"][0]["id"]
        _seed_wallet_and_active_session(client, dev1_id, clock, credits_seconds=420)

        # Snapshot wallet & debt state before exclusions.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            lots_before = s.execute(select(func.sum(CreditLot.remaining_seconds))).scalar_one()
            debt_before = s.execute(select(func.count(DebtLot.id))).scalar_one()
            tx_before = s.execute(select(func.count(WalletTransaction.id))).scalar_one()
            auth_before = s.execute(select(func.count(ExtensionAuthorization.id))).scalar_one()

        # Cross-site origin rejected on owner endpoint.
        bad_origin = client.get(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_GET_HEADERS, "Origin": "https://evil.example"},
        )
        assert bad_origin.status_code == 403

        # Missing X-Tymora-Request rejected on POST mutation.
        no_csrf = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_GET_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": t1_id},
        )
        assert no_csrf.status_code == 403

        # Agent HMAC caller CANNOT access or mutate owner exclusion endpoints even with allow_trusted_local_services=True.
        agent_post = _agent_request(
            client,
            method="POST",
            path=f"/api/v1/devices/{dev1_id}/target-exclusions",
            device_id=dev1_id,
            secret=secret1,
            clock=clock,
            json_body={"target_id": t1_id},
            idempotency_key=str(uuid4()),
        )
        assert agent_post.status_code == 403

        # Owner creates exclusion on dev1 (no unsettled lease yet, so activates immediately);
        # dev2 agent state must NOT see dev1's exclusions!
        created = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": t1_id},
        )
        assert created.status_code == 201

        dev2_state = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev2_id, secret=secret2, clock=clock
        )
        assert dev2_state.status_code == 200
        assert dev2_state.json()["target_exclusions"] == []

        # Replayed nonce rejected on agent state.
        nonce = b64url_encode(secrets.token_bytes(16))
        s_ok = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev1_id, secret=secret1, clock=clock, nonce=nonce
        )
        assert s_ok.status_code == 200
        s_rep = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev1_id, secret=secret1, clock=clock, nonce=nonce
        )
        assert s_rep.status_code == 401

        # Zero secret leakage in responses.
        raw_text = s_ok.text + created.text
        assert "hmac_secret" not in raw_text
        assert "credential_ciphertext" not in raw_text
        assert "credential_key_id" not in raw_text

        # Zero wallet, debt, tx, or extension auth mutations.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            assert s.execute(select(func.sum(CreditLot.remaining_seconds))).scalar_one() == lots_before
            assert s.execute(select(func.count(DebtLot.id))).scalar_one() == debt_before
            assert s.execute(select(func.count(WalletTransaction.id))).scalar_one() == tx_before
            assert s.execute(select(func.count(ExtensionAuthorization.id))).scalar_one() == auth_before


        # Zero wallet, debt, tx, or extension auth mutations.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            assert s.execute(select(func.sum(CreditLot.remaining_seconds))).scalar_one() == lots_before
            assert s.execute(select(func.count(DebtLot.id))).scalar_one() == debt_before
            assert s.execute(select(func.count(WalletTransaction.id))).scalar_one() == tx_before
            assert s.execute(select(func.count(ExtensionAuthorization.id))).scalar_one() == auth_before


def test_post_prune_idempotency_operation_and_resource_isolation_and_audit_triggers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #34 review fix: operation-scoped durable idempotency + DB-level audit immutability."""
    from sqlalchemy.exc import DatabaseError

    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="idem_scoped.db")
    with client:
        dev1_id, _ = _enroll_device(client, clock, "PC 1")
        dev2_id, _ = _enroll_device(client, clock, "PC 2")
        s1 = _seed_targets(
            client,
            dev1_id,
            [
                {"target_key": "a.exe", "display_name": "A", "enabled": True, "force_terminate": False},
                {"target_key": "b.exe", "display_name": "B", "enabled": True, "force_terminate": False},
            ],
        )
        s2 = _seed_targets(
            client,
            dev2_id,
            [{"target_key": "c.exe", "display_name": "C", "enabled": True, "force_terminate": False}],
        )
        a_id = next(t["id"] for t in s1["targets"] if t["target_key"] == "a.exe")
        b_id = next(t["id"] for t in s1["targets"] if t["target_key"] == "b.exe")
        c_id = s2["targets"][0]["id"]

        shared_key = str(uuid4())
        create_res = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={"target_id": a_id},
        )
        assert create_res.status_code == 201
        excl_id = create_res.json()["exclusion"]["id"]

        # Prune the 7-day idempotency cache.
        clock.advance(8 * 86400)
        engine = client.app.state.db_engine  # type: ignore[attr-defined]
        with immediate_transaction(engine) as tx:
            tx.execute(text("DELETE FROM idempotency_records"))

        # 1. Same key + same operation (create) + same target/device after pruning -> replay!
        create_replay = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={"target_id": a_id},
        )
        assert create_replay.status_code == 200
        assert create_replay.json()["replayed"] is True
        assert create_replay.json()["exclusion"]["id"] == excl_id

        # 2. Same key + same operation (create) + different target after pruning -> 409 conflict!
        diff_target = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={"target_id": b_id},
        )
        assert diff_target.status_code == 409
        assert diff_target.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # 3. Same key + same operation (create) + different device after pruning -> 409, NO cross-device replay!
        diff_device = client.post(
            f"/api/v1/devices/{dev2_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={"target_id": c_id},
        )
        assert diff_device.status_code == 409
        assert diff_device.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # 4. Same key reused for RESTORE operation after pruning -> independent operation behavior!
        restore_res = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions/{excl_id}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={},
        )
        assert restore_res.status_code == 200, restore_res.text
        assert restore_res.json()["replayed"] is False
        assert restore_res.json()["exclusion"]["id"] == excl_id
        assert restore_res.json()["exclusion"]["status"] == "expired"

        # Create a second exclusion on dev2 to verify cross-resource restore conflict.
        other_excl_res = client.post(
            f"/api/v1/devices/{dev2_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": c_id},
        )
        assert other_excl_res.status_code == 201
        other_excl_id = other_excl_res.json()["exclusion"]["id"]

        # Prune again and test restore replay + cross-resource restore conflict!
        clock.advance(8 * 86400)
        with immediate_transaction(engine) as tx:
            tx.execute(text("DELETE FROM idempotency_records"))

        # 5. Restore replay after pruning -> clean replay, zero duplicate audits/state transitions.
        restore_replay = client.post(
            f"/api/v1/devices/{dev1_id}/target-exclusions/{excl_id}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={},
        )
        assert restore_replay.status_code == 200
        assert restore_replay.json()["replayed"] is True
        assert restore_replay.json()["exclusion"]["id"] == excl_id

        # Same key on restore for a DIFFERENT exclusion/device -> 409 conflict!
        restore_cross = client.post(
            f"/api/v1/devices/{dev2_id}/target-exclusions/{other_excl_id}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": shared_key},
            json={},
        )
        assert restore_cross.status_code == 409
        assert restore_cross.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # 6. Verify exact audit count (dev1 create + dev1 restore + dev2 create = 3) and DB immutability.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            audits = s.execute(select(TargetExclusionAudit)).scalars().all()
            assert len(audits) == 3
            assert sorted(a.operation for a in audits) == [
                "target_exclusion_create",
                "target_exclusion_create",
                "target_exclusion_restore",
            ]
            audit_hex = audits[0].id.hex

        with engine.begin() as conn:
            with conn.begin_nested(), pytest.raises(DatabaseError, match="append-only; UPDATE is prohibited"):
                conn.execute(
                    text("UPDATE target_exclusion_audits SET actor_reference = 'evil' WHERE id = :id"),
                    {"id": audit_hex},
                )
            with conn.begin_nested(), pytest.raises(DatabaseError, match="append-only; DELETE is prohibited"):
                conn.execute(
                    text("DELETE FROM target_exclusion_audits WHERE id = :id"),
                    {"id": audit_hex},
                )


def test_expiry_elapsed_during_unsettled_lease_remains_excluded_until_safe_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #34 review fix: expires_at is earliest eligibility; expiry_elapsed=True != restored."""
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="expiry_unsafe.db")
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "media.exe", "display_name": "Media", "enabled": True, "force_terminate": False},
                {"target_key": "game.exe", "display_name": "Game", "enabled": True, "force_terminate": False},
            ],
        )
        media_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "media.exe")
        v1_hash = seeded["target_hash"]

        created = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": media_id},
        )
        assert created.status_code == 201
        excl_id = created.json()["exclusion"]["id"]
        v2_hash = created.json()["target_hash"]

        # Advance to 1790s and start a session + issue a 30s lease (covers 1790s..1820s, crossing expires_at=1800s).
        clock.advance(1790)
        _seed_wallet_and_active_session(client, dev_id, clock, credits_seconds=300)
        lease1 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={},
            idempotency_key=str(uuid4()),
        ).json()["next_lease"]
        assert lease1["target_snapshot_hash"] == v2_hash

        # Advance 15s -> now past expires_at (1805s > 1800s), yet lease1 is still unsettled!
        clock.advance(15)
        owner_view = client.get(
            f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS
        ).json()["exclusions"][0]
        assert owner_view["status"] == "active"
        assert owner_view["expiry_elapsed"] is True
        assert owner_view["remaining_seconds"] == 0
        assert owner_view["effectively_excluded"] is True  # STILL excluded until safe boundary!

        agent_state = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev_id, secret=secret, clock=clock
        ).json()
        assert agent_state["targets"]["effective_target_keys"] == ["game.exe"]
        assert agent_state["targets"]["target_hash"] == v2_hash
        assert agent_state["target_exclusions"][0]["expiry_elapsed"] is True
        assert agent_state["target_exclusions"][0]["effectively_excluded"] is True

        # Requesting restore during elapsed-but-unsafe boundary queues pending_restoration (reason='expired').
        rest = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions/{excl_id}/restore",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={},
        )
        assert rest.status_code == 202
        rb = rest.json()["exclusion"]
        assert rb["status"] == "pending_restoration"
        assert rb["restoration_reason"] == "expired"
        assert rb["expiry_elapsed"] is True
        assert rb["effectively_excluded"] is True

        # Settle lease1 via report -> safe boundary completes restoration and updates snapshot!
        clock.advance(15)
        rep = _agent_request(
            client,
            method="POST",
            path=f"/api/v1/agent/leases/{lease1['lease_id']}/report",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={
                "entertainment_session_id": lease1["entertainment_session_id"],
                "sequence_number": lease1["sequence_number"],
                "entitlement_type": "wallet",
                "reported_active_seconds": 30,
            },
            idempotency_key=str(uuid4()),
        )
        assert rep.status_code == 200, rep.text

        after = client.get(f"/api/v1/devices/{dev_id}/target-exclusions", headers=BROWSER_GET_HEADERS).json()
        assert after["target_version"] == 3
        assert after["target_hash"] == v1_hash
        assert after["exclusions"][0]["status"] == "expired"
        assert after["exclusions"][0]["effectively_excluded"] is False

        # Lease1 stayed completely immutable with v2_hash.
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            l1 = s.get(EntertainmentSessionLease, UUID(lease1["lease_id"]))
            assert l1 is not None and l1.target_snapshot_hash == v2_hash


def test_target_put_during_active_session_preserves_signed_lease_and_snapshot_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove frozen Stage 3.3 immediate PUT /targets preserves issued leases, snapshots, and commands."""
    client, _settings, _root_priv, clock = _build_env(tmp_path, monkeypatch, db_name="put_active.db")
    with client:
        dev_id, secret = _enroll_device(client, clock)
        seeded = _seed_targets(
            client,
            dev_id,
            [
                {"target_key": "keep.exe", "display_name": "Keep", "enabled": True, "force_terminate": False},
                {"target_key": "rm.exe", "display_name": "Remove", "enabled": True, "force_terminate": False},
            ],
        )
        rm_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "rm.exe")
        keep_id = next(t["id"] for t in seeded["targets"] if t["target_key"] == "keep.exe")

        # Exclude keep.exe (active) so v2 has [rm.exe].
        ex_keep = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": keep_id},
        )
        assert ex_keep.status_code == 201
        v2_hash = ex_keep.json()["target_hash"]

        session_id = _seed_wallet_and_active_session(client, dev_id, clock, credits_seconds=300)
        lease1 = _agent_request(
            client,
            method="POST",
            path="/api/v1/agent/leases/renew",
            device_id=dev_id,
            secret=secret,
            clock=clock,
            json_body={},
            idempotency_key=str(uuid4()),
        ).json()["next_lease"]
        lease1_snap_id = lease1["target_snapshot_id"]
        assert lease1["target_snapshot_hash"] == v2_hash

        # Queue a pending exclusion on rm.exe while lease1 is unsettled.
        pend_rm = client.post(
            f"/api/v1/devices/{dev_id}/target-exclusions",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"target_id": rm_id},
        )
        assert pend_rm.status_code == 202

        # Create an unresolved Pause command too.
        pause_res = client.post(
            f"/api/v1/entertainment-sessions/{session_id}/pause",
            headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
        )
        assert pause_res.status_code == 202
        cmd_id = pause_res.json()["command_id"]

        # Owner calls PUT /targets immediately during active lease + unresolved command:
        # keeps keep.exe (still excluded!), removes rm.exe (cancels pending exclusion), adds new.exe.
        put_res = client.put(
            f"/api/v1/devices/{dev_id}/targets",
            headers=BROWSER_MUT_HEADERS,
            json={
                "targets": [
                    {"target_key": "keep.exe", "display_name": "Keep", "enabled": True, "force_terminate": False},
                    {"target_key": "new.exe", "display_name": "New", "enabled": True, "force_terminate": False},
                ]
            },
        )
        assert put_res.status_code == 200
        _, expected_v3_hash = target_service.compute_canonical_target_snapshot(
            [TargetInputSpec("new.exe", "New", True, False)]
        )
        assert put_res.json()["target_version"] == 3
        assert put_res.json()["target_hash"] == expected_v3_hash

        # Existing signed lease, snapshot row, command, and session remain strictly unchanged!
        with client.app.state.db_session_factory() as s:  # type: ignore[attr-defined]
            l1_row = s.get(EntertainmentSessionLease, UUID(lease1["lease_id"]))
            assert l1_row is not None
            assert str(l1_row.target_snapshot_id) == lease1_snap_id
            assert l1_row.target_snapshot_hash == v2_hash
            snap_v2 = s.get(EnforcementTargetSnapshot, UUID(lease1_snap_id))
            assert snap_v2 is not None and snap_v2.hash == v2_hash
            cmd_row = s.get(SessionCommand, UUID(cmd_id))
            assert cmd_row is not None and cmd_row.status == "pending"
            ex_rm_row = s.get(TargetTemporaryExclusion, UUID(pend_rm.json()["exclusion"]["id"]))
            assert ex_rm_row is not None and ex_rm_row.status == "cancelled"
            assert ex_rm_row.end_reason == "target_removed"

        # Agent state clearly differentiates current_lease's immutable hash from latest targets hash.
        st = _agent_request(
            client, method="GET", path="/api/v1/agent/state", device_id=dev_id, secret=secret, clock=clock
        ).json()
        assert st["current_lease"]["target_snapshot_hash"] == v2_hash
        assert st["targets"]["target_hash"] == expected_v3_hash
        assert st["targets"]["effective_target_keys"] == ["new.exe"]
