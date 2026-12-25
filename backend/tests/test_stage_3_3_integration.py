"""Stage 3.3 PR H (T8) end-to-end cross-component integration & release-gate suite.

Exercises the complete merged Stage 3.3 backend (PRs #21–#27) across real HTTP
boundaries, Ed25519/RFC 8785 JCS/HMAC-SHA256 cryptography, SQLite WAL +
BEGIN IMMEDIATE transactions, local CLI enrollment/inspection, ADR-010 focus
exclusion, wallet FIFO/extension/debt accounting, durable Pause/Stop commands,
owner recovery waivers, permanent cross-path idempotency, bounded periodic
reconciler ticks, read-only startup integrity scans, and clean lifespan shutdown.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import secrets
from typing import Any
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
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
    verify_lease_payload,
    verify_signing_certificate,
)
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import build_engine, immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, ExtensionAuthorization
from app.models.enforcement import (
    DeviceCredentialAudit,
    EnforcementDevice,
    EnforcementTargetSnapshot,
    LeaseRecoveryAudit,
    SessionCommand,
    SessionCommandEvent,
)
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
)
from app.models.focus import FocusSession
from app.models.wallet import WalletTransaction
from app.services import (
    command_service,
    debt_service,
    device_service,
    entertainment_service,
    idempotency_service,
    lease_service,
    policy_service,
    recovery_service,
    wallet_service,
)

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
) -> tuple[TestClient, _FakeClock, Ed25519PrivateKey, str]:
    reset_enrollment_rate_limiters()
    clock = _FakeClock(utc_now().replace(microsecond=0))
    for mod in (
        recovery_service,
        command_service,
        entertainment_service,
        lease_service,
        wallet_service,
        debt_service,
        device_service,
    ):
        monkeypatch.setattr(mod, "utc_now", clock.now)

    db_path = tmp_path / "pr_h_integration.db"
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
        not_after=clock.current + timedelta(days=30),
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
        expires_at=clock.current + timedelta(days=30),
        revoked_kids=[],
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
    return TestClient(create_app(settings), base_url="http://127.0.0.1:8000"), clock, root_priv, db_url


def _agent_call(
    client: TestClient,
    *,
    method: str,
    path: str,
    device_id: str,
    secret: bytes,
    clock: _FakeClock,
    json_body: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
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
    if raw_body:
        headers["Content-Type"] = "application/json"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return client.request(method, path, content=raw_body if raw_body else None, headers=headers)


def _seed_credits(engine, clock: _FakeClock, amount_seconds: int) -> None:
    with immediate_transaction(engine) as tx:
        policy = policy_service.get_active_policy_or_error(tx)
        focus_id = uuid4()
        tx.add(
            FocusSession(
                id=focus_id,
                policy_id=policy.id,
                title="Seed Focus",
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
        wallet_service.earn_credits_in_tx(
            tx,
            focus_session_id=focus_id,
            policy_id=policy.id,
            requested_reward_seconds=amount_seconds,
            idempotency_key=str(uuid4()),
            now_utc=clock.current,
        )


def _assert_no_forbidden_keys(obj: Any, *, context: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in FORBIDDEN_SECRET_KEYS, f"Forbidden secret key {k!r} leaked in {context}"
            _assert_no_forbidden_keys(v, context=context)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_forbidden_keys(item, context=context)


def _verify_signed_lease_with_root(
    root_priv: Ed25519PrivateKey, lease_body: dict[str, Any], *, now_utc: datetime
) -> None:
    contract = lease_body["contract"]
    cert_bundle = contract["signing_certificate"]
    cert_obj = cert_bundle["certificate"]
    cert_sig = cert_bundle["root_signature"]
    # 1. Verify root signature over online signing certificate (Tymora-SigningCert-v1\n + JCS).
    online_pub = verify_signing_certificate(
        root_public_key=root_priv.public_key(),
        certificate=cert_obj,
        root_signature=cert_sig,
        now_utc=now_utc,
    )
    # 2. Verify online signing-key signature over RFC 8785 JCS lease payload (Tymora-Lease-v1\n).
    verify_lease_payload(
        public_key=online_pub,
        payload=contract["payload"],
        signature_b64=contract["signature"],
    )


class TestStage33EndToEndIntegration:
    def test_end_to_end_enroll_target_lease_pause_focus_resume_stop_and_integrity_scan(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        client, clock, root_priv, _db_url = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            _seed_credits(engine, clock, 120)

            # 1. Create one-time token (CLI service) -> redeem via HTTP (no HMAC, no Idempotency-Key).
            tok = device_service.create_enrollment_token(engine, created_by="owner", now_utc=clock.current)
            enroll = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok.enrollment_token, "display_name": "Main PC"},
            )
            assert enroll.status_code == 201, enroll.text
            dev_id = enroll.json()["device_id"]
            plaintext_secret = enroll.json()["hmac_secret"]
            secret = decode_device_secret(plaintext_secret)

            # Duplicate redemption rejected; secret never cached in idempotency_records.
            dup = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok.enrollment_token, "display_name": "Main PC"},
            )
            assert dup.status_code == 409
            with Session(engine) as s:
                assert s.execute(text("SELECT count(*) FROM idempotency_records")).scalar_one() == 0

            # 2. Configure targets via owner/browser PUT -> immutable snapshot v1.
            put_t = client.put(
                f"/api/v1/devices/{dev_id}/targets",
                headers=BROWSER_MUT_HEADERS,
                json={
                    "targets": [
                        {
                            "target_key": "steam.exe",
                            "display_name": "Steam",
                            "enabled": True,
                            "force_terminate": False,
                        }
                    ]
                },
            )
            assert put_t.status_code == 200, put_t.text
            target_hash = put_t.json()["target_hash"]
            assert put_t.json()["target_version"] == 1

            # 3. Start entertainment session bound to enrolled device.
            sess_res = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": dev_id, "activity_label": "Evening Gaming"},
            )
            assert sess_res.status_code == 201, sess_res.text
            sess_id = sess_res.json()["id"]

            # 4. Agent state returns matching target snapshot + KRL + zero secrets.
            state_res = _agent_call(
                client, method="GET", path="/api/v1/agent/state",
                device_id=dev_id, secret=secret, clock=clock,
            )
            assert state_res.status_code == 200, state_res.text
            assert state_res.json()["targets"]["target_hash"] == target_hash
            assert state_res.json()["key_revocation_list"]["revocation_list"]["revoked_kids"] == []
            _assert_no_forbidden_keys(state_res.json(), context="agent/state")

            # 5. Issue lease 1 and independently verify root cert + Ed25519 JCS lease signature.
            renew1 = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            )
            assert renew1.status_code == 200, renew1.text
            l1 = renew1.json()["next_lease"]
            assert l1["target_snapshot_hash"] == target_hash
            _verify_signed_lease_with_root(root_priv, l1, now_utc=clock.current)

            # 6. Owner Pause -> HTTP 202, session stays 'active', ADR-010 blocks starting focus!
            pause_res = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert pause_res.status_code == 202, pause_res.text
            cmd_pause = pause_res.json()["command_id"]
            assert pause_res.json()["session_status"] == "active"

            focus_blocked = client.post(
                "/api/v1/sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"title": "Blocked Focus", "category": "coding", "session_mode": "manual_online"},
            )
            assert focus_blocked.status_code == 409

            # 7. Agent polls, acknowledges, and atomically completes Pause (18s accepted).
            poll = _agent_call(
                client, method="GET", path="/api/v1/agent/commands/next",
                device_id=dev_id, secret=secret, clock=clock,
            )
            assert poll.status_code == 200 and poll.json()["command"]["command_id"] == cmd_pause
            assert _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_pause}/ack",
                device_id=dev_id, secret=secret, clock=clock, json_body={},
            ).status_code == 200

            clock.advance(18)
            comp_pause = _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_pause}/complete",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_pause,
                    "device_id": dev_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l1["lease_id"],
                        "entertainment_session_id": sess_id,
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 18,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert comp_pause.status_code == 200, comp_pause.text
            assert comp_pause.json()["session_status"] == "paused"

            # 8. Focus session is now unblocked (ADR-010) and completes cleanly earning credits.
            fs = client.post(
                "/api/v1/sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"title": "Quick Focus", "category": "coding", "session_mode": "manual_online"},
            )
            assert fs.status_code == 201, fs.text
            clock.advance(60)
            assert client.post(
                f"/api/v1/sessions/{fs.json()['id']}/complete",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).status_code == 200

            # 9. Resume entertainment -> issue lease 2 -> Stop -> atomic complete -> 'completed'.
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/resume",
                headers=BROWSER_MUT_HEADERS, json={},
            ).status_code == 200
            l2 = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            ).json()["next_lease"]
            cmd_stop = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(12)
            comp_stop = _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_stop}/complete",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_stop,
                    "device_id": dev_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l2["lease_id"],
                        "entertainment_session_id": sess_id,
                        "sequence_number": 2,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 12,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert comp_stop.status_code == 200 and comp_stop.json()["session_status"] == "completed"

            # 10. Accounting, read-only startup scan, and log secrecy checks.
            with Session(engine) as s:
                ent = s.get(EntertainmentSession, UUID(sess_id))
                assert ent is not None and ent.total_active_seconds == 30 and ent.credits_deducted_seconds == 30
                spends = s.execute(
                    select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")
                ).scalars().all()
                assert sum(tx.amount_seconds for tx in spends) == -30
                rec = wallet_service.reconcile_wallet_state(s, now_utc=clock.current)
                assert rec.active_reserved_seconds == 0
                assert rec.spendable_unexpired_seconds == rec.ledger_balance_seconds
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)

            joined_logs = "\n".join(r.getMessage() for r in caplog.records)
            assert tok.enrollment_token not in joined_logs
            assert plaintext_secret not in joined_logs

    def test_end_to_end_extension_supersession_reconciler_waiver_and_permanent_replay(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _root_priv, _db_url = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            _seed_credits(engine, clock, 20)
            tok = device_service.create_enrollment_token(engine, created_by="owner", now_utc=clock.current)
            enr_res = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok.enrollment_token, "display_name": "Desk PC"},
            )
            assert enr_res.status_code == 201, enr_res.text
            enr = enr_res.json()
            dev_id, secret = enr["device_id"], decode_device_secret(enr["hmac_secret"])
            sess_res = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": dev_id, "activity_label": "Ext Session"},
            )
            assert sess_res.status_code == 201, sess_res.text
            sess_id = sess_res.json()["id"]

            # Issue 20s wallet lease, settle 20s on renewal -> D2 cutoff INSUFFICIENT_CREDITS.
            renew1 = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            )
            assert renew1.status_code == 200, renew1.text
            l1 = renew1.json()["next_lease"]
            assert l1 is not None, renew1.text
            clock.advance(20)
            d2 = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "prior_report": {
                        "lease_id": l1["lease_id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 20,
                    }
                },
                idempotency_key=str(uuid4()),
            )
            assert d2.status_code == 200, d2.text
            assert d2.json()["next_lease"] is None
            assert d2.json()["cutoff_required"] is True
            assert d2.json()["denial_reason"] == "INSUFFICIENT_CREDITS"

            # Request & confirm 60s extension over HTTP -> issue extension lease 2.
            quote = client.post(
                "/api/v1/extension-requests",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"entertainment_session_id": sess_id, "requested_seconds": 60},
            )
            assert quote.status_code == 201, quote.text
            conf = client.post(
                f"/api/v1/extension-requests/{quote.json()['request_id']}/confirm",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={},
            )
            assert conf.status_code == 201, conf.text
            auth_id = UUID(conf.json()["authorization_id"])

            renew2 = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            )
            assert renew2.status_code == 200, renew2.text
            l2 = renew2.json()["next_lease"]
            assert l2 is not None, renew2.text
            assert l2["entitlement_type"] == "extension"

            # Owner Pause -> escalate to Stop (Pause superseded; Stop pending).
            pause_key = str(uuid4())
            pause_res = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert pause_res.status_code == 202, pause_res.text
            cmd_pause = pause_res.json()["command_id"]
            assert cmd_pause is not None, pause_res.text
            stop_res = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert stop_res.status_code == 202, stop_res.text
            cmd_stop = stop_res.json()["command_id"]
            assert cmd_stop is not None, stop_res.text
            replay_pause = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert replay_pause.status_code == 202, replay_pause.text
            assert replay_pause.json()["command_status"] == "superseded", replay_pause.text

            # Advance past lease expiry + 10s grace AND command ack deadline -> reconciler marks missing & recovery_required.
            clock.advance(41)
            tick = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert tick.pending_commands_moved == 1 and tick.leases_marked_missing == 1
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0
                assert s.get(SessionCommand, UUID(cmd_stop)).status == "recovery_required"  # type: ignore[union-attr]
                assert s.get(EntertainmentSessionLease, UUID(l2["lease_id"])).status == "unsettled_missing"  # type: ignore[union-attr]

            # Owner Stop waiver cancels lease, releases unused extension auth, ZERO DebtLot!
            waive_key = str(uuid4())
            waive_payload = {
                "lease_id": l2["lease_id"],
                "command_id": cmd_stop,
                "target_action": "stop",
                "confirm_unknown_usage": True,
                "review_note": "Agent lost during extension Stop.",
            }
            waive = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=waive_payload,
            )
            assert waive.status_code == 200, waive.text
            assert waive.json()["session_status"] == "completed"
            assert waive.json()["released_extension_seconds"] == 60
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None and auth.status == "released" and auth.consumed_seconds == 0

            # Late report and late completion both rejected with 409 LEASE_ALREADY_RESOLVED.
            assert _agent_call(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess_id,
                    "sequence_number": 2,
                    "entitlement_type": "extension",
                    "reported_active_seconds": 5,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 409
            assert _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_stop}/complete",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_stop,
                    "device_id": dev_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l2["lease_id"],
                        "entertainment_session_id": sess_id,
                        "sequence_number": 2,
                        "entitlement_type": "extension",
                        "reported_active_seconds": 5,
                    },
                },
                idempotency_key=str(uuid4()),
            ).status_code == 409

            # Real +8d cache prune -> permanent replay returns null transient metrics & metrics_available=False.
            with immediate_transaction(engine) as tx:
                idempotency_service.prune_expired_records(
                    tx, now_utc=clock.current + timedelta(days=8)
                )
            perm_replay = client.post(
                f"/api/v1/entertainment-sessions/{sess_id}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=waive_payload,
            )
            assert perm_replay.status_code == 200
            assert perm_replay.json()["replayed"] is True
            assert perm_replay.json()["metrics_available"] is False
            assert perm_replay.json()["released_extension_seconds"] is None
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)

    def test_end_to_end_decommission_vs_compromise_replacement_and_reconciler_shutdown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _root_priv, _db_url = _setup_app(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            reconciler_task = client.app.state.reconciler_task  # type: ignore[attr-defined]
            assert reconciler_task is not None and not reconciler_task.done()
            _seed_credits(engine, clock, 120)

            # Enroll device 1 and inspect token status (D7).
            tok1 = device_service.create_enrollment_token(engine, created_by="owner", now_utc=clock.current)
            enr1_res = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok1.enrollment_token, "display_name": "Old PC"},
            )
            assert enr1_res.status_code == 201, enr1_res.text
            enr1 = enr1_res.json()
            dev1, sec1 = enr1["device_id"], decode_device_secret(enr1["hmac_secret"])
            status1 = device_service.inspect_enrollment_token_status(
                engine, token_id=tok1.token_id, now_utc=clock.current
            )
            assert str(status1.redeemed_device_id) == dev1

            # Active session + lease + Stop command -> revoke as decommission.
            s1_res = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": dev1, "activity_label": "Decomm Session"},
            )
            assert s1_res.status_code == 201, s1_res.text
            s1 = s1_res.json()["id"]
            l1_res = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev1, secret=sec1, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            )
            assert l1_res.status_code == 200, l1_res.text
            l1 = l1_res.json()["next_lease"]
            assert l1 is not None, l1_res.text
            cmd1_res = client.post(
                f"/api/v1/entertainment-sessions/{s1}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert cmd1_res.status_code == 202, cmd1_res.text
            cmd1 = cmd1_res.json()["command_id"]
            rev1_res = client.post(
                f"/api/v1/devices/{dev1}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            )
            assert rev1_res.status_code == 200, rev1_res.text

            # Ordinary agent state/renew rejected; exact pre-revocation final completion + same-key retry allowed.
            state1_res = _agent_call(
                client, method="GET", path="/api/v1/agent/state",
                device_id=dev1, secret=sec1, clock=clock,
            )
            assert state1_res.status_code == 403, state1_res.text
            comp_key = str(uuid4())
            comp_body = {
                "command_id": cmd1,
                "device_id": dev1,
                "enforcement_stopped": True,
                "final_report": {
                    "lease_id": l1["lease_id"],
                    "entertainment_session_id": s1,
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 7,
                },
            }
            comp1_res = _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/complete",
                device_id=dev1, secret=sec1, clock=clock,
                json_body=comp_body, idempotency_key=comp_key,
            )
            assert comp1_res.status_code == 200, comp1_res.text
            comp1_retry = _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/complete",
                device_id=dev1, secret=sec1, clock=clock,
                json_body=comp_body, idempotency_key=comp_key,
            )
            assert comp1_retry.status_code == 200, comp1_retry.text

            # Re-enroll replacement device 2 preserving provenance (D4).
            tok2 = device_service.create_enrollment_token(
                engine, created_by="owner", replaces_device_id=dev1, now_utc=clock.current
            )
            enr2_res = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok2.enrollment_token, "display_name": "New PC"},
            )
            assert enr2_res.status_code == 201, enr2_res.text
            enr2 = enr2_res.json()
            dev2, sec2 = enr2["device_id"], decode_device_secret(enr2["hmac_secret"])
            assert dev2 != dev1 and enr2["replaced_device_id"] == dev1
            with Session(engine) as s:
                assert s.get(EnforcementDevice, UUID(dev1)).status == "revoked"  # type: ignore[union-attr]
                audits = s.execute(select(DeviceCredentialAudit)).scalars().all()
                assert any(a.device_id == UUID(dev2) and a.replaced_device_id == UUID(dev1) for a in audits)

            # Device 2 revoked as compromise -> even final completion hard-blocked -> owner waiver resolves.
            s2_res = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": dev2, "activity_label": "Compromise Session"},
            )
            assert s2_res.status_code == 201, s2_res.text
            s2 = s2_res.json()["id"]
            l2_res = _agent_call(
                client, method="POST", path="/api/v1/agent/leases/renew",
                device_id=dev2, secret=sec2, clock=clock,
                json_body={}, idempotency_key=str(uuid4()),
            )
            assert l2_res.status_code == 200, l2_res.text
            l2 = l2_res.json()["next_lease"]
            assert l2 is not None, l2_res.text
            cmd2_res = client.post(
                f"/api/v1/entertainment-sessions/{s2}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert cmd2_res.status_code == 202, cmd2_res.text
            cmd2 = cmd2_res.json()["command_id"]
            rev2_res = client.post(
                f"/api/v1/devices/{dev2}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            )
            assert rev2_res.status_code == 200, rev2_res.text
            comp2_res = _agent_call(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd2}/complete",
                device_id=dev2, secret=sec2, clock=clock,
                json_body={
                    "command_id": cmd2,
                    "device_id": dev2,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l2["lease_id"],
                        "entertainment_session_id": s2,
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 3,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert comp2_res.status_code == 403, comp2_res.text
            waive2_res = client.post(
                f"/api/v1/entertainment-sessions/{s2}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "lease_id": l2["lease_id"],
                    "command_id": cmd2,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Compromised replacement device waived.",
                },
            )
            assert waive2_res.status_code == 200, waive2_res.text

            # Multiple idle reconciler ticks are no-ops; read-only scan passes.
            assert recovery_service.run_reconciler_tick(engine, now_utc=clock.current).wrote is False
            assert recovery_service.run_reconciler_tick(engine, now_utc=clock.current).wrote is False
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)

        # Clean lifespan shutdown joins reconciler before engine disposal.
        assert reconciler_task.done()
        assert client.app.state.reconciler_task is None  # type: ignore[attr-defined]
        assert client.app.state.db_engine is None  # type: ignore[attr-defined]

    def test_stage_3_3_route_isolation_and_zero_secret_leakage_audit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _root_priv, _db_url = _setup_app(
            tmp_path, monkeypatch, allow_trusted_local_services=True
        )
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            _seed_credits(engine, clock, 60)
            tok = device_service.create_enrollment_token(engine, created_by="owner", now_utc=clock.current)
            enr_res = client.post(
                "/api/v1/agent/enrollments",
                json={"enrollment_token": tok.enrollment_token, "display_name": "Audit PC"},
            )
            assert enr_res.status_code == 201, enr_res.text
            enr = enr_res.json()
            dev_id, secret = enr["device_id"], decode_device_secret(enr["hmac_secret"])
            sess_res = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": dev_id, "activity_label": "Audit"},
            )
            assert sess_res.status_code == 201, sess_res.text
            sess_id = sess_res.json()["id"]
            dummy_id = str(uuid4())

            # All 12 strict Stage 3.3 owner operations (across 10 paths) reject non-browser & agent HMAC callers even with trusted-local-services=True.
            strict_owner_calls = [
                ("GET", "/api/v1/devices", None),
                ("POST", f"/api/v1/devices/{dev_id}/revoke", {"reason": "decommission"}),
                ("GET", f"/api/v1/devices/{dev_id}/targets", None),
                ("PUT", f"/api/v1/devices/{dev_id}/targets", {"targets": []}),
                ("GET", "/api/v1/entertainment-sessions", None),
                ("POST", "/api/v1/entertainment-sessions", {"device_id": dev_id}),
                ("GET", "/api/v1/entertainment-sessions/current", None),
                ("GET", f"/api/v1/entertainment-sessions/{sess_id}", None),
                ("POST", f"/api/v1/entertainment-sessions/{sess_id}/pause", {}),
                ("POST", f"/api/v1/entertainment-sessions/{sess_id}/resume", {}),
                ("POST", f"/api/v1/entertainment-sessions/{sess_id}/stop", {}),
                ("POST", f"/api/v1/entertainment-sessions/{sess_id}/recovery/waive", {}),
            ]
            for method, path, body in strict_owner_calls:
                non_browser = client.request(
                    method, path, headers={"Host": "127.0.0.1:8000"}, json=body
                )
                assert non_browser.status_code == 403, f"Expected 403 for non-browser {method} {path}, got {non_browser.status_code}"
                as_agent = _agent_call(
                    client, method=method, path=path,
                    device_id=dev_id, secret=secret, clock=clock, json_body=body,
                )
                assert as_agent.status_code == 403, f"Expected 403 for agent HMAC on owner {method} {path}, got {as_agent.status_code}"

            # ALL 6 HMAC agent endpoints reject browser CSRF-only callers without HMAC.
            hmac_agent_calls = [
                ("GET", "/api/v1/agent/state", None),
                ("GET", "/api/v1/agent/commands/next", None),
                ("POST", f"/api/v1/agent/commands/{dummy_id}/ack", {}),
                ("POST", f"/api/v1/agent/commands/{dummy_id}/complete", {}),
                ("POST", "/api/v1/agent/leases/renew", {}),
                ("POST", f"/api/v1/agent/leases/{dummy_id}/report", {}),
            ]
            for method, path, body in hmac_agent_calls:
                res = client.request(method, path, headers=BROWSER_MUT_HEADERS, json=body)
                assert res.status_code in (401, 403), f"Expected 401/403 for browser on agent {method} {path}, got {res.status_code}"

            # Verify the inspected FORBIDDEN_SECRET_KEYS are absent from the sampled owner-facing read responses
            # (does not claim exhaustive proof over untested endpoints or arbitrary response values).
            for path in (
                "/api/v1/devices",
                f"/api/v1/devices/{dev_id}/targets",
                "/api/v1/entertainment-sessions",
                "/api/v1/entertainment-sessions/current",
                f"/api/v1/entertainment-sessions/{sess_id}",
            ):
                r = client.get(path, headers=BROWSER_GET_HEADERS)
                assert r.status_code == 200, f"{path}: {r.text}"
                _assert_no_forbidden_keys(r.json(), context=path)
