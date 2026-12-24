"""Focused Stage 3.3 PR F (T6) tests: durable Pause/Stop commands, polling, ack, atomic completion, revocation, security, and concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
from app.core.time import utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, ExtensionAuthorization
from app.models.enforcement import SessionCommand, SessionCommandEvent
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
)
from app.models.focus import FocusSession
from app.models.wallet import WalletTransaction
from app.services import (
    command_service,
    debt_service,
    device_service,
    entertainment_service,
    lease_service,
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
) -> tuple[TestClient, _FakeClock]:
    reset_enrollment_rate_limiters()
    clock = _FakeClock(utc_now().replace(microsecond=0))
    for mod in (
        command_service,
        entertainment_service,
        lease_service,
        wallet_service,
        debt_service,
        device_service,
    ):
        monkeypatch.setattr(mod, "utc_now", clock.now)

    db_path = tmp_path / "pr_f.db"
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
    app = create_app(settings)
    return TestClient(app, base_url="http://127.0.0.1:8000"), clock


def _enroll_device(client: TestClient, clock: _FakeClock, name: str = "Laptop") -> tuple[str, bytes]:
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


def _build_hmac_headers(
    *,
    method: str,
    path: str,
    device_id: str,
    secret: bytes,
    clock: _FakeClock,
    raw_body: bytes,
    nonce: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, str]:
    ts = int(clock.current.timestamp())
    used_nonce = nonce or b64url_encode(secrets.token_bytes(16))
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=b"",
        timestamp=ts,
        nonce_b64=used_nonce,
        body=raw_body,
    )
    sig = compute_hmac_signature(secret=secret, message=msg)
    headers = {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": used_nonce,
        "X-Tymora-Signature": sig,
    }
    if raw_body:
        headers["Content-Type"] = "application/json"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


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
):
    raw_body = (
        json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        if json_body is not None
        else b""
    )
    headers = _build_hmac_headers(
        method=method,
        path=path,
        device_id=device_id,
        secret=secret,
        clock=clock,
        raw_body=raw_body,
        nonce=nonce,
        idempotency_key=idempotency_key,
    )
    return client.request(method, path, content=raw_body if raw_body else None, headers=headers)


def _seed_credits(engine, clock: _FakeClock, amount_seconds: int) -> None:
    with immediate_transaction(engine) as tx:
        policy = policy_service.get_active_policy_or_error(tx)
        focus_id = uuid4()
        tx.add(
            FocusSession(
                id=focus_id,
                policy_id=policy.id,
                title="Focus",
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


def _start_session(client: TestClient, device_id: str, label: str = "Game") -> dict[str, Any]:
    res = client.post(
        "/api/v1/entertainment-sessions",
        headers=BROWSER_MUT_HEADERS,
        json={"device_id": device_id, "activity_label": label},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _issue_lease(client: TestClient, device_id: str, secret: bytes, clock: _FakeClock) -> dict[str, Any]:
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
    return res.json()["next_lease"]


def _confirm_extension(engine, session_id: str, requested_seconds: int) -> tuple[UUID, UUID]:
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
        return quote.request_id, auth.authorization_id


# ---------------------------------------------------------------------------
# Owner command creation, idempotency, supersession, ADR-010, and paused Stop
# ---------------------------------------------------------------------------

class TestOwnerCommandsAndSupersession:
    def test_pause_idempotency_conflict_escalation_and_adr010(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)
            l1 = _issue_lease(client, device_id, secret, clock)

            # Non-browser caller rejected even with allow_trusted_local_services=True.
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={"Host": "127.0.0.1:8000", "Idempotency-Key": str(uuid4())},
            ).status_code == 403

            # Missing Idempotency-Key rejected.
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers=BROWSER_MUT_HEADERS,
            ).status_code == 422

            # Create durable pending Pause (HTTP 202, session stays 'active').
            pause_key = str(uuid4())
            p1 = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert p1.status_code == 202, p1.text
            pb = p1.json()
            assert pb["command_type"] == "pause"
            assert pb["command_status"] == "pending"
            assert pb["session_status"] == "active"
            assert pb["transition_pending"] is True
            assert pb["lease_id"] == l1["lease_id"]
            assert pb["replayed"] is False
            pause_cmd_id = pb["command_id"]

            # ADR-010: focus start MUST stay blocked while Pause is unresolved!
            focus_blocked = client.post(
                "/api/v1/sessions",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"title": "Blocked", "category": "study", "session_mode": "manual_online"},
            )
            assert focus_blocked.status_code == 409

            # Lease renewal MUST be blocked while Pause is unresolved!
            assert _agent_request(
                client,
                method="POST",
                path="/api/v1/agent/leases/renew",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={},
                idempotency_key=str(uuid4()),
            ).status_code == 409

            # Same key + same intent replays original command.
            p1_replay = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert p1_replay.status_code == 202
            assert p1_replay.json()["command_id"] == pause_cmd_id
            assert p1_replay.json()["replayed"] is True

            # Same key + conflicting intent (stop) -> 409 IDEMPOTENCY_KEY_CONFLICT.
            conflict = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Different key while unresolved (pause) -> 409 INVALID_STATE_TRANSITION with existing_command_id.
            diff_key = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert diff_key.status_code == 409
            assert diff_key.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
            assert diff_key.json()["error"]["details"]["existing_command_id"] == pause_cmd_id

            # Escalate Pause -> Stop with new key: old Pause becomes superseded, new Stop is pending!
            stop_key = str(uuid4())
            s1 = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": stop_key},
            )
            assert s1.status_code == 202, s1.text
            sb = s1.json()
            assert sb["command_type"] == "stop"
            assert sb["command_status"] == "pending"
            assert sb["session_status"] == "active"
            assert sb["lease_id"] == l1["lease_id"]
            assert sb["sequence_number"] == 2
            stop_cmd_id = sb["command_id"]

            # Replaying original Pause key returns command_status='superseded' and never recreates Pause!
            old_replay = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pause_key},
            )
            assert old_replay.status_code == 202
            assert old_replay.json()["command_id"] == pause_cmd_id
            assert old_replay.json()["command_status"] == "superseded"
            assert old_replay.json()["replayed"] is True

            # Stop CANNOT be superseded by Pause!
            cannot_downgrade = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert cannot_downgrade.status_code == 409
            assert cannot_downgrade.json()["error"]["details"]["existing_command_id"] == stop_cmd_id

            # Verify event history preserved on both commands.
            with Session(engine) as s:
                old_events = [
                    e.event_type
                    for e in s.execute(
                        select(SessionCommandEvent)
                        .where(SessionCommandEvent.command_id == UUID(pause_cmd_id))
                        .order_by(SessionCommandEvent.event_sequence.asc())
                    ).scalars().all()
                ]
                assert old_events == ["created", "superseded"]

                new_events = [
                    e.event_type
                    for e in s.execute(
                        select(SessionCommandEvent)
                        .where(SessionCommandEvent.command_id == UUID(stop_cmd_id))
                        .order_by(SessionCommandEvent.event_sequence.asc())
                    ).scalars().all()
                ]
                assert new_events == ["created"]

    def test_clean_already_paused_stop_returns_200_and_releases_extension(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, device_id)
            l1 = _issue_lease(client, device_id, secret, clock)

            # Pause and complete with full 10s wallet usage -> session paused, wallet == 0.
            p_res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            p_cmd = p_res.json()["command_id"]
            clock.advance(10)
            comp = _agent_request(
                client,
                method="POST",
                path=f"/api/v1/agent/commands/{p_cmd}/complete",
                device_id=device_id,
                secret=secret,
                clock=clock,
                json_body={
                    "command_id": p_cmd,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l1["lease_id"],
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 10,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert comp.status_code == 200, comp.text
            assert comp.json()["session_status"] == "paused"

            # Confirm extension while paused.
            _req_id, auth_id = _confirm_extension(engine, sess["id"], 60)

            # Clean already-paused Stop executes synchronously (HTTP 200, no synthetic command).
            stop_key = str(uuid4())
            s_res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": stop_key},
            )
            assert s_res.status_code == 200, s_res.text
            assert s_res.json()["command_id"] is None
            assert s_res.json()["session_status"] == "completed"
            assert s_res.json()["transition_pending"] is False

            # Same-key replay of clean paused Stop returns HTTP 200 with replayed=True.
            s_rep = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": stop_key},
            )
            assert s_rep.status_code == 200
            assert s_rep.json()["replayed"] is True

            with Session(engine) as s:
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None
                assert auth.status == "released"
                assert auth.released_seconds == 60
                # Still only the original Pause command row; NO synthetic Stop command!
                cmds = s.execute(select(SessionCommand)).scalars().all()
                assert len(cmds) == 1
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0


# ---------------------------------------------------------------------------
# Agent polling, acknowledgement, and completion + accounting
# ---------------------------------------------------------------------------

class TestAgentPollingAckAndCompletion:
    def test_polling_is_read_only_device_isolated_and_ack_is_idempotent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock, "PC1")
            other_id, other_secret = _enroll_device(client, clock, "PC2")
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)

            p_res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            cmd_id = p_res.json()["command_id"]

            # Missing HMAC on all agent command routes -> 401.
            assert client.get("/api/v1/agent/commands/next", headers={"Host": "127.0.0.1:8000"}).status_code == 401
            assert client.post(f"/api/v1/agent/commands/{cmd_id}/ack", headers=BROWSER_MUT_HEADERS).status_code == 401

            # Wrong device receives command=None and cannot ack.
            wrong_poll = _agent_request(
                client, method="GET", path="/api/v1/agent/commands/next",
                device_id=other_id, secret=other_secret, clock=clock,
            )
            assert wrong_poll.status_code == 200
            assert wrong_poll.json()["command"] is None
            wrong_ack = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/ack",
                device_id=other_id, secret=other_secret, clock=clock, json_body={},
            )
            assert wrong_ack.status_code == 403

            # At-least-once polling returns identical command without mutating state or events.
            for _ in range(3):
                poll = _agent_request(
                    client, method="GET", path="/api/v1/agent/commands/next",
                    device_id=device_id, secret=secret, clock=clock,
                )
                assert poll.status_code == 200
                assert poll.headers.get("cache-control") == "no-store"
                c = poll.json()["command"]
                assert c["command_id"] == cmd_id
                assert c["status"] == "pending"
                assert c["completion_deadline_at"] is None
                assert c["retry_backoff_seconds"] == [0.5, 1.0, 2.0, 4.0, 5.0]

            with Session(engine) as s:
                assert len(s.execute(select(SessionCommandEvent)).scalars().all()) == 1

            # Duplicate nonce replay rejected!
            reused_nonce = b64url_encode(secrets.token_bytes(16))
            assert _agent_request(
                client, method="GET", path="/api/v1/agent/commands/next",
                device_id=device_id, secret=secret, clock=clock, nonce=reused_nonce,
            ).status_code == 200
            assert _agent_request(
                client, method="GET", path="/api/v1/agent/commands/next",
                device_id=device_id, secret=secret, clock=clock, nonce=reused_nonce,
            ).status_code == 401

            # Acknowledge twice -> second is idempotent replay with no duplicate event.
            a1 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/ack",
                device_id=device_id, secret=secret, clock=clock, json_body={},
            )
            assert a1.status_code == 200 and a1.json()["replayed"] is False
            assert a1.json()["command_status"] == "acknowledged"
            a2 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/ack",
                device_id=device_id, secret=secret, clock=clock, json_body={},
            )
            assert a2.status_code == 200 and a2.json()["replayed"] is True

            # Complete zero-lease command (final_report: null).
            comp = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": None,
                },
                idempotency_key=str(uuid4()),
            )
            assert comp.status_code == 200, comp.text
            assert comp.json()["session_status"] == "paused"
            assert comp.json()["closed_segment_duration_seconds"] == 0
            assert comp.json()["settlement"] is None

            # Stale ack after completion -> 409 INVALID_STATE_TRANSITION.
            stale_ack = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/ack",
                device_id=device_id, secret=secret, clock=clock, json_body={},
            )
            assert stale_ack.status_code == 409

            with Session(engine) as s:
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0
                ev_types = [
                    e.event_type
                    for e in s.execute(
                        select(SessionCommandEvent)
                        .where(SessionCommandEvent.command_id == UUID(cmd_id))
                        .order_by(SessionCommandEvent.event_sequence.asc())
                    ).scalars().all()
                ]
                assert ev_types == ["created", "acknowledged", "completion_received"]

    def test_completion_wallet_zero_extension_pause_preserve_and_stop_release(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 30)
            sess = _start_session(client, device_id)

            # L1 wallet (30s). Request Pause and complete with 0s (implicit ack!).
            l1 = _issue_lease(client, device_id, secret, clock)
            p1 = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            c1 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{p1}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": p1,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l1["lease_id"],
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 0,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert c1.status_code == 200, c1.text
            assert c1.json()["settlement"]["settlement_outcome"] == "settled_zero"
            assert c1.json()["settlement"]["wallet_transaction_id"] is None
            assert c1.json()["closed_segment_duration_seconds"] == 0
            assert c1.json()["acknowledged_at"] is not None

            # Resume, consume full 30s wallet via L2 standalone report.
            res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={},
            )
            assert res.status_code == 200
            l2 = _issue_lease(client, device_id, secret, clock)
            clock.advance(30)
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l2['lease_id']}/report",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 2,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 30,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200

            # Confirm 60s extension, issue L3 (30s ext), Pause with 12s -> preserves remaining 48s auth!
            _req_id, auth_id = _confirm_extension(engine, sess["id"], 60)
            l3 = _issue_lease(client, device_id, secret, clock)
            p2 = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(12)
            c2 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{p2}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": p2,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l3["lease_id"],
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 3,
                        "entitlement_type": "extension",
                        "reported_active_seconds": 12,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert c2.status_code == 200, c2.text
            assert c2.json()["session_status"] == "paused"
            assert c2.json()["released_extension_authorization_id"] is None
            assert c2.json()["closed_segment_duration_seconds"] == 42  # 30 wallet + 12 ext!
            with Session(engine) as s:
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None and auth.status == "active" and auth.consumed_seconds == 12

            # Resume, issue L4 (30s ext), Stop with 5s -> releases remaining 43s auth!
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={},
            ).status_code == 200
            l4 = _issue_lease(client, device_id, secret, clock)
            s_cmd = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            # Confirm extension rejection while Stop command is unresolved.
            with pytest.raises(Exception) as ext_block:
                _confirm_extension(engine, sess["id"], 60)
            assert getattr(ext_block.value, "status_code", None) == 409

            clock.advance(5)
            stop_key = str(uuid4())
            stop_body = {
                "command_id": s_cmd,
                "device_id": device_id,
                "enforcement_stopped": True,
                "final_report": {
                    "lease_id": l4["lease_id"],
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 4,
                    "entitlement_type": "extension",
                    "reported_active_seconds": 5,
                },
            }
            c3 = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{s_cmd}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body=stop_body, idempotency_key=stop_key,
            )
            assert c3.status_code == 200, c3.text
            assert c3.json()["session_status"] == "completed"
            assert c3.json()["closed_segment_duration_seconds"] == 5
            assert c3.json()["released_extension_seconds"] == 43
            assert c3.json()["session_total_active_seconds"] == 47
            assert c3.json()["session_credits_deducted_seconds"] == 30

            # Duplicate completion replay returns replayed=True without double-settling!
            c3_rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{s_cmd}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body=stop_body, idempotency_key=stop_key,
            )
            assert c3_rep.status_code == 200 and c3_rep.json()["replayed"] is True

            # Conflicting completion with same key -> 409 IDEMPOTENCY_KEY_CONFLICT.
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{s_cmd}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={**stop_body, "final_report": {**stop_body["final_report"], "reported_active_seconds": 6}},
                idempotency_key=stop_key,
            ).status_code == 409

            with Session(engine) as s:
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None and auth.status == "released"
                assert auth.consumed_seconds == 17 and auth.released_seconds == 43
                assert sum(d.amount_seconds for d in s.execute(select(DebtLot)).scalars().all()) == 17
                # Only 1 earn + 1 wallet spend (L1 0s created none, L3/L4 ext created none).
                assert len(s.execute(select(WalletTransaction)).scalars().all()) == 2
                segs = s.execute(select(EntertainmentSessionSegment)).scalars().all()
                assert sum(seg.duration_seconds or 0 for seg in segs) == 47

    def test_completion_rollback_on_failure_and_binding_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            device_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, device_id)
            l1 = _issue_lease(client, device_id, secret, clock)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]

            # Wrong lease_id rejected with 409.
            wrong_lease = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": str(uuid4()),
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 5,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert wrong_lease.status_code == 409

            # Boolean reported_active_seconds rejected with 422.
            bool_secs = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": device_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l1["lease_id"],
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": True,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert bool_secs.status_code == 422

            # enforcement_stopped: false rejected with 422.
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=device_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": device_id,
                    "enforcement_stopped": False,
                    "final_report": None,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 422

            # Force failure AFTER lease settlement inside tx -> ENTIRE tx rolls back cleanly!
            def _boom(*args, **kwargs):
                raise RuntimeError("simulated post-settlement failure")

            monkeypatch.setattr(command_service, "_close_open_segments_with_accepted_usage", _boom)
            with pytest.raises(RuntimeError, match="simulated post-settlement failure"):
                command_service.complete_command(
                    engine,
                    device_id=device_id,
                    command_id=cmd_id,
                    request=command_service.AgentCommandCompleteRequest(
                        command_id=UUID(cmd_id),
                        device_id=UUID(device_id),
                        enforcement_stopped=True,
                        final_report={
                            "lease_id": l1["lease_id"],
                            "entertainment_session_id": sess["id"],
                            "sequence_number": 1,
                            "entitlement_type": "wallet",
                            "reported_active_seconds": 10,
                        },
                    ),
                    idempotency_key=str(uuid4()),
                    now_utc=clock.current,
                )

            with Session(engine) as s:
                lease_row = s.get(EntertainmentSessionLease, UUID(l1["lease_id"]))
                cmd_row = s.get(SessionCommand, UUID(cmd_id))
                ent_row = s.get(EntertainmentSession, UUID(sess["id"]))
                assert lease_row is not None and lease_row.status == "active"
                assert cmd_row is not None and cmd_row.status == "pending"
                assert ent_row is not None and ent_row.status == "active"
                assert ent_row.total_active_seconds == 0
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0


# ---------------------------------------------------------------------------
# Revocation (decommission vs compromise) & Concurrency
# ---------------------------------------------------------------------------

class TestRevocationAndConcurrency:
    def test_decommission_allows_exact_final_completion_and_compromise_hard_blocks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev1, sec1 = _enroll_device(client, clock, "DecommPC")
            _seed_credits(engine, clock, 60)
            s1 = _start_session(client, dev1)
            l1 = _issue_lease(client, dev1, sec1, clock)
            cmd1 = client.post(
                f"/api/v1/entertainment-sessions/{s1['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]

            # Revoke dev1 with reason='decommission'.
            clock.advance(5)
            assert client.post(
                f"/api/v1/devices/{dev1}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            ).status_code == 200

            # Decommissioned device cannot poll or ack.
            assert _agent_request(
                client, method="GET", path="/api/v1/agent/commands/next",
                device_id=dev1, secret=sec1, clock=clock,
            ).status_code == 403
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/ack",
                device_id=dev1, secret=sec1, clock=clock, json_body={},
            ).status_code == 403

            # Decommissioned device CAN complete its exact pre-revocation command + lease, and replay same key!
            final_key = str(uuid4())
            final_body = {
                "command_id": cmd1,
                "device_id": dev1,
                "enforcement_stopped": True,
                "final_report": {
                    "lease_id": l1["lease_id"],
                    "entertainment_session_id": s1["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 5,
                },
            }
            c_ok = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/complete",
                device_id=dev1, secret=sec1, clock=clock, json_body=final_body, idempotency_key=final_key,
            )
            assert c_ok.status_code == 200, c_ok.text
            assert c_ok.json()["session_status"] == "completed"

            c_replay = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/complete",
                device_id=dev1, secret=sec1, clock=clock, json_body=final_body, idempotency_key=final_key,
            )
            assert c_replay.status_code == 200 and c_replay.json()["replayed"] is True

            # Different key after completion -> 409.
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd1}/complete",
                device_id=dev1, secret=sec1, clock=clock, json_body=final_body, idempotency_key=str(uuid4()),
            ).status_code == 409

            # Now test COMPROMISE: hard-blocks even final command completion!
            dev2, sec2 = _enroll_device(client, clock, "CompromisedPC")
            s2 = _start_session(client, dev2)
            l2 = _issue_lease(client, dev2, sec2, clock)
            cmd2 = client.post(
                f"/api/v1/entertainment-sessions/{s2['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(2)
            assert client.post(
                f"/api/v1/devices/{dev2}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            ).status_code == 200

            blocked = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd2}/complete",
                device_id=dev2, secret=sec2, clock=clock,
                json_body={
                    "command_id": cmd2,
                    "device_id": dev2,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l2["lease_id"],
                        "entertainment_session_id": s2["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 2,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert blocked.status_code == 403
            assert blocked.json()["error"]["code"] == "DEVICE_REVOKED"

    def test_concurrent_commands_and_renewal_serialization(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            device_id, _secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)
            sess = _start_session(client, device_id)

            # 4 concurrent Pause requests with different keys -> EXACTLY 1 succeeds (202), 3 fail (409)!
            b1 = Barrier(4)

            def _pause_worker() -> int:
                b1.wait()
                try:
                    _resp, code = command_service.request_session_command(
                        engine,
                        session_id=sess["id"],
                        command_type="pause",
                        idempotency_key=str(uuid4()),
                        now_utc=clock.current,
                    )
                    return code
                except Exception as exc:
                    return getattr(exc, "status_code", 500)

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(lambda _: _pause_worker(), range(4)))
            assert sorted(codes) == [202, 409, 409, 409]

            # Complete the pending Pause so session is active again, then race Stop vs Lease Renew!
            with Session(engine) as s:
                cmd = s.execute(select(SessionCommand)).scalar_one()
                cmd_id = cmd.id
            command_service.complete_command(
                engine,
                device_id=device_id,
                command_id=cmd_id,
                request=command_service.AgentCommandCompleteRequest(
                    command_id=cmd_id,
                    device_id=UUID(device_id),
                    enforcement_stopped=True,
                    final_report=None,
                ),
                idempotency_key=str(uuid4()),
                now_utc=clock.current,
            )
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={},
            ).status_code == 200

            b2 = Barrier(2)

            def _stop_worker() -> tuple[str, int]:
                b2.wait()
                _resp, code = command_service.request_session_command(
                    engine,
                    session_id=sess["id"],
                    command_type="stop",
                    idempotency_key=str(uuid4()),
                    now_utc=clock.current,
                )
                return "stop", code

            def _renew_worker() -> tuple[str, int]:
                b2.wait()
                try:
                    lease_service.renew_lease(
                        engine,
                        crypto_context=ctx,
                        device_id=device_id,
                        request=lease_service.LeaseRenewRequest(),
                        idempotency_key=str(uuid4()),
                        now_utc=clock.current,
                    )
                    return "renew", 200
                except Exception as exc:
                    return "renew", getattr(exc, "status_code", 500)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_stop = pool.submit(_stop_worker)
                f_renew = pool.submit(_renew_worker)
                results = dict([f_stop.result(), f_renew.result()])

            assert results["stop"] == 202
            with Session(engine) as s:
                stop_cmd = s.execute(
                    select(SessionCommand).where(SessionCommand.command_type == "stop")
                ).scalar_one()
                leases = s.execute(select(EntertainmentSessionLease)).scalars().all()
                if results["renew"] == 200:
                    # Renew won the lock FIRST -> Stop MUST have bound that newly issued lease!
                    assert len(leases) == 1
                    assert stop_cmd.lease_id == leases[0].id
                else:
                    # Stop won the lock FIRST -> Renew MUST have been blocked (409), zero lease issued!
                    assert results["renew"] == 409
                    assert len(leases) == 0
                    assert stop_cmd.lease_id is None

    @pytest.mark.parametrize("revoke_reason", ["decommission", "compromise"])
    def test_owner_cannot_create_new_commands_for_revoked_device_but_replay_preserved(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revoke_reason: str
    ) -> None:
        client, clock = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock, f"Revoked-{revoke_reason}")
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            _issue_lease(client, dev_id, secret, clock)

            # Create ONE pre-revocation Pause command while device is still active.
            pre_pause_key = str(uuid4())
            pre_res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pre_pause_key},
            )
            assert pre_res.status_code == 202, pre_res.text
            pre_cmd_id = pre_res.json()["command_id"]

            # Revoke the device (decommission OR compromise).
            clock.advance(2)
            rev_res = client.post(
                f"/api/v1/devices/{dev_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": revoke_reason},
            )
            assert rev_res.status_code == 200, rev_res.text

            def _db_snapshot() -> tuple[list[tuple[str, str]], list[str], str]:
                with Session(engine) as s:
                    cmds = [
                        (str(c.id), c.status)
                        for c in s.execute(
                            select(SessionCommand).order_by(SessionCommand.sequence_number.asc())
                        ).scalars().all()
                    ]
                    events = [
                        e.event_type
                        for e in s.execute(
                            select(SessionCommandEvent).order_by(SessionCommandEvent.event_sequence.asc())
                        ).scalars().all()
                    ]
                    ent = s.get(EntertainmentSession, UUID(sess["id"]))
                    assert ent is not None
                    return cmds, events, ent.status

            before = _db_snapshot()

            # Valid same-key retry of the EXISTING pre-revocation command MUST still replay cleanly.
            replay = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": pre_pause_key},
            )
            assert replay.status_code == 202, replay.text
            assert replay.json()["command_id"] == pre_cmd_id
            assert replay.json()["command_status"] == "pending"
            assert replay.json()["replayed"] is True

            # NEW Pause command with distinct key MUST be rejected with 403 DEVICE_REVOKED.
            new_pause = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert new_pause.status_code == 403, new_pause.text
            assert new_pause.json()["error"]["code"] == "DEVICE_REVOKED"
            assert new_pause.json()["error"]["details"]["revoke_reason"] == revoke_reason

            # NEW Stop command (even attempting Pause-to-Stop supersession) MUST be rejected with 403 DEVICE_REVOKED.
            new_stop = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            )
            assert new_stop.status_code == 403, new_stop.text
            assert new_stop.json()["error"]["code"] == "DEVICE_REVOKED"
            assert new_stop.json()["error"]["details"]["revoke_reason"] == revoke_reason

            # Confirm ZERO unwanted DB mutations (existing command NOT superseded, no new command/event, session still active).
            assert _db_snapshot() == before

