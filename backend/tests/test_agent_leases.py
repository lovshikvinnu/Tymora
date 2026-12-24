"""Focused Stage 3.3 PR E (T5) tests: agent state, sequential lease engine, D2 cutoff, Ed25519 signing, accounting, and concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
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
    LEASE_DOMAIN_SEPARATOR,
    b64url_encode,
    build_canonical_hmac_message,
    compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
    decode_device_secret,
    verify_key_revocation_list,
    verify_lease_payload,
    verify_signing_certificate,
)
from app.core.jcs import canonicalize_jcs
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import coerce_utc, to_utc_iso, utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, ExtensionAuthorization
from app.models.enforcement import EnforcementTargetSnapshot, SessionCommand
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
)
from app.models.focus import FocusSession, FocusSessionSegment
from app.models.policy import EntertainmentPolicy, RewardPolicy
from app.models.wallet import CreditLot, CreditLotReservation, WalletTransaction
from app.services import (
    debt_service,
    device_service,
    lease_service,
    policy_service,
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

    def advance(self, seconds: int | float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _setup_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allow_trusted_local_services: bool = False,
    revoked_kids: list[str] | None = None,
    cert_ttl_days: int = 30,
    rev_ttl_days: int = 30,
) -> tuple[TestClient, Ed25519PrivateKey, _FakeClock]:
    reset_enrollment_rate_limiters()
    clock = _FakeClock(utc_now().replace(microsecond=0))
    for mod in (lease_service, wallet_service, debt_service, device_service):
        monkeypatch.setattr(mod, "utc_now", clock.now)

    db_path = tmp_path / "pr_e.db"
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
    cert, cert_sig = create_signing_certificate(
        root_private_key=root_priv,
        kid="signing-v1",
        online_public_key=online_priv.public_key(),
        not_before=clock.current - timedelta(hours=1),
        not_after=clock.current + timedelta(days=cert_ttl_days),
    )
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(
        json.dumps({"certificate": cert, "root_signature": cert_sig}),
        encoding="utf-8",
    )
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=clock.current - timedelta(hours=1),
        expires_at=clock.current + timedelta(days=rev_ttl_days),
        revoked_kids=revoked_kids or [],
    )
    rev_path = tmp_path / "revocation.json"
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
    return client, root_priv, clock


def _enroll_device(client: TestClient, clock: _FakeClock, name: str = "Gaming PC") -> tuple[str, bytes]:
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
    extra_headers: dict[str, str] | None = None,
):
    raw_body = (
        json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        if json_body is not None
        else b""
    )
    ts = int(clock.current.timestamp())
    nonce = b64url_encode(secrets.token_bytes(16))
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=b"",
        timestamp=ts,
        nonce_b64=nonce,
        body=raw_body,
    )
    sig = compute_hmac_signature(secret=secret, message=msg)
    headers = {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": nonce,
        "X-Tymora-Signature": sig,
    }
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    if extra_headers:
        headers.update(extra_headers)
    return client.request(method, path, content=raw_body if raw_body else None, headers=headers)


def _seed_credits(
    engine,
    clock: _FakeClock,
    amount_seconds: int,
    *,
    expires_in_seconds: int | None = None,
) -> UUID:
    with immediate_transaction(engine) as tx:
        policy = policy_service.get_active_policy_or_error(tx)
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
                reward_seconds_granted=amount_seconds,
                created_at=clock.current,
                updated_at=clock.current,
            )
        )
        tx.flush()
        earn = wallet_service.earn_credits_in_tx(
            tx,
            focus_session_id=focus_id,
            policy_id=policy.id,
            requested_reward_seconds=amount_seconds,
            idempotency_key=str(uuid4()),
            now_utc=clock.current,
        )
        assert earn.credit_lot_id is not None
        if expires_in_seconds is not None:
            lot = tx.get(CreditLot, earn.credit_lot_id)
            assert lot is not None
            lot.expires_at = clock.current + timedelta(seconds=expires_in_seconds)
            tx.flush()
        return earn.credit_lot_id


def _start_session(client: TestClient, device_id: str, label: str = "Game") -> dict[str, Any]:
    res = client.post(
        "/api/v1/entertainment-sessions",
        headers=BROWSER_MUT_HEADERS,
        json={"device_id": device_id, "activity_label": label},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _confirm_extension(engine, clock: _FakeClock, session_id: str, requested_seconds: int) -> UUID:
    with immediate_transaction(engine) as tx:
        quote = debt_service.create_extension_quote_in_tx(
            tx,
            entertainment_session_id=session_id,
            requested_seconds=requested_seconds,
            idempotency_key=str(uuid4()),
        )
        auth = debt_service.confirm_extension_request_in_tx(
            tx,
            request_id=quote.request_id,
            idempotency_key=str(uuid4()),
        )
        return auth.authorization_id


# ---------------------------------------------------------------------------
# GET /api/v1/agent/state
# ---------------------------------------------------------------------------

class TestAgentState:
    def test_state_auth_target_snapshot_revocation_list_and_read_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, root_priv, clock = _setup_env(tmp_path, monkeypatch, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            other_id, other_secret = _enroll_device(client, clock, name="Other PC")

            # Unauthenticated / missing HMAC rejected even with trusted local services enabled.
            assert client.get("/api/v1/agent/state", headers={"Host": "127.0.0.1:8000"}).status_code == 401
            # Owner CSRF headers cannot authenticate agent routes.
            assert client.get("/api/v1/agent/state", headers=BROWSER_MUT_HEADERS).status_code == 401

            # Configure targets for device 1.
            t_res = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "steam.exe", "display_name": "Steam", "enabled": True, "force_terminate": False},
                        {"target_key": "unused.exe", "display_name": "Unused", "enabled": False, "force_terminate": False},
                    ]
                },
            )
            assert t_res.status_code == 200
            target_hash = t_res.json()["target_hash"]
            target_version = t_res.json()["target_version"]

            _seed_credits(engine, clock, 120)
            sess = _start_session(client, device_id)

            # Authenticated GET /agent/state returns full non-secret state + valid revocation list.
            state_res = _agent_request(
                client, method="GET", path="/api/v1/agent/state", device_id=device_id, secret=secret, clock=clock
            )
            assert state_res.status_code == 200, state_res.text
            assert state_res.headers.get("cache-control") == "no-store"
            raw_text = state_res.text
            for forbidden in ("credential_ciphertext", "credential_key_id", "hmac_secret", "token_verifier", "private_key"):
                assert forbidden not in raw_text

            body = state_res.json()
            assert body["device"]["device_id"] == device_id
            assert body["device"]["target_version"] == target_version
            assert body["device"]["target_hash"] == target_hash
            assert body["session"]["id"] == sess["id"]
            assert body["current_lease"] is None
            assert body["targets"]["snapshot_id"] is not None
            assert len(body["targets"]["items"]) == 2
            assert body["entitlement"]["available_wallet_seconds"] == 120
            assert body["entitlement"]["max_lease_seconds"] == 30

            # Root-signed key revocation list verifies under pinned offline root public key.
            verified_krl = verify_key_revocation_list(
                root_public_key=root_priv.public_key(),
                revocation_list=body["key_revocation_list"]["revocation_list"],
                root_signature=body["key_revocation_list"]["root_signature"],
                now_utc=clock.current,
            )
            assert verified_krl["list_version"] == 1
            assert verified_krl["revoked_kids"] == []

            # Another device must NOT see device 1's bound session.
            other_res = _agent_request(
                client, method="GET", path="/api/v1/agent/state", device_id=other_id, secret=other_secret, clock=clock
            )
            assert other_res.status_code == 200
            assert other_res.json()["session"] is None
            assert other_res.json()["current_lease"] is None

            # Verify GET caused no domain-state mutation (no leases, no reports, no txs beyond seed earn).
            with Session(engine) as s:
                assert len(s.execute(select(EntertainmentSessionLease)).scalars().all()) == 0
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0
                assert len(s.execute(select(WalletTransaction)).scalars().all()) == 1

            # Revoked device denied state reads even for decommission.
            rev = client.post(
                f"/api/v1/devices/{device_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            )
            assert rev.status_code == 200
            rev_state = _agent_request(
                client, method="GET", path="/api/v1/agent/state", device_id=device_id, secret=secret, clock=clock
            )
            assert rev_state.status_code == 403
            assert rev_state.json()["error"]["code"] == "DEVICE_REVOKED"


# ---------------------------------------------------------------------------
# Initial issuance, Ed25519 contract verification, policy bounds, lot expiry
# ---------------------------------------------------------------------------

class TestInitialLeaseIssuance:
    def test_wallet_lease_signature_snapshot_and_policy_bound(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, root_priv, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)

            # Set non-default max_lease_seconds=15 to verify explicit forwarding (not silent 30s default!).
            with immediate_transaction(engine) as tx:
                pol = tx.execute(select(EntertainmentPolicy)).scalar_one()
                pol.max_lease_seconds = 15
                tx.flush()

            t_res = client.put(
                f"/api/v1/devices/{device_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {"target_key": "game.exe", "display_name": "Game", "enabled": True, "force_terminate": True}
                    ]
                },
            )
            target_hash = t_res.json()["target_hash"]
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)

            renew_key = str(uuid4())
            res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=renew_key,
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["prior_settlement"] is None
            assert body["cutoff_required"] is False
            assert body["denial_reason"] is None

            nxt = body["next_lease"]
            assert nxt["sequence_number"] == 1
            assert nxt["entitlement_type"] == "wallet"
            assert nxt["authorized_seconds"] == 15
            assert nxt["target_snapshot_hash"] == target_hash
            assert nxt["target_snapshot_id"] is not None
            assert nxt["signing_key_id"] == "signing-v1"
            assert nxt["contract_version"] == 1
            assert nxt["available_balance_seconds"] == 45
            assert nxt["reserved_balance_seconds"] == 15

            # Verify embedded root-signed certificate & Ed25519 lease contract under exact JCS + 16-byte domain.
            cert_env = nxt["contract"]["signing_certificate"]
            online_pub = verify_signing_certificate(
                root_public_key=root_priv.public_key(),
                certificate=cert_env["certificate"],
                root_signature=cert_env["root_signature"],
                now_utc=clock.current,
                expected_kid="signing-v1",
            )
            payload = nxt["contract"]["payload"]
            assert payload["lease_id"] == nxt["lease_id"]
            assert payload["device_id"] == device_id
            assert payload["entertainment_session_id"] == sess["id"]
            assert payload["sequence_number"] == 1
            assert payload["authorized_seconds"] == 15
            assert payload["target_snapshot_hash"] == target_hash
            assert payload["kid"] == "signing-v1"
            assert payload["contract_version"] == 1
            verify_lease_payload(
                public_key=online_pub,
                payload=payload,
                signature_b64=nxt["contract"]["signature"],
            )
            # Confirm domain separator is exact 16-byte ASCII + LF.
            assert LEASE_DOMAIN_SEPARATOR == b"Tymora-Lease-v1\n"
            assert len(LEASE_DOMAIN_SEPARATOR) == 16

            # Tampering with JCS payload breaks verification.
            with pytest.raises(Exception):
                verify_lease_payload(
                    public_key=online_pub,
                    payload={**payload, "authorized_seconds": 16},
                    signature_b64=nxt["contract"]["signature"],
                )

            # Policy snapshot hash matches RFC 8785 JCS of active policy.
            with Session(engine) as s:
                pol_row = s.execute(select(EntertainmentPolicy)).scalar_one()
                expected_pol_hash = hashlib.sha256(
                    canonicalize_jcs(
                        {
                            "max_extension_seconds": pol_row.max_extension_seconds,
                            "max_lease_seconds": 15,
                            "max_outstanding_debt_seconds": pol_row.max_outstanding_debt_seconds,
                            "policy_id": str(pol_row.id),
                        }
                    )
                ).hexdigest()
                assert payload["policy_snapshot_hash"] == expected_pol_hash

                # Persisted lease row has exact T1/T5 binding columns.
                lease_row = s.get(EntertainmentSessionLease, UUID(nxt["lease_id"]))
                assert lease_row is not None
                assert str(lease_row.device_id) == device_id
                assert lease_row.target_snapshot_hash == target_hash
                assert str(lease_row.target_snapshot_id) == nxt["target_snapshot_id"]
                assert lease_row.signing_key_id == "signing-v1"
                assert lease_row.contract_version == 1

    def test_lot_expiry_clamps_lease_duration_and_rejects_ineligible_sessions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            other_id, other_secret = _enroll_device(client, clock, name="Wrong")

            # Missing session -> 404
            missing = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert missing.status_code == 404

            # Lot expires in 11s with 100s balance -> lease MUST clamp to 11s (never cross expiry).
            lot_id = _seed_credits(engine, clock, 100, expires_in_seconds=11)
            sess = _start_session(client, device_id)

            # Wrong device rejected with 403 DEVICE_MISMATCH.
            wrong_dev = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=other_id, secret=other_secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert wrong_dev.status_code == 403
            assert wrong_dev.json()["error"]["code"] == "DEVICE_MISMATCH"

            res = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert res.status_code == 200, res.text
            nxt = res.json()["next_lease"]
            assert nxt["authorized_seconds"] == 11
            with Session(engine) as s:
                lot = s.get(CreditLot, lot_id)
                assert lot is not None
                assert datetime.fromisoformat(nxt["expires_at"].replace("Z", "+00:00")) <= lot.expires_at.replace(tzinfo=timezone.utc)

            # Second initial issuance without prior_report rejected as LEASE_UNRECONCILED.
            dup = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert dup.status_code == 409
            assert dup.json()["error"]["code"] == "LEASE_UNRECONCILED"

            # Pause session -> renew rejected.
            with immediate_transaction(engine) as tx:
                ent = tx.get(EntertainmentSession, UUID(sess["id"]))
                assert ent is not None
                ent.status = "paused"
                ent.paused_at = clock.current
                tx.flush()
            paused_res = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert paused_res.status_code == 409
            assert paused_res.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    def test_missing_crypto_context_fails_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            _start_session(client, device_id)

            saved = client.app.state.crypto_context  # type: ignore[attr-defined]
            client.app.state.crypto_context = None  # type: ignore[attr-defined]
            try:
                res = _agent_request(
                    client, method="POST", path="/api/v1/agent/leases/renew",
                    device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
                )
                assert res.status_code == 503
            finally:
                client.app.state.crypto_context = saved  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Sequential renewal & D2 cutoff semantics
# ---------------------------------------------------------------------------

class TestSequentialRenewalAndD2Cutoff:
    def test_wallet_exhaustion_commits_prior_settlement_and_returns_d2_cutoff(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 20)
            sess = _start_session(client, device_id)

            # Issue L1 (20s wallet).
            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert r1.status_code == 200
            l1 = r1.json()["next_lease"]
            assert l1["authorized_seconds"] == 20

            # Settle L1 (20s used) with zero remaining wallet & no extension -> D2 HTTP 200 cutoff!
            clock.advance(20)
            cutoff_key = str(uuid4())
            r2 = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l1["lease_id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 20,
                    }
                },
                idempotency_key=cutoff_key,
            )
            assert r2.status_code == 200, r2.text
            b2 = r2.json()
            assert b2["cutoff_required"] is True
            assert b2["next_lease"] is None
            assert b2["denial_reason"] == "INSUFFICIENT_CREDITS"
            assert b2["prior_settlement"]["reported_active_seconds"] == 20
            assert b2["prior_settlement"]["settlement_outcome"] == "settled_spend"
            assert b2["prior_settlement"]["available_balance_seconds"] == 0
            assert b2["prior_settlement"]["session_total_active_seconds"] == 20
            assert b2["prior_settlement"]["session_credits_deducted_seconds"] == 20

            # Verify settlement actually COMMITTED in DB (never rolled back!).
            with Session(engine) as s:
                lease_row = s.get(EntertainmentSessionLease, UUID(l1["lease_id"]))
                assert lease_row is not None and lease_row.status == "settled"
                ent_row = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent_row is not None
                assert ent_row.total_active_seconds == 20
                assert ent_row.credits_deducted_seconds == 20
                # Open segment stays duration_seconds = NULL until closed.
                seg = s.execute(select(EntertainmentSessionSegment)).scalar_one()
                assert seg.ended_at is None
                assert seg.duration_seconds is None

            # Idempotent retry of D2 cutoff response replays exact payload without double-counting.
            r2_replay = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l1["lease_id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 20,
                    }
                },
                idempotency_key=cutoff_key,
            )
            assert r2_replay.status_code == 200
            assert r2_replay.json()["cutoff_required"] is True
            assert r2_replay.json()["prior_settlement"]["replayed"] is True
            with Session(engine) as s:
                ent_row = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent_row is not None and ent_row.total_active_seconds == 20

    def test_extension_transition_shared_clock_and_extension_exhaustion_d2_cutoff(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, device_id)

            # L1: 10s wallet lease.
            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l1 = r1.json()["next_lease"]
            assert l1["entitlement_type"] == "wallet" and l1["authorized_seconds"] == 10

            # Settle L1 via standalone report (full 10s) so wallet reaches 0.
            clock.advance(10)
            rep1 = _agent_request(
                client,
                method="POST",
                path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            )
            assert rep1.status_code == 200
            assert rep1.json()["session_total_active_seconds"] == 10
            assert rep1.json()["session_credits_deducted_seconds"] == 10

            # Confirm a 45s extension authorization.
            auth_id = _confirm_extension(engine, clock, sess["id"], 45)

            # Issue L2: 30s extension lease (policy max_lease_seconds=30).
            r2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert r2.status_code == 200, r2.text
            l2 = r2.json()["next_lease"]
            assert l2["sequence_number"] == 2
            assert l2["entitlement_type"] == "extension"
            assert l2["authorized_seconds"] == 30
            assert l2["extension_authorization_id"] == str(auth_id)

            # Renew: settle L2 (30s debt) -> issue L3 (15s remaining extension).
            clock.advance(30)
            r3 = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l2["lease_id"],
                        "sequence_number": 2,
                        "entitlement_type": "extension",
                        "reported_active_seconds": 30,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert r3.status_code == 200, r3.text
            b3 = r3.json()
            assert b3["prior_settlement"]["settlement_outcome"] == "settled_debt"
            assert b3["prior_settlement"]["session_total_active_seconds"] == 40
            # Extension debt MUST NOT increment credits_deducted_seconds!
            assert b3["prior_settlement"]["session_credits_deducted_seconds"] == 10
            l3 = b3["next_lease"]
            assert l3["sequence_number"] == 3
            assert l3["entitlement_type"] == "extension"
            assert l3["authorized_seconds"] == 15

            # Renew: settle L3 (15s debt) -> extension exhausted -> D2 HTTP 200 EXTENSION_NOT_AVAILABLE!
            clock.advance(15)
            r4 = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l3["lease_id"],
                        "sequence_number": 3,
                        "entitlement_type": "extension",
                        "reported_active_seconds": 15,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert r4.status_code == 200, r4.text
            b4 = r4.json()
            assert b4["cutoff_required"] is True
            assert b4["next_lease"] is None
            assert b4["denial_reason"] == "EXTENSION_NOT_AVAILABLE"
            assert b4["prior_settlement"]["authorization_status"] == "consumed"
            assert b4["prior_settlement"]["outstanding_debt_seconds"] == 45
            assert b4["prior_settlement"]["session_total_active_seconds"] == 55
            assert b4["prior_settlement"]["session_credits_deducted_seconds"] == 10

            # Verify no wallet transactions were created for extension leases (still only seed earn + L1 spend).
            with Session(engine) as s:
                txs = s.execute(select(WalletTransaction)).scalars().all()
                assert len(txs) == 2
                lots = s.execute(select(DebtLot)).scalars().all()
                assert sum(d.amount_seconds for d in lots) == 45

    def test_zero_and_partial_usage_and_unresolved_command_blocks_before_settlement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 90)
            sess = _start_session(client, device_id)

            # L1: 30s wallet.
            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l1 = r1.json()["next_lease"]

            # Partial usage (12s) settles L1, releases 18s -> L2 issued with 30s (78s left -> 48s available).
            clock.advance(12)
            r2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l1["lease_id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 12,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert r2.status_code == 200
            assert r2.json()["prior_settlement"]["released_seconds"] == 18
            assert r2.json()["prior_settlement"]["session_total_active_seconds"] == 12
            l2 = r2.json()["next_lease"]
            assert l2["sequence_number"] == 2

            # Zero-second usage on L2 creates no wallet spend tx.
            clock.advance(5)
            r3 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l2["lease_id"],
                        "sequence_number": 2,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 0,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert r3.status_code == 200
            assert r3.json()["prior_settlement"]["settlement_outcome"] == "settled_zero"
            assert r3.json()["prior_settlement"]["wallet_transaction_id"] is None
            assert r3.json()["prior_settlement"]["released_seconds"] == 30
            assert r3.json()["prior_settlement"]["session_total_active_seconds"] == 12
            l3 = r3.json()["next_lease"]

            # Seed an unresolved Pause command bound to L3 -> BOTH renew AND standalone report blocked BEFORE settlement!
            with immediate_transaction(engine) as tx:
                tx.add(
                    SessionCommand(
                        id=uuid4(),
                        entertainment_session_id=UUID(sess["id"]),
                        device_id=UUID(device_id),
                        lease_id=UUID(l3["lease_id"]),
                        sequence_number=1,
                        command_type="pause",
                        status="pending",
                        idempotency_key=str(uuid4()),
                        request_hash="a" * 64,
                        created_at=clock.current,
                    )
                )
                tx.flush()

            blocked_renew = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l3["lease_id"],
                        "sequence_number": 3,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 10,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert blocked_renew.status_code == 409
            assert blocked_renew.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            blocked_report = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l3['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 3,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            )
            assert blocked_report.status_code == 409
            assert blocked_report.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Confirm L3 remained active (unsettled!).
            with Session(engine) as s:
                row = s.get(EntertainmentSessionLease, UUID(l3["lease_id"]))
                assert row is not None and row.status == "active"


# ---------------------------------------------------------------------------
# Standalone reporting validation, replay, cancelled lease, and concurrency
# ---------------------------------------------------------------------------

class TestStandaloneReportingAndConcurrency:
    def test_report_validation_replay_conflict_and_cancelled_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            other_id, other_secret = _enroll_device(client, clock, name="Other")
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)

            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l1 = r1.json()["next_lease"]

            # Wrong device -> 403
            wrong_dev = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=other_id, secret=other_secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 5,
                },
                idempotency_key=str(uuid4()),
            )
            assert wrong_dev.status_code == 403

            # Out-of-range seconds -> 422
            too_high = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 31,
                },
                idempotency_key=str(uuid4()),
            )
            assert too_high.status_code == 422

            # Boolean rejected -> 422
            bool_secs = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": True,
                },
                idempotency_key=str(uuid4()),
            )
            assert bool_secs.status_code == 422

            # Valid settlement + identical idempotent replay + conflicting replay.
            clock.advance(10)
            rep_key = str(uuid4())
            ok_body = {
                "entertainment_session_id": sess["id"],
                "sequence_number": 1,
                "entitlement_type": "wallet",
                "reported_active_seconds": 10,
            }
            ok = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body=ok_body, idempotency_key=rep_key,
            )
            assert ok.status_code == 200
            assert ok.json()["replayed"] is False

            replay = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body=ok_body, idempotency_key=rep_key,
            )
            assert replay.status_code == 200
            assert replay.json()["replayed"] is True
            assert replay.json()["session_total_active_seconds"] == 10

            conflict = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={**ok_body, "reported_active_seconds": 11},
                idempotency_key=rep_key,
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Cancelled/waived lease rejects late reports with 409 LEASE_ALREADY_RESOLVED.
            r2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l2 = r2.json()["next_lease"]
            with immediate_transaction(engine) as tx:
                row = tx.get(EntertainmentSessionLease, UUID(l2["lease_id"]))
                assert row is not None
                row.status = "cancelled"
                tx.flush()

            cancelled = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 2,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 5,
                },
                idempotency_key=str(uuid4()),
            )
            assert cancelled.status_code == 409
            assert cancelled.json()["error"]["code"] == "LEASE_ALREADY_RESOLVED"

    def test_concurrent_renewals_and_reports_never_double_issue_or_double_spend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            device_id, _secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)
            sess = _start_session(client, device_id)

            # 4 concurrent initial lease renewals -> EXACTLY 1 succeeds, 3 fail with 409 LEASE_UNRECONCILED.
            barrier = Barrier(4)

            def _issue_worker() -> int:
                barrier.wait()
                try:
                    lease_service.renew_lease(
                        engine,
                        crypto_context=ctx,
                        device_id=device_id,
                        request=lease_service.LeaseRenewRequest(),
                        idempotency_key=str(uuid4()),
                        now_utc=clock.current,
                    )
                    return 200
                except Exception as exc:
                    return getattr(exc, "status_code", 500)

            with ThreadPoolExecutor(max_workers=4) as pool:
                statuses = list(pool.map(lambda _: _issue_worker(), range(4)))
            assert sorted(statuses) == [200, 409, 409, 409]

            with Session(engine) as s:
                leases = s.execute(select(EntertainmentSessionLease)).scalars().all()
                assert len(leases) == 1
                lease_id = leases[0].id

            # 4 concurrent duplicate reports with SAME idempotency key -> all succeed, EXACTLY 1 spend tx, no double count!
            shared_key = str(uuid4())
            rep_barrier = Barrier(4)

            def _report_worker() -> tuple[int, bool]:
                rep_barrier.wait()
                res = lease_service.report_lease(
                    engine,
                    device_id=device_id,
                    lease_id=lease_id,
                    request=lease_service.StandaloneLeaseReportRequest(
                        entertainment_session_id=UUID(sess["id"]),
                        sequence_number=1,
                        entitlement_type="wallet",
                        reported_active_seconds=15,
                    ),
                    idempotency_key=shared_key,
                    now_utc=clock.current,
                )
                return res.session_total_active_seconds, res.replayed

            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: _report_worker(), range(4)))
            assert all(total == 15 for total, _ in results)
            assert sum(1 for _, rep in results if not rep) == 1
            assert sum(1 for _, rep in results if rep) == 3

            with Session(engine) as s:
                spends = s.execute(
                    select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")
                ).scalars().all()
                assert len(spends) == 1
                assert spends[0].amount_seconds == -15
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent is not None
                assert ent.total_active_seconds == 15
                assert ent.credits_deducted_seconds == 15

    def test_released_extension_cutoff_reason_and_adr010_and_expired_krl(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch, rev_ttl_days=1)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 15)
            sess = _start_session(client, device_id)

            # L1: 15s wallet lease.
            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l1 = r1.json()["next_lease"]

            # ADR-010: starting a focus session while entertainment session is active MUST return 409.
            focus_res = client.post(
                "/api/v1/sessions",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"title": "Blocked", "category": "study", "session_mode": "manual_online"},
            )
            assert focus_res.status_code == 409

            # Settle L1 -> wallet 0, confirm extension, then release it -> next renewal returns EXTENSION_NOT_AVAILABLE.
            clock.advance(15)
            rep1 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 15,
                },
                idempotency_key=str(uuid4()),
            )
            assert rep1.status_code == 200
            auth_id = _confirm_extension(engine, clock, sess["id"], 30)
            with immediate_transaction(engine) as tx:
                debt_service.release_extension_authorization_in_tx(tx, authorization_id=auth_id)

            denied = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert denied.status_code == 409
            assert denied.json()["error"]["code"] == "EXTENSION_NOT_AVAILABLE"

            # Expired revocation list fails closed (503) on GET /agent/state and POST /agent/leases/renew.
            clock.advance(2 * 86400)
            exp_state = _agent_request(
                client, method="GET", path="/api/v1/agent/state",
                device_id=device_id, secret=secret, clock=clock,
            )
            assert exp_state.status_code == 503
            exp_renew = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert exp_renew.status_code == 503

    def test_concurrent_reports_with_different_keys_settle_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, _secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)
            l1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=_secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]

            barrier = Barrier(4)

            def _worker() -> int:
                barrier.wait()
                try:
                    lease_service.report_lease(
                        engine,
                        device_id=device_id,
                        lease_id=l1["lease_id"],
                        request=lease_service.StandaloneLeaseReportRequest(
                            entertainment_session_id=UUID(sess["id"]),
                            sequence_number=1,
                            entitlement_type="wallet",
                            reported_active_seconds=12,
                        ),
                        idempotency_key=str(uuid4()),
                        now_utc=clock.current,
                    )
                    return 200
                except Exception as exc:
                    return getattr(exc, "status_code", 500)

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(lambda _: _worker(), range(4)))
            assert sorted(codes) == [200, 409, 409, 409]
            with Session(engine) as s:
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent is not None
                assert ent.total_active_seconds == 12
                assert ent.credits_deducted_seconds == 12
                assert len(s.execute(select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")).scalars().all()) == 1

    def test_fifo_multi_lot_settlement_and_expired_lot_materialization(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            # Lot 1: 10s expiring in 60s; Lot 2: 50s expiring in 1 hour.
            lot1_id = _seed_credits(engine, clock, 10, expires_in_seconds=60)
            lot2_id = _seed_credits(engine, clock, 50, expires_in_seconds=3600)
            sess = _start_session(client, device_id)

            r1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            l1 = r1.json()["next_lease"]
            assert l1["authorized_seconds"] == 30

            # Advance past Lot 1 expiry while reserved; settle only 6s used -> Lot 1 uses 6s and remaining 4s expires!
            clock.advance(65)
            rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 6,
                },
                idempotency_key=str(uuid4()),
            )
            assert rep.status_code == 200, rep.text
            assert rep.json()["available_balance_seconds"] == 50
            with Session(engine) as s:
                lot1 = s.get(CreditLot, lot1_id)
                lot2 = s.get(CreditLot, lot2_id)
                assert lot1 is not None and lot1.status == "expired" and lot1.remaining_seconds == 0
                assert lot2 is not None and lot2.status == "active" and lot2.remaining_seconds == 50


# ---------------------------------------------------------------------------
# PR #25 Review Finding 1 — Single trusted issuance timestamp & lot boundaries
# ---------------------------------------------------------------------------

class TestTrustedIssuanceTimeAndLotExpiryBoundaries:
    def test_reservation_primitives_forbid_caller_supplied_timestamps(self) -> None:
        forbidden_params = {"now_utc", "issued_at", "expires_at"}
        for fn in (
            wallet_service.reserve_credits_for_lease_in_tx,
            wallet_service.reserve_bounded_credits_for_lease_in_tx,
            debt_service.issue_extension_lease_in_tx,
        ):
            params = set(inspect.signature(fn).parameters.keys())
            assert params.isdisjoint(forbidden_params), (
                f"{fn.__name__} must not accept caller-supplied timestamp params: "
                f"{params & forbidden_params}"
            )

    def test_single_trusted_clock_read_eliminates_toctou_and_matches_contract(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, root_priv, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            base_t0 = clock.current
            lot_id = _seed_credits(engine, clock, 60, expires_in_seconds=29)
            _start_session(client, device_id)

            # Replace wallet_service.utc_now with a ticking clock advancing +5s per call.
            # If issuance read the clock more than once, boundary calc and reservation would diverge.
            tick_calls = 0

            def _ticking_wallet_now() -> datetime:
                nonlocal tick_calls
                val = base_t0 + timedelta(seconds=5 * tick_calls)
                tick_calls += 1
                return val

            monkeypatch.setattr(wallet_service, "utc_now", _ticking_wallet_now)

            res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            )
            assert res.status_code == 200, res.text
            assert tick_calls == 1, f"Expected single trusted clock read, got {tick_calls}"

            nxt = res.json()["next_lease"]
            assert nxt["authorized_seconds"] == 29

            with Session(engine) as s:
                lot = s.get(CreditLot, lot_id)
                lease = s.get(EntertainmentSessionLease, UUID(nxt["lease_id"]))
                assert lot is not None and lease is not None
                persisted_issued = coerce_utc(lease.issued_at)
                persisted_expires = coerce_utc(lease.expires_at)
                assert persisted_issued == base_t0
                assert persisted_expires == coerce_utc(lot.expires_at)

                # Signed Ed25519 contract timestamps MUST match persisted lease row exactly.
                payload = nxt["contract"]["payload"]
                assert payload["issued_at"] == to_utc_iso(persisted_issued)
                assert payload["expires_at"] == to_utc_iso(persisted_expires)
                assert nxt["issued_at"] == to_utc_iso(persisted_issued)
                assert nxt["expires_at"] == to_utc_iso(persisted_expires)

                cert_env = nxt["contract"]["signing_certificate"]
                online_pub = verify_signing_certificate(
                    root_public_key=root_priv.public_key(),
                    certificate=cert_env["certificate"],
                    root_signature=cert_env["root_signature"],
                    now_utc=base_t0,
                    expected_kid="signing-v1",
                )
                verify_lease_payload(
                    public_key=online_pub,
                    payload=payload,
                    signature_b64=nxt["contract"]["signature"],
                )

    @pytest.mark.parametrize(
        ("expires_in_seconds", "expected_authorized"),
        [
            (29, 29),  # lot expires just before proposed 30s lease
            (30, 30),  # lot expires exactly at proposed 30s lease
            (31, 30),  # lot expires just after proposed 30s lease
        ],
    )
    def test_lot_expiry_just_before_exactly_at_and_just_after_proposed_lease(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        expires_in_seconds: int,
        expected_authorized: int,
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            lot_id = _seed_credits(engine, clock, 60, expires_in_seconds=expires_in_seconds)
            _start_session(client, device_id)

            res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            )
            assert res.status_code == 200, res.text
            nxt = res.json()["next_lease"]
            assert nxt["authorized_seconds"] == expected_authorized

            with Session(engine) as s:
                lot = s.get(CreditLot, lot_id)
                lease = s.get(EntertainmentSessionLease, UUID(nxt["lease_id"]))
                assert lot is not None and lease is not None
                assert coerce_utc(lease.expires_at) <= coerce_utc(lot.expires_at)
                assert nxt["contract"]["payload"]["issued_at"] == to_utc_iso(coerce_utc(lease.issued_at))
                assert nxt["contract"]["payload"]["expires_at"] == to_utc_iso(coerce_utc(lease.expires_at))

    def test_subsecond_and_exact_expiry_lots_fail_closed_without_extension_fallthrough(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            lot_id = _seed_credits(engine, clock, 10, expires_in_seconds=60)
            _start_session(client, device_id)

            # Tighten lot expiry to 0.5s after clock.current — unexpired (> now), yet < 1s lease.
            with immediate_transaction(engine) as tx:
                lot = tx.get(CreditLot, lot_id)
                assert lot is not None
                lot.expires_at = clock.current + timedelta(milliseconds=500)
                tx.flush()

            sub_res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            )
            assert sub_res.status_code == 409
            assert sub_res.json()["error"]["code"] == "INSUFFICIENT_CREDITS"

            # Advance to exact lot expiry (now == expires_at) -> rejected 409 with zero lease.
            # Because initial issuance returns 409, the transaction rolls back cleanly (no partial write).
            clock.advance(0.5)
            exact_res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            )
            assert exact_res.status_code == 409
            assert exact_res.json()["error"]["code"] == "INSUFFICIENT_CREDITS"
            with Session(engine) as s:
                assert len(s.execute(select(EntertainmentSessionLease)).scalars().all()) == 0
                lot_row = s.get(CreditLot, lot_id)
                assert lot_row is not None and lot_row.status == "active"

            # Add a second fresh lot: next committed issuance materializes the exact-expiry lot as expired.
            lot2_id = _seed_credits(engine, clock, 20, expires_in_seconds=60)
            ok_res = _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            )
            assert ok_res.status_code == 200, ok_res.text
            assert ok_res.json()["next_lease"]["authorized_seconds"] == 20
            with Session(engine) as s:
                lot1_after = s.get(CreditLot, lot_id)
                lot2_after = s.get(CreditLot, lot2_id)
                assert lot1_after is not None and lot1_after.status == "expired"
                assert lot2_after is not None and lot2_after.status == "active"


# ---------------------------------------------------------------------------
# PR #25 Review Finding 2 — Extension authorization release/revoke regressions
# ---------------------------------------------------------------------------

class TestExtensionAuthorizationLifecycleRegressions:
    @pytest.mark.parametrize("action", ["release", "revoke"])
    def test_extension_lease_blocks_release_or_revoke_until_settled_then_denies_renewal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, device_id)

            # Exhaust wallet via L1 (10s).
            l1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]
            clock.advance(10)
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200

            # Confirm 45s extension authorization and issue active extension lease L2 (30s).
            auth_id = _confirm_extension(engine, clock, sess["id"], 45)
            l2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]
            assert l2["entitlement_type"] == "extension"
            assert l2["authorized_seconds"] == 30

            # Under ADR-017 / debt_service contract, release/revoke is blocked while lease is active.
            with pytest.raises(Exception) as exc_active:
                with immediate_transaction(engine) as tx:
                    if action == "release":
                        debt_service.release_extension_authorization_in_tx(tx, authorization_id=auth_id)
                    else:
                        debt_service.revoke_extension_authorization_in_tx(
                            tx, authorization_id=auth_id, revocation_reason="Owner stopped"
                        )
            assert getattr(exc_active.value, "status_code", None) == 409
            assert getattr(exc_active.value, "code", None) == "LEASE_UNRECONCILED"

            # Mark L2 unsettled_missing: release/revoke & renewal remain blocked; ZERO debt created.
            with immediate_transaction(engine) as tx:
                wallet_service.mark_lease_unsettled_missing_in_tx(
                    tx, lease_id=l2["lease_id"], now_utc=clock.current
                )
            with pytest.raises(Exception) as exc_missing:
                with immediate_transaction(engine) as tx:
                    if action == "release":
                        debt_service.release_extension_authorization_in_tx(tx, authorization_id=auth_id)
                    else:
                        debt_service.revoke_extension_authorization_in_tx(
                            tx, authorization_id=auth_id, revocation_reason="Owner stopped"
                        )
            assert getattr(exc_missing.value, "code", None) == "LEASE_UNRECONCILED"

            blocked_renew = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert blocked_renew.status_code == 409
            assert blocked_renew.json()["error"]["code"] == "LEASE_UNRECONCILED"
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0

            # Submit valid report for L2 (18s used) -> debt strictly equals accepted 18s.
            clock.advance(18)
            rep_key = str(uuid4())
            rep_body = {
                "entertainment_session_id": sess["id"],
                "sequence_number": 2,
                "entitlement_type": "extension",
                "reported_active_seconds": 18,
            }
            rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock, json_body=rep_body, idempotency_key=rep_key,
            )
            assert rep.status_code == 200, rep.text
            assert rep.json()["settlement_outcome"] == "settled_debt"
            assert rep.json()["outstanding_debt_seconds"] == 18
            assert rep.json()["authorization_consumed_seconds"] == 18
            assert rep.json()["session_total_active_seconds"] == 28
            assert rep.json()["session_credits_deducted_seconds"] == 10

            # Duplicate settlement with same key MUST NOT double-count anything.
            dup_rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock, json_body=rep_body, idempotency_key=rep_key,
            )
            assert dup_rep.status_code == 200
            assert dup_rep.json()["replayed"] is True
            assert dup_rep.json()["session_total_active_seconds"] == 28
            assert dup_rep.json()["authorization_consumed_seconds"] == 18
            assert dup_rep.json()["outstanding_debt_seconds"] == 18

            # Release or revoke remaining 27s unused exposure via approved debt_service primitive.
            with immediate_transaction(engine) as tx:
                if action == "release":
                    auth_res = debt_service.release_extension_authorization_in_tx(tx, authorization_id=auth_id)
                    assert auth_res.status == "released"
                else:
                    auth_res = debt_service.revoke_extension_authorization_in_tx(
                        tx, authorization_id=auth_id, revocation_reason="Owner revoked unused time"
                    )
                    assert auth_res.status == "revoked"
                assert auth_res.released_seconds == 27
                assert auth_res.consumed_seconds == 18

            # Subsequent renewal MUST return 409 EXTENSION_NOT_AVAILABLE with zero new lease or debt.
            denied = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert denied.status_code == 409
            assert denied.json()["error"]["code"] == "EXTENSION_NOT_AVAILABLE"

            with Session(engine) as s:
                lots = s.execute(select(DebtLot)).scalars().all()
                assert len(lots) == 1
                assert lots[0].amount_seconds == 18
                leases = s.execute(select(EntertainmentSessionLease)).scalars().all()
                assert len(leases) == 2
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent is not None
                assert ent.total_active_seconds == 28
                assert ent.credits_deducted_seconds == 10

    @pytest.mark.parametrize("target_status", ["released", "revoked"])
    def test_report_against_non_active_extension_auth_fails_closed_without_debt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_status: str
    ) -> None:
        """Directly verifies debt_service fail-closed guard when auth is already non-active."""
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, device_id)

            l1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]
            clock.advance(10)
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200

            auth_id = _confirm_extension(engine, clock, sess["id"], 30)
            l2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]

            # Simulate out-of-band released/revoked authorization state (normally prevented by
            # release/revoke LEASE_UNRECONCILED check) to verify settlement fails closed.
            with immediate_transaction(engine) as tx:
                auth = tx.get(ExtensionAuthorization, auth_id)
                assert auth is not None
                auth.status = target_status
                auth.released_seconds = auth.approved_seconds - auth.consumed_seconds
                auth.released_at = clock.current
                auth.resolved_at = clock.current
                auth.revocation_reason = "Simulated revoke" if target_status == "revoked" else None
                tx.flush()

            rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 2,
                    "entitlement_type": "extension",
                    "reported_active_seconds": 15,
                },
                idempotency_key=str(uuid4()),
            )
            assert rep.status_code == 409
            assert rep.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Verify zero debt, zero report, zero counter increment, lease still active.
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 1
                lease2 = s.get(EntertainmentSessionLease, UUID(l2["lease_id"]))
                assert lease2 is not None and lease2.status == "active"
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert ent is not None and ent.total_active_seconds == 10

            # Renewal while lease remains unsettled fails with LEASE_UNRECONCILED; zero debt.
            r_unsettled = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert r_unsettled.status_code == 409
            assert r_unsettled.json()["error"]["code"] == "LEASE_UNRECONCILED"

            # Once L2 is administratively cancelled (e.g., waiver), renewal denies EXTENSION_NOT_AVAILABLE.
            with immediate_transaction(engine) as tx:
                lease2 = tx.get(EntertainmentSessionLease, UUID(l2["lease_id"]))
                assert lease2 is not None
                lease2.status = "cancelled"
                tx.flush()

            r_denied = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert r_denied.status_code == 409
            assert r_denied.json()["error"]["code"] == "EXTENSION_NOT_AVAILABLE"
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0

    def test_extension_zero_report_then_release_creates_zero_debt_and_denies_renewal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _root, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 5)
            sess = _start_session(client, device_id)

            # Drain wallet (5s).
            l1 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]
            clock.advance(5)
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 5,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200

            auth_id = _confirm_extension(engine, clock, sess["id"], 25)
            l2 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]

            # Settle L2 with 12s via sequential renewal -> L3 issued for remaining 13s.
            clock.advance(12)
            r3 = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l2["lease_id"],
                        "sequence_number": 2,
                        "entitlement_type": "extension",
                        "reported_active_seconds": 12,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert r3.status_code == 200
            l3 = r3.json()["next_lease"]
            assert l3["authorized_seconds"] == 13

            # Settle L3 with 0s (twice, same key) -> settled_zero, zero extra debt, no double count.
            zero_key = str(uuid4())
            zero_body = {
                "entertainment_session_id": sess["id"],
                "sequence_number": 3,
                "entitlement_type": "extension",
                "reported_active_seconds": 0,
            }
            z1 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l3['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock, json_body=zero_body, idempotency_key=zero_key,
            )
            assert z1.status_code == 200
            assert z1.json()["settlement_outcome"] == "settled_zero"
            assert z1.json()["debt_lot_id"] is None
            z2 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l3['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock, json_body=zero_body, idempotency_key=zero_key,
            )
            assert z2.status_code == 200 and z2.json()["replayed"] is True

            # Release remaining 13s exposure -> zero extra debt, renewal denied EXTENSION_NOT_AVAILABLE.
            with immediate_transaction(engine) as tx:
                rel = debt_service.release_extension_authorization_in_tx(tx, authorization_id=auth_id)
                assert rel.status == "released"
                assert rel.consumed_seconds == 12
                assert rel.released_seconds == 13

            denied = _agent_request(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=device_id, secret=secret, clock=clock, json_body={}, idempotency_key=str(uuid4()),
            )
            assert denied.status_code == 409
            assert denied.json()["error"]["code"] == "EXTENSION_NOT_AVAILABLE"
            with Session(engine) as s:
                lots = s.execute(select(DebtLot)).scalars().all()
                assert len(lots) == 1 and lots[0].amount_seconds == 12
