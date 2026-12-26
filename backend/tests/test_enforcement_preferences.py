"""Focused Stage 3.4 PR D tests: backend-synchronized enforcement preferences."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timedelta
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
from app.core.time import coerce_utc, to_utc_iso, utc_now
from app.database.session import build_engine, immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, EntertainmentExtensionRequest, ExtensionAuthorization
from app.models.enforcement import (
    DeviceCredentialAudit,
    EnforcementDevice,
    EnforcementEnrollmentToken,
    EnforcementPreferences,
    EnforcementTarget,
    EnforcementTargetSnapshot,
    LeaseRecoveryAudit,
    SessionCommand,
)
from app.models.entertainment import EntertainmentLeaseReport, EntertainmentSession, EntertainmentSessionLease
from app.models.focus import FocusSession
from app.models.policy import EntertainmentPolicy, RewardPolicy
from app.models.wallet import CreditLot, CreditLotReservation, WalletAllocation, WalletTransaction
from app.services import (
    device_service,
    enforcement_preferences_service,
    idempotency_service,
    policy_service,
    wallet_service,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}
DEFAULT_PAYLOAD: dict[str, Any] = {
    "schema_version": 1,
    "exhaustion_mode": "close_and_lock",
    "save_warning_seconds": 30,
    "close_wait_seconds": 30,
    "notifications": {
        "low_balance": True,
        "exhaustion": True,
        "save_work": True,
        "extension_debt": True,
        "agent_health": True,
        "connectivity": True,
        "temporary_exclusion": True,
    },
    "default_extension_seconds": 300,
}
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
    monkeypatch.setattr(enforcement_preferences_service, "utc_now", clock.now)

    db_path = tmp_path / "pr_d_prefs.db"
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


def _signed_agent_request(
    client: TestClient,
    *,
    method: str,
    path: str,
    device_id: str,
    secret: bytes,
    clock: _FakeClock,
    query_string: bytes = b"",
    raw_body: bytes = b"",
    timestamp: int | None = None,
    nonce: str | None = None,
):
    ts = int(clock.current.timestamp()) if timestamp is None else timestamp
    nonce_val = nonce or b64url_encode(secrets.token_bytes(16))
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=query_string,
        timestamp=ts,
        nonce_b64=nonce_val,
        body=raw_body,
    )
    sig = compute_hmac_signature(secret=secret, message=msg)
    full_path = f"{path}?{query_string.decode('ascii')}" if query_string else path
    headers = {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": nonce_val,
        "X-Tymora-Signature": sig,
    }
    if raw_body:
        headers["Content-Type"] = "application/json"
    return client.request(method, full_path, content=raw_body if raw_body else None, headers=headers)


class TestEnforcementPreferencesValidationAndOwnerAPI:
    def test_defaults_update_noop_replay_conflict_and_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]

            # Initial GET returns seeded defaults, no-store, revision=1.
            g0 = client.get("/api/v1/enforcement-preferences", headers=BROWSER_GET_HEADERS)
            assert g0.status_code == 200, g0.text
            assert g0.headers.get("cache-control") == "no-store"
            assert g0.headers.get("pragma") == "no-cache"
            d0 = g0.json()
            assert d0["schema_version"] == 1
            assert d0["revision"] == 1
            assert d0["exhaustion_mode"] == "close_and_lock"
            assert d0["save_warning_seconds"] == 30
            assert d0["close_wait_seconds"] == 30
            assert d0["notifications"] == DEFAULT_PAYLOAD["notifications"]
            assert d0["default_extension_seconds"] == 300
            initial_updated_at = d0["updated_at"]

            # No-op PUT with identical effective preferences does NOT increment revision or updated_at.
            clock.advance(60)
            noop = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=DEFAULT_PAYLOAD,
            )
            assert noop.status_code == 200, noop.text
            assert noop.json()["revision"] == 1
            assert noop.json()["updated_at"] == initial_updated_at
            assert noop.json()["replayed"] is False

            # Actual update persists and increments revision to 2.
            updated_payload = copy.deepcopy(DEFAULT_PAYLOAD)
            updated_payload["exhaustion_mode"] = "close_without_persistent_lock"
            updated_payload["save_warning_seconds"] = 0
            updated_payload["close_wait_seconds"] = 120
            updated_payload["notifications"]["low_balance"] = False
            updated_payload["notifications"]["temporary_exclusion"] = False
            updated_payload["default_extension_seconds"] = 900
            key_u1 = str(uuid4())
            u1 = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_u1},
                json=updated_payload,
            )
            assert u1.status_code == 200, u1.text
            assert u1.headers.get("cache-control") == "no-store"
            u1_body = u1.json()
            assert u1_body["revision"] == 2
            assert u1_body["replayed"] is False
            assert u1_body["exhaustion_mode"] == "close_without_persistent_lock"
            assert u1_body["save_warning_seconds"] == 0
            assert u1_body["close_wait_seconds"] == 120
            assert u1_body["default_extension_seconds"] == 900
            assert u1_body["updated_at"] == to_utc_iso(clock.current)

            # Second distinct update -> revision 3 (all notifications false, boundary 1s extension).
            clock.advance(30)
            p2 = copy.deepcopy(updated_payload)
            p2["exhaustion_mode"] = "keep_open_during_grace"
            p2["save_warning_seconds"] = 120
            p2["close_wait_seconds"] = 0
            p2["default_extension_seconds"] = 1
            p2["notifications"] = {k: False for k in DEFAULT_PAYLOAD["notifications"]}
            u2 = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=p2,
            )
            assert u2.status_code == 200
            assert u2.json()["revision"] == 3

            # Replaying key_u1 returns exact original revision=2 snapshot with replayed=True.
            replay_u1 = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_u1},
                json=updated_payload,
            )
            assert replay_u1.status_code == 200
            assert replay_u1.json() == {**u1_body, "replayed": True}

            # Mismatched payload with key_u1 -> 409 IDEMPOTENCY_KEY_CONFLICT.
            conflict = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_u1},
                json=p2,
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Simulated failure during idempotency record store rolls back preference & revision.
            def _boom(*_args, **_kwargs):
                raise RuntimeError("simulated store failure")

            monkeypatch.setattr(idempotency_service, "store_cached_response", _boom)
            with pytest.raises(RuntimeError, match="simulated store failure"):
                enforcement_preferences_service.update_preferences(
                    engine,
                    schema_version=1,
                    exhaustion_mode="close_and_lock",
                    save_warning_seconds=15,
                    close_wait_seconds=15,
                    notifications=copy.deepcopy(DEFAULT_PAYLOAD["notifications"]),
                    default_extension_seconds=600,
                    idempotency_key=str(uuid4()),
                )

            with Session(engine) as s:
                row = s.get(EnforcementPreferences, 1)
                assert row is not None
                assert row.revision == 3
                assert row.exhaustion_mode == "keep_open_during_grace"

    def test_strict_validation_rejects_bad_inputs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _, _ = _setup_app(tmp_path, monkeypatch)
        with client:
            bad_payloads: list[dict[str, Any]] = []

            def _mut(**overrides: Any) -> dict[str, Any]:
                base = copy.deepcopy(DEFAULT_PAYLOAD)
                base.update(overrides)
                return base

            bad_payloads.extend(
                [
                    _mut(extra_field=True),
                    _mut(schema_version=0),
                    _mut(schema_version=2),
                    _mut(schema_version=True),
                    _mut(schema_version=1.0),
                    _mut(schema_version="1"),
                    _mut(exhaustion_mode="never_block"),
                    _mut(save_warning_seconds=-1),
                    _mut(save_warning_seconds=121),
                    _mut(save_warning_seconds=True),
                    _mut(save_warning_seconds=30.0),
                    _mut(save_warning_seconds="30"),
                    _mut(close_wait_seconds=-1),
                    _mut(close_wait_seconds=121),
                    _mut(close_wait_seconds=False),
                    _mut(close_wait_seconds=30.5),
                    _mut(close_wait_seconds="30"),
                    _mut(default_extension_seconds=0),
                    _mut(default_extension_seconds=901),
                    _mut(default_extension_seconds=True),
                    _mut(default_extension_seconds=300.0),
                    _mut(default_extension_seconds="300"),
                ]
            )
            # Notification strict bools and extra/missing keys
            bad_n1 = copy.deepcopy(DEFAULT_PAYLOAD)
            bad_n1["notifications"]["extra"] = True
            bad_n2 = copy.deepcopy(DEFAULT_PAYLOAD)
            bad_n2["notifications"]["low_balance"] = 1
            bad_n3 = copy.deepcopy(DEFAULT_PAYLOAD)
            bad_n3["notifications"]["exhaustion"] = "true"
            bad_n4 = copy.deepcopy(DEFAULT_PAYLOAD)
            del bad_n4["notifications"]["connectivity"]
            bad_payloads.extend([bad_n1, bad_n2, bad_n3, bad_n4])

            for payload in bad_payloads:
                res = client.put(
                    "/api/v1/enforcement-preferences",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                    json=payload,
                )
                assert res.status_code == 422, f"Expected 422 for {payload!r}, got {res.status_code}: {res.text}"

            # Missing Idempotency-Key -> 400; invalid UUIDv4 -> 422.
            r_missing = client.put(
                "/api/v1/enforcement-preferences",
                headers=BROWSER_MUT_HEADERS,
                json=DEFAULT_PAYLOAD,
            )
            assert r_missing.status_code == 400
            assert r_missing.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            r_bad_key = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": "not-a-uuid"},
                json=DEFAULT_PAYLOAD,
            )
            assert r_bad_key.status_code == 422

    def test_concurrent_updates_preserve_monotonic_revisions_and_idempotency(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, db_url = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            workers = 4
            same_key = str(uuid4())
            engines_same = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier_same = Barrier(workers)

            def _same_key(idx: int) -> tuple[int, bool]:
                we = engines_same[idx]
                barrier_same.wait()
                res = enforcement_preferences_service.update_preferences(
                    we,
                    schema_version=1,
                    exhaustion_mode="close_without_persistent_lock",
                    save_warning_seconds=45,
                    close_wait_seconds=45,
                    notifications=copy.deepcopy(DEFAULT_PAYLOAD["notifications"]),
                    default_extension_seconds=450,
                    idempotency_key=same_key,
                    now_utc=clock.current,
                )
                return res.revision, res.replayed

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    out = list(pool.map(_same_key, range(workers)))
            finally:
                for we in engines_same:
                    we.dispose()

            assert [r[0] for r in out] == [2] * workers
            assert [r[1] for r in out].count(False) == 1
            assert [r[1] for r in out].count(True) == workers - 1

            # Competing distinct updates serialize to exact monotonic revisions 3..6.
            engines_diff = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier_diff = Barrier(workers)

            def _diff_key(idx: int) -> int:
                we = engines_diff[idx]
                barrier_diff.wait()
                res = enforcement_preferences_service.update_preferences(
                    we,
                    schema_version=1,
                    exhaustion_mode="keep_open_during_grace",
                    save_warning_seconds=10 + idx,
                    close_wait_seconds=20 + idx,
                    notifications=copy.deepcopy(DEFAULT_PAYLOAD["notifications"]),
                    default_extension_seconds=300 + idx,
                    idempotency_key=str(uuid4()),
                    now_utc=clock.current + timedelta(seconds=idx + 1),
                )
                return res.revision

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    revisions = sorted(pool.map(_diff_key, range(workers)))
            finally:
                for we in engines_diff:
                    we.dispose()

            assert revisions == [3, 4, 5, 6]
            with Session(engine) as s:
                row = s.get(EnforcementPreferences, 1)
                assert row is not None and row.revision == 6


class TestEnforcementPreferencesSecurityAgentAndRegressions:
    def test_owner_and_agent_route_isolation_hmac_and_heartbeat_preservation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret_b64, secret = _enroll_device(client, display_name="Prefs PC")

            # Owner GET & PUT reject non-browser, disallowed Origin, cross-site, missing CSRF, and agent HMAC.
            for hdrs in (
                {"Host": "127.0.0.1:8000"},
                {"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1"},
                {"Host": "127.0.0.1:8000", "Origin": "https://evil.example", REQUIRED_CUSTOM_HEADER: "1"},
                {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "cross-site", REQUIRED_CUSTOM_HEADER: "1"},
            ):
                assert client.get("/api/v1/enforcement-preferences", headers=hdrs).status_code == 403
                assert client.put(
                    "/api/v1/enforcement-preferences",
                    headers={**hdrs, "Idempotency-Key": str(uuid4())},
                    json=DEFAULT_PAYLOAD,
                ).status_code == 403

            # Missing X-Tymora-Request on browser PUT rejected.
            assert (
                client.put(
                    "/api/v1/enforcement-preferences",
                    headers={**BROWSER_GET_HEADERS, "Idempotency-Key": str(uuid4())},
                    json=DEFAULT_PAYLOAD,
                ).status_code
                == 403
            )

            # Agent HMAC caller rejected on owner GET and PUT.
            assert _signed_agent_request(
                client, method="GET", path="/api/v1/enforcement-preferences",
                device_id=dev_id, secret=secret, clock=clock,
            ).status_code == 403
            assert _signed_agent_request(
                client, method="PUT", path="/api/v1/enforcement-preferences",
                device_id=dev_id, secret=secret, clock=clock,
                raw_body=json.dumps(DEFAULT_PAYLOAD).encode("utf-8"),
            ).status_code == 403

            # OPTIONS preflight allowlist enforced.
            assert client.options(
                "/api/v1/enforcement-preferences",
                headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example", "Access-Control-Request-Method": "PUT"},
            ).status_code == 403
            assert client.options(
                "/api/v1/enforcement-preferences",
                headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "PUT"},
            ).status_code == 200

            # Record a heartbeat at T0 so we can prove agent GET prefs updates last_seen_at ONLY.
            hb_time = clock.current
            hb_res = _signed_agent_request(
                client, method="POST", path="/api/v1/agent/heartbeat",
                device_id=dev_id, secret=secret, clock=clock,
                raw_body=b'{"health_state":"healthy","pending_report_count":0,"active_target_ids":[]}',
            )
            assert hb_res.status_code == 200

            # Update prefs as owner.
            new_prefs = copy.deepcopy(DEFAULT_PAYLOAD)
            new_prefs["exhaustion_mode"] = "keep_open_during_grace"
            new_prefs["save_warning_seconds"] = 60
            assert client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=new_prefs,
            ).status_code == 200

            # Agent GET at T0 + 45s returns exact effective snapshot, no-store, zero secrets, updates last_seen_at only.
            clock.advance(45)
            agent_get_nonce = b64url_encode(secrets.token_bytes(16))
            agent_res = _signed_agent_request(
                client, method="GET", path="/api/v1/agent/enforcement-preferences",
                device_id=dev_id, secret=secret, clock=clock,
                query_string=b"b=2&a=1", nonce=agent_get_nonce,
            )
            assert agent_res.status_code == 200, agent_res.text
            assert agent_res.headers.get("cache-control") == "no-store"
            assert agent_res.headers.get("pragma") == "no-cache"
            body = agent_res.json()
            assert body["revision"] == 2
            assert body["exhaustion_mode"] == "keep_open_during_grace"
            assert body["save_warning_seconds"] == 60
            assert secret_b64 not in agent_res.text
            assert agent_get_nonce not in agent_res.text
            for forbidden in FORBIDDEN_SECRET_KEYS:
                assert forbidden not in body

            with Session(engine) as s:
                dev = s.get(EnforcementDevice, UUID(dev_id))
                assert dev is not None
                assert dev.last_seen_at is not None
                assert to_utc_iso(coerce_utc(dev.last_seen_at)) == to_utc_iso(clock.current)
                assert dev.last_heartbeat_at is not None
                assert to_utc_iso(coerce_utc(dev.last_heartbeat_at)) == to_utc_iso(hb_time)

            # Replayed nonce rejected.
            assert _signed_agent_request(
                client, method="GET", path="/api/v1/agent/enforcement-preferences",
                device_id=dev_id, secret=secret, clock=clock,
                query_string=b"b=2&a=1", nonce=agent_get_nonce,
            ).status_code == 401

            # Timestamp skew rejected.
            assert _signed_agent_request(
                client, method="GET", path="/api/v1/agent/enforcement-preferences",
                device_id=dev_id, secret=secret, clock=clock,
                timestamp=int(clock.current.timestamp()) - 61,
            ).status_code == 401

            # Unknown device rejected.
            assert _signed_agent_request(
                client, method="GET", path="/api/v1/agent/enforcement-preferences",
                device_id=str(uuid4()), secret=secret, clock=clock,
            ).status_code == 401

            # Browser-only request on agent endpoint rejected.
            assert client.get(
                "/api/v1/agent/enforcement-preferences", headers=BROWSER_GET_HEADERS
            ).status_code == 401

            # Agent cannot mutate preferences (405 with valid HMAC, 401 without).
            for method in ("PUT", "POST", "PATCH", "DELETE"):
                mut_res = _signed_agent_request(
                    client, method=method, path="/api/v1/agent/enforcement-preferences",
                    device_id=dev_id, secret=secret, clock=clock,
                    raw_body=json.dumps(DEFAULT_PAYLOAD).encode("utf-8") if method != "DELETE" else b"",
                )
                assert mut_res.status_code == 405, f"Expected 405 for {method}, got {mut_res.status_code}"

            # Revoked (decommission) and compromised devices rejected (403).
            for reason in ("decommission", "compromise"):
                r_id, _, r_sec = _enroll_device(client, display_name=f"Rev-{reason}")
                assert client.post(
                    f"/api/v1/devices/{r_id}/revoke",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                    json={"reason": reason},
                ).status_code == 200
                assert _signed_agent_request(
                    client, method="GET", path="/api/v1/agent/enforcement-preferences",
                    device_id=r_id, secret=r_sec, clock=clock,
                ).status_code == 403

    def test_preferences_update_does_not_mutate_wallet_debt_sessions_devices_or_targets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _ = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, _, _ = _enroll_device(client, display_name="Invariant PC")
            client.put(
                f"/api/v1/devices/{dev_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={"targets": [{"target_key": "app.exe", "display_name": "App", "enabled": True, "force_terminate": False}]},
            )
            with immediate_transaction(engine) as tx:
                policy = policy_service.get_active_policy_or_error(tx)
                fs_id = uuid4()
                tx.add(
                    FocusSession(
                        id=fs_id,
                        policy_id=policy.id,
                        title="Seed",
                        category="coding",
                        session_mode="manual_online",
                        status="completed",
                        started_at=clock.current - timedelta(minutes=10),
                        ended_at=clock.current,
                        total_active_seconds=600,
                        reward_seconds_granted=120,
                        created_at=clock.current,
                        updated_at=clock.current,
                    )
                )
                tx.flush()
                wallet_service.earn_credits_in_tx(
                    tx,
                    focus_session_id=fs_id,
                    policy_id=policy.id,
                    requested_reward_seconds=120,
                    idempotency_key=str(uuid4()),
                    now_utc=clock.current,
                )

            def _table_snapshot() -> dict[str, int]:
                with Session(engine) as s:
                    return {
                        "wallet_tx": len(s.execute(select(WalletTransaction)).all()),
                        "credit_lots": len(s.execute(select(CreditLot)).all()),
                        "wallet_alloc": len(s.execute(select(WalletAllocation)).all()),
                        "reservations": len(s.execute(select(CreditLotReservation)).all()),
                        "debt_lots": len(s.execute(select(DebtLot)).all()),
                        "ext_req": len(s.execute(select(EntertainmentExtensionRequest)).all()),
                        "ext_auth": len(s.execute(select(ExtensionAuthorization)).all()),
                        "ent_sessions": len(s.execute(select(EntertainmentSession)).all()),
                        "leases": len(s.execute(select(EntertainmentSessionLease)).all()),
                        "reports": len(s.execute(select(EntertainmentLeaseReport)).all()),
                        "commands": len(s.execute(select(SessionCommand)).all()),
                        "recovery": len(s.execute(select(LeaseRecoveryAudit)).all()),
                        "devices": len(s.execute(select(EnforcementDevice)).all()),
                        "tokens": len(s.execute(select(EnforcementEnrollmentToken)).all()),
                        "cred_audits": len(s.execute(select(DeviceCredentialAudit)).all()),
                        "targets": len(s.execute(select(EnforcementTarget)).all()),
                        "snapshots": len(s.execute(select(EnforcementTargetSnapshot)).all()),
                        "reward_policies": len(s.execute(select(RewardPolicy)).all()),
                        "ent_policies": len(s.execute(select(EntertainmentPolicy)).all()),
                    }

            before = _table_snapshot()
            with Session(engine) as s:
                wallet_before = wallet_service.reconcile_wallet_state(s, now_utc=clock.current)
                dev_before = s.get(EnforcementDevice, UUID(dev_id))
                assert dev_before is not None
                cred_before = (
                    bytes(dev_before.credential_ciphertext),
                    dev_before.credential_key_id,
                    dev_before.credential_version,
                    dev_before.target_version,
                    dev_before.target_hash,
                )

            # Apply maximal UX relaxation preferences.
            relaxed = {
                "schema_version": 1,
                "exhaustion_mode": "keep_open_during_grace",
                "save_warning_seconds": 120,
                "close_wait_seconds": 120,
                "notifications": {k: False for k in DEFAULT_PAYLOAD["notifications"]},
                "default_extension_seconds": 900,
            }
            res = client.put(
                "/api/v1/enforcement-preferences",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=relaxed,
            )
            assert res.status_code == 200, res.text

            assert _table_snapshot() == before
            with Session(engine) as s:
                wallet_after = wallet_service.reconcile_wallet_state(s, now_utc=clock.current)
                assert wallet_after == wallet_before
                dev_after = s.get(EnforcementDevice, UUID(dev_id))
                assert dev_after is not None
                assert (
                    bytes(dev_after.credential_ciphertext),
                    dev_after.credential_key_id,
                    dev_after.credential_version,
                    dev_after.target_version,
                    dev_after.target_hash,
                ) == cred_before
