"""Focused Stage 3.3 PR G (T7) tests: owner recovery waiver, accounting, periodic reconciler, concurrency, and read-only startup integrity scan."""

from __future__ import annotations

import asyncio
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
)
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import build_engine, immediate_transaction
from app.main import create_app
from app.models.debt import DebtLot, ExtensionAuthorization
from app.models.enforcement import (
    EnforcementTargetSnapshot,
    LeaseRecoveryAudit,
    SessionCommand,
    SessionCommandEvent,
)
from app.models.entertainment import (
    EntertainmentLeaseReport,
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
)
from app.models.focus import FocusSession
from app.models.wallet import CreditLot, CreditLotReservation, WalletAllocation, WalletTransaction
from app.services import (
    command_service,
    debt_service,
    device_service,
    entertainment_service,
    lease_service,
    policy_service,
    recovery_service,
    target_service,
    wallet_service,
)
from app.services.recovery_service import EntertainmentRecoveryIntegrityError
from app.services.target_service import TargetInputSpec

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
) -> tuple[TestClient, _FakeClock, str]:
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

    db_path = tmp_path / "pr_g.db"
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
    return TestClient(app, base_url="http://127.0.0.1:8000"), clock, db_url


def _enroll_device(client: TestClient, clock: _FakeClock, name: str = "PC") -> tuple[str, bytes]:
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


def _seed_credits(
    engine, clock: _FakeClock, amount_seconds: int, *, expires_in_seconds: int | None = None
) -> UUID:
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


def _confirm_extension(engine, session_id: str, requested_seconds: int) -> UUID:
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


def _snapshot_all_tables(engine) -> dict[str, list[tuple]]:
    snap: dict[str, list[tuple]] = {}
    with engine.connect() as conn:
        tables = [
            r[0]
            for r in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version' ORDER BY name"
            ).fetchall()
        ]
        for table in tables:
            rows = conn.exec_driver_sql(f'SELECT * FROM "{table}"').fetchall()
            snap[table] = sorted(tuple(r) for r in rows)
    return snap


# ---------------------------------------------------------------------------
# A–E: Owner recovery waiver API, validation, D3, accounting, late report
# ---------------------------------------------------------------------------

class TestRecoveryWaiverAndAccounting:
    def test_waive_auth_validation_eligibility_and_command_contradiction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            waive_path = f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive"
            valid_body = {
                "lease_id": l1["lease_id"],
                "target_action": "pause",
                "confirm_unknown_usage": True,
                "review_note": "  Agent disappeared after crash.  ",
            }

            # Non-browser caller rejected even with allow_trusted_local_services=True.
            assert client.post(
                waive_path,
                headers={"Host": "127.0.0.1:8000", "Idempotency-Key": str(uuid4())},
                json=valid_body,
            ).status_code == 403
            # Agent HMAC credentials cannot authorize owner waiver.
            assert _agent_request(
                client, method="POST", path=waive_path,
                device_id=dev_id, secret=secret, clock=clock,
                json_body=valid_body, idempotency_key=str(uuid4()),
            ).status_code == 403
            # Missing CSRF header rejected.
            assert client.post(
                waive_path,
                headers={**BROWSER_GET_HEADERS, "Idempotency-Key": str(uuid4())},
                json=valid_body,
            ).status_code == 403
            # Missing Idempotency-Key -> 422.
            assert client.post(waive_path, headers=BROWSER_MUT_HEADERS, json=valid_body).status_code == 422
            # Missing confirmation / False -> 422.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={**valid_body, "confirm_unknown_usage": False},
            ).status_code == 422
            # Blank or oversized review_note -> 422.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={**valid_body, "review_note": "   "},
            ).status_code == 422
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={**valid_body, "review_note": "x" * 1001},
            ).status_code == 422
            # Missing target_action on command-less waiver -> 422 (D3).
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={k: v for k, v in valid_body.items() if k != "target_action"},
            ).status_code == 422
            # Invalid target_action -> 422.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={**valid_body, "target_action": "cancel"},
            ).status_code == 422

            # Active lease NOT yet past expiry + 10s grace -> 409 INVALID_STATE_TRANSITION.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=valid_body,
            ).status_code == 409

            # Advance past 30s expiry + 10s grace; create active Pause command.
            clock.advance(41)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]

            # Command-less waiver cannot bypass unresolved active command -> 409.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json=valid_body,
            ).status_code == 409

            # Contradicting target_action ('stop' vs active Pause command) -> 409.
            assert client.post(
                waive_path, headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={**valid_body, "command_id": cmd_id, "target_action": "stop"},
            ).status_code == 409

            # Valid command-bound Pause waiver succeeds; audit stores trimmed note & D3 fields.
            waive_key = str(uuid4())
            ok = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**valid_body, "command_id": cmd_id},
            )
            assert ok.status_code == 200, ok.text
            body = ok.json()
            assert body["action"] == "owner_waiver"
            assert body["target_action"] == "pause"
            assert body["command_status"] == "waived"
            assert body["final_lease_status"] == "cancelled"
            assert body["session_status"] == "paused"
            assert body["released_reservation_seconds"] == 30
            assert body["review_note"] == "Agent disappeared after crash."
            assert body["replayed"] is False

            # Same key + same payload replays from 7d cache with exact metrics; different payload -> 409.
            replay = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**valid_body, "command_id": cmd_id},
            )
            assert replay.status_code == 200
            assert replay.json()["replayed"] is True
            assert replay.json()["metrics_available"] is True
            assert replay.json()["released_reservation_seconds"] == 30
            conflict = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**valid_body, "command_id": cmd_id, "review_note": "Different note"},
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Late standalone report AND late completion both return 409 LEASE_ALREADY_RESOLVED.
            late_rep = _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            )
            assert late_rep.status_code == 409
            assert late_rep.json()["error"]["code"] == "LEASE_ALREADY_RESOLVED"

            late_comp = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": dev_id,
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
            assert late_comp.status_code == 409
            assert late_comp.json()["error"]["code"] == "LEASE_ALREADY_RESOLVED"

    def test_wallet_waiver_releases_reservations_materializes_expired_lots_no_report(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            lot_id = _seed_credits(engine, clock, 30, expires_in_seconds=35)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            # Advance past lease expiry + 10s grace AND past lot's 35s expiry.
            clock.advance(40)
            res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "lease_id": l1["lease_id"],
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Command-less stop waiver after laptop died.",
                },
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["command_id"] is None
            assert body["target_action"] == "stop"
            assert body["session_status"] == "completed"
            assert body["released_reservation_seconds"] == 30
            assert body["expired_lot_count"] == 1
            assert body["expired_lot_seconds"] == 30
            assert body["closed_segment_duration_seconds"] == 0

            with Session(engine) as s:
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0
                spends = s.execute(
                    select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")
                ).scalars().all()
                assert spends == []
                res_row = s.execute(select(CreditLotReservation)).scalar_one()
                assert res_row.status == "released"
                assert res_row.consumed_seconds == 0
                assert res_row.released_seconds == 30
                lot = s.get(CreditLot, lot_id)
                assert lot is not None and lot.status == "expired" and lot.remaining_seconds == 0
                audit = s.execute(select(LeaseRecoveryAudit)).scalar_one()
                assert audit.action == "owner_waiver"
                assert audit.target_action == "stop"
                assert audit.command_id is None
                # Only the expire allocation exists; zero spend allocations.
                expire_tx = s.execute(
                    select(WalletTransaction).where(WalletTransaction.transaction_type == "expire")
                ).scalar_one()
                allocs = s.execute(select(WalletAllocation)).scalars().all()
                assert len(allocs) == 1 and allocs[0].transaction_id == expire_tx.id

    @pytest.mark.parametrize("target_action", ["pause", "stop"])
    def test_extension_waiver_pause_preserves_stop_releases_zero_debt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_action: str
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(10)
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200

            auth_id = _confirm_extension(engine, sess["id"], 60)
            l2 = _issue_lease(client, dev_id, secret, clock)
            assert l2["entitlement_type"] == "extension"

            # Revoke device as compromised -> immediately eligible for owner waiver!
            clock.advance(2)
            assert client.post(
                f"/api/v1/devices/{dev_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            ).status_code == 200

            res = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "lease_id": l2["lease_id"],
                    "target_action": target_action,
                    "confirm_unknown_usage": True,
                    "review_note": f"Compromised device {target_action} waiver.",
                },
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["closed_segment_duration_seconds"] == 10  # Accepted wallet usage only!
            with Session(engine) as s:
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 1  # L1 only!
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None and auth.consumed_seconds == 0
                if target_action == "pause":
                    assert auth.status == "active"
                    assert body["released_extension_authorization_id"] is None
                else:
                    assert auth.status == "released"
                    assert auth.released_seconds == 60
                    assert body["released_extension_authorization_id"] == str(auth_id)

    def test_post_7d_cache_expiry_replay_returns_null_metrics_not_zeros(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 30, expires_in_seconds=35)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            clock.advance(40)
            waive_key = str(uuid4())
            waive_path = f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive"
            payload = {
                "lease_id": l1["lease_id"],
                "target_action": "stop",
                "confirm_unknown_usage": True,
                "review_note": "Permanent replay after 7d cache prune.",
            }
            fresh = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert fresh.status_code == 200, fresh.text
            fresh_body = fresh.json()
            assert fresh_body["replayed"] is False
            assert fresh_body["metrics_available"] is True
            assert fresh_body["released_reservation_seconds"] == 30
            assert fresh_body["expired_lot_count"] == 1
            assert fresh_body["expired_lot_seconds"] == 30
            assert fresh_body["closed_segment_duration_seconds"] == 0

            # Within 7-day cache window -> exact cached response preserved.
            cached_replay = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert cached_replay.status_code == 200
            cr_body = cached_replay.json()
            assert cr_body["replayed"] is True
            assert cr_body["metrics_available"] is True
            assert cr_body["released_reservation_seconds"] == 30
            assert cr_body["expired_lot_count"] == 1
            assert cr_body["expired_lot_seconds"] == 30

            # Simulate 7-day cache expiry/pruning by removing idempotency_records rows.
            with immediate_transaction(engine) as tx:
                tx.execute(text("DELETE FROM idempotency_records"))

            # Permanent replay after cache expiry: durable audit fields exact, transient
            # execution metrics MUST be explicit None (never fabricated 0).
            audit_replay = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert audit_replay.status_code == 200, audit_replay.text
            ar_body = audit_replay.json()
            assert ar_body["replayed"] is True
            assert ar_body["metrics_available"] is False
            assert ar_body["audit_id"] == fresh_body["audit_id"]
            assert ar_body["lease_id"] == fresh_body["lease_id"]
            assert ar_body["device_id"] == fresh_body["device_id"]
            assert ar_body["target_action"] == "stop"
            assert ar_body["final_lease_status"] == "cancelled"
            assert ar_body["session_status"] == "completed"
            assert ar_body["review_note"] == fresh_body["review_note"]
            assert ar_body["actor_reference"] == fresh_body["actor_reference"]
            assert ar_body["resolved_at"] == fresh_body["resolved_at"]
            for metric_key in (
                "released_reservation_seconds",
                "expired_lot_count",
                "expired_lot_seconds",
                "released_extension_authorization_id",
                "released_extension_seconds",
                "closed_segment_id",
                "closed_segment_duration_seconds",
            ):
                assert ar_body[metric_key] is None, f"{metric_key} must be None, got {ar_body[metric_key]!r}"

            # Conflicting payload with same key after cache expiry still returns 409.
            conflict = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**payload, "review_note": "Altered after cache expiry"},
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Command-less replay omitting target_action after cache expiry returns 422 (D3).
            missing_target = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={k: v for k, v in payload.items() if k != "target_action"},
            )
            assert missing_target.status_code == 422

    def test_command_bound_post_7d_replay_requires_exact_target_action(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            clock.advance(41)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]

            waive_key = str(uuid4())
            waive_path = f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive"
            payload = {
                "lease_id": l1["lease_id"],
                "command_id": cmd_id,
                "target_action": "pause",
                "confirm_unknown_usage": True,
                "review_note": "Command-bound pause waiver.",
            }
            fresh = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert fresh.status_code == 200, fresh.text
            assert fresh.json()["metrics_available"] is True

            # Prune 7-day idempotency cache.
            with immediate_transaction(engine) as tx:
                tx.execute(text("DELETE FROM idempotency_records"))

            # Exact command-bound replay succeeds with explicit null metrics.
            exact = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert exact.status_code == 200, exact.text
            assert exact.json()["replayed"] is True
            assert exact.json()["metrics_available"] is False
            assert exact.json()["released_reservation_seconds"] is None

            # Omitting target_action on command-bound permanent replay MUST fail with 409!
            omitted = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={k: v for k, v in payload.items() if k != "target_action"},
            )
            assert omitted.status_code == 409
            assert omitted.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Changing target_action on command-bound permanent replay MUST fail with 409!
            changed = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**payload, "target_action": "stop"},
            )
            assert changed.status_code == 409
            assert changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    @pytest.mark.parametrize("command_type", ["pause", "stop"])
    def test_zero_lease_command_waiver_audit_idempotency_and_no_accounting_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command_type: str
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 10)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(10)
            assert _agent_request(
                client,
                method="POST",
                path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200
            # Wallet is now zero and no unsettled lease exists; confirm an unused extension auth.
            auth_id = _confirm_extension(engine, sess["id"], 60)

            # Create zero-lease command (prior wallet lease is already settled; no extension lease issued).
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/{command_type}",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            waive_path = f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive"

            # Verify command is indeed zero-lease (lease_id IS NULL).
            with Session(engine) as s:
                cmd_row = s.get(SessionCommand, UUID(cmd_id))
                assert cmd_row is not None and cmd_row.lease_id is None
                leases_before = len(s.execute(select(EntertainmentSessionLease)).scalars().all())
                reports_before = len(s.execute(select(EntertainmentLeaseReport)).scalars().all())
                spends_before = len(
                    s.execute(
                        select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")
                    ).scalars().all()
                )

            # Missing both lease_id and command_id -> 422.
            assert client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "target_action": command_type,
                    "confirm_unknown_usage": True,
                    "review_note": "Missing identifiers.",
                },
            ).status_code == 422

            # Not yet eligible before ack deadline / recovery_required / revocation -> 409.
            assert client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "command_id": cmd_id,
                    "target_action": command_type,
                    "confirm_unknown_usage": True,
                    "review_note": "Too early.",
                },
            ).status_code == 409

            # Advance past 10s ack deadline -> reconciler moves command to recovery_required.
            clock.advance(11)
            tick = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert tick.pending_commands_moved == 1

            # Contradicting target_action -> 409.
            wrong_action = "stop" if command_type == "pause" else "pause"
            assert client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "command_id": cmd_id,
                    "target_action": wrong_action,
                    "confirm_unknown_usage": True,
                    "review_note": "Contradicts command.",
                },
            ).status_code == 409

            # Execute zero-lease command waiver.
            waive_key = str(uuid4())
            payload = {
                "command_id": cmd_id,
                "target_action": command_type,
                "confirm_unknown_usage": True,
                "review_note": f"Zero-lease {command_type} waiver.",
            }
            res = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["audit_id"] is None
            assert body["lease_id"] is None
            assert body["command_id"] == cmd_id
            assert body["command_status"] == "waived"
            assert body["target_action"] == command_type
            assert body["session_status"] == ("completed" if command_type == "stop" else "paused")
            assert body["replayed"] is False
            assert body["metrics_available"] is True
            # No lease exists on zero-lease command waiver -> lease metrics MUST be explicit None (not 0).
            for lease_key in (
                "audit_id",
                "lease_id",
                "entitlement_type",
                "previous_lease_status",
                "final_lease_status",
                "released_reservation_seconds",
                "expired_lot_count",
                "expired_lot_seconds",
            ):
                assert body[lease_key] is None, f"{lease_key} must be None on zero-lease waiver"

            # Verify zero new lease, zero LeaseRecoveryAudit, zero new report/spend/DebtLot.
            with Session(engine) as s:
                assert len(s.execute(select(EntertainmentSessionLease)).scalars().all()) == leases_before
                assert len(s.execute(select(LeaseRecoveryAudit)).scalars().all()) == 0
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == reports_before
                assert len(s.execute(select(DebtLot)).scalars().all()) == 0
                spends_after = len(
                    s.execute(
                        select(WalletTransaction).where(WalletTransaction.transaction_type == "spend")
                    ).scalars().all()
                )
                assert spends_after == spends_before
                auth = s.get(ExtensionAuthorization, auth_id)
                assert auth is not None and auth.consumed_seconds == 0
                if command_type == "pause":
                    assert auth.status == "active"
                else:
                    assert auth.status == "released" and auth.released_seconds == 60
                waived_events = s.execute(
                    select(SessionCommandEvent).where(
                        SessionCommandEvent.command_id == UUID(cmd_id),
                        SessionCommandEvent.event_type == "waived",
                    )
                ).scalars().all()
                assert len(waived_events) == 1
                assert waived_events[0].actor_class == "owner"
                assert waived_events[0].details["zero_lease"] is True
                assert waived_events[0].details["idempotency_key"] == waive_key

            # Post-7-day cache pruning permanent replay via session_command_events.
            with immediate_transaction(engine) as tx:
                tx.execute(text("DELETE FROM idempotency_records"))
            replay = client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["replayed"] is True
            assert replay.json()["metrics_available"] is False
            assert replay.json()["audit_id"] is None
            assert replay.json()["lease_id"] is None
            assert replay.json()["released_reservation_seconds"] is None

            # Omitted or changed target_action after cache pruning -> 409 conflict.
            assert client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={k: v for k, v in payload.items() if k != "target_action"},
            ).status_code == 409
            assert client.post(
                waive_path,
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json={**payload, "target_action": wrong_action},
            ).status_code == 409

            # Read-only startup integrity scan passes cleanly.
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)

    def test_permanent_cross_path_waiver_key_uniqueness_and_db_constraint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sqlalchemy.exc import IntegrityError
        from app.services import idempotency_service

        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)

            # Session 1: zero-lease Stop command waived with key_z.
            sess1 = _start_session(client, dev_id, "S1")
            cmd1 = client.post(
                f"/api/v1/entertainment-sessions/{sess1['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(11)
            key_z = str(uuid4())
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess1['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_z},
                json={
                    "command_id": cmd1,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Zero-lease stop waiver #1.",
                },
            ).status_code == 200

            # Real 7-day prune deletes recovery_waive cache row ONLY; permanent claim survives!
            with immediate_transaction(engine) as tx:
                idempotency_service.prune_expired_records(
                    tx, now_utc=clock.current + timedelta(days=8)
                )
            with Session(engine) as s:
                ops = s.execute(
                    text("SELECT operation FROM idempotency_records WHERE idempotency_key = :k"),
                    {"k": key_z},
                ).scalars().all()
                assert ops == [recovery_service.OP_RECOVERY_WAIVE_PERMANENT]

            # Session 2: zero-lease Stop command trying to reuse key_z -> 409 conflict!
            sess2 = _start_session(client, dev_id, "S2")
            cmd2 = client.post(
                f"/api/v1/entertainment-sessions/{sess2['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(11)
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess2['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_z},
                json={
                    "command_id": cmd2,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Attempt reuse on second zero-lease command.",
                },
            ).status_code == 409

            # Lease-backed waiver trying to reuse key_z -> 409 conflict!
            key_l = str(uuid4())
            # Finish sess2 with its own key first so sess3 can start.
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess2['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "command_id": cmd2,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Finish sess2 cleanly.",
                },
            ).status_code == 200
            sess3 = _start_session(client, dev_id, "S3")
            l3 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(41)
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess3['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_z},
                json={
                    "lease_id": l3["lease_id"],
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Cross-path reuse lease vs zero-lease.",
                },
            ).status_code == 409

            # Lease-backed waiver succeeds with key_l; prune 7d cache; reuse on zero-lease -> 409!
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess3['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_l},
                json={
                    "lease_id": l3["lease_id"],
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Lease-backed waiver with key_l.",
                },
            ).status_code == 200
            with immediate_transaction(engine) as tx:
                idempotency_service.prune_expired_records(
                    tx, now_utc=clock.current + timedelta(days=8)
                )
            sess4 = _start_session(client, dev_id, "S4")
            cmd4 = client.post(
                f"/api/v1/entertainment-sessions/{sess4['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(11)
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess4['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": key_l},
                json={
                    "command_id": cmd4,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Cross-path reuse zero-lease vs lease.",
                },
            ).status_code == 409

            # Direct DB insert of duplicate permanent claim violates uq_idempotency_op_key!
            with pytest.raises(IntegrityError):
                with immediate_transaction(engine) as tx:
                    recovery_service._store_permanent_waiver_key_claim(
                        tx,
                        idempotency_key=key_z,
                        request_hash="0" * 64,
                        claim_metadata={"path": "zero_lease"},
                        resolved_now=clock.current,
                    )

    @pytest.mark.parametrize(
        "bad_mutation",
        [
            "missing_target_action",
            "invalid_target_action",
            "mismatched_target_action",
            "missing_zero_lease_flag",
            "command_not_waived",
        ],
    )
    def test_build_replay_from_waived_event_fails_closed_on_corrupted_metadata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_mutation: str
    ) -> None:
        from app.core.exceptions import InternalError

        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, _secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(11)
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "command_id": cmd_id,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Valid zero-lease stop waiver.",
                },
            ).status_code == 200

            with immediate_transaction(engine) as tx:
                ev = tx.execute(
                    select(SessionCommandEvent).where(
                        SessionCommandEvent.command_id == UUID(cmd_id),
                        SessionCommandEvent.event_type == "waived",
                    )
                ).scalar_one()
                cmd = tx.get(SessionCommand, UUID(cmd_id))
                assert cmd is not None
                details = dict(ev.details)  # type: ignore[arg-type]
                if bad_mutation == "missing_target_action":
                    details.pop("target_action")
                    ev.details = details
                elif bad_mutation == "invalid_target_action":
                    details["target_action"] = "bogus"
                    ev.details = details
                elif bad_mutation == "mismatched_target_action":
                    details["target_action"] = "pause"  # cmd is 'stop'!
                    ev.details = details
                elif bad_mutation == "missing_zero_lease_flag":
                    details.pop("zero_lease")
                    ev.details = details
                elif bad_mutation == "command_not_waived":
                    cmd.status = "recovery_required"
                    cmd.resolved_at = None
                tx.flush()

                with pytest.raises(InternalError):
                    recovery_service._build_replay_from_waived_event(tx, ev)
                tx.rollback()

    @pytest.mark.parametrize(
        "linkage_corruption",
        [
            "lease_audit_key_mismatch",
            "lease_audit_session_mismatch",
            "zero_lease_event_wrong_type",
            "zero_lease_event_wrong_actor",
            "zero_lease_event_command_mismatch",
            "zero_lease_event_key_mismatch",
        ],
    )
    def test_permanent_claim_replay_fails_closed_on_linkage_mismatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linkage_corruption: str
    ) -> None:
        from app.core.exceptions import InternalError
        from app.models.wallet import IdempotencyRecord
        from app.services import idempotency_service

        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            waive_key = str(uuid4())

            if linkage_corruption.startswith("lease_"):
                l1 = _issue_lease(client, dev_id, secret, clock)
                clock.advance(41)
                payload = {
                    "lease_id": l1["lease_id"],
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Lease-backed claim test.",
                }
            else:
                cmd_id = client.post(
                    f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                ).json()["command_id"]
                clock.advance(11)
                payload = {
                    "command_id": cmd_id,
                    "target_action": "stop",
                    "confirm_unknown_usage": True,
                    "review_note": "Zero-lease claim test.",
                }

            ok = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": waive_key},
                json=payload,
            )
            assert ok.status_code == 200, ok.text

            # Prune 7d cache row so replay goes strictly through recovery_waive_permanent.
            with immediate_transaction(engine) as tx:
                idempotency_service.prune_expired_records(
                    tx, now_utc=clock.current + timedelta(days=8)
                )

            # Corrupt referenced linkage in place.
            with immediate_transaction(engine) as tx:
                claim = tx.execute(
                    select(IdempotencyRecord).where(
                        IdempotencyRecord.operation == recovery_service.OP_RECOVERY_WAIVE_PERMANENT,
                        IdempotencyRecord.idempotency_key == waive_key,
                    )
                ).scalar_one()
                meta = json.loads(claim.response_body)
                if linkage_corruption == "lease_audit_key_mismatch":
                    audit = tx.get(LeaseRecoveryAudit, UUID(meta["audit_id"]))
                    assert audit is not None
                    audit.idempotency_key = str(uuid4())
                elif linkage_corruption == "lease_audit_session_mismatch":
                    audit = tx.get(LeaseRecoveryAudit, UUID(meta["audit_id"]))
                    assert audit is not None
                    # Change audit.target_action to simulate mismatch against stored request hash.
                    audit.target_action = "pause"
                elif linkage_corruption == "zero_lease_event_wrong_type":
                    ev = tx.get(SessionCommandEvent, UUID(meta["event_id"]))
                    assert ev is not None
                    ev.event_type = "created"
                elif linkage_corruption == "zero_lease_event_wrong_actor":
                    ev = tx.get(SessionCommandEvent, UUID(meta["event_id"]))
                    assert ev is not None
                    ev.actor_class = "agent"
                elif linkage_corruption == "zero_lease_event_command_mismatch":
                    meta["command_id"] = str(uuid4())
                    claim.response_body = json.dumps(meta)
                elif linkage_corruption == "zero_lease_event_key_mismatch":
                    ev = tx.get(SessionCommandEvent, UUID(meta["event_id"]))
                    assert ev is not None
                    d = dict(ev.details)  # type: ignore[arg-type]
                    d["idempotency_key"] = str(uuid4())
                    ev.details = d
                tx.flush()

            req = recovery_service.RecoveryWaiveRequest(**payload)
            with pytest.raises(InternalError):
                recovery_service.waive_lease_recovery(
                    engine,
                    session_id=sess["id"],
                    request=req,
                    idempotency_key=waive_key,
                    now_utc=clock.current + timedelta(days=8),
                )


# ---------------------------------------------------------------------------
# F–I: Periodic reconciler ticks, idempotency, late completion, concurrency
# ---------------------------------------------------------------------------

class TestPeriodicReconciler:
    def test_deadlines_expired_lease_idempotent_ticks_and_late_completion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            # Before deadlines -> no-op tick (wrote=False).
            t0 = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert t0.wrote is False

            # Create pending Pause command.
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]

            # Advance 11s -> pending command crosses 10s ack deadline -> recovery_required!
            clock.advance(11)
            t1 = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert t1.pending_commands_moved == 1
            assert t1.leases_marked_missing == 0  # Lease expires at 30+10=40s!

            # Repeated tick does NOT duplicate deadline_elapsed event.
            t1_repeat = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert t1_repeat.wrote is False

            # Advance another 30s (total 41s) -> lease passes 30+10=40s grace -> unsettled_missing!
            clock.advance(30)
            t2 = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert t2.leases_marked_missing == 1

            # Verify reconciler did NOT settle, cancel, create report, or finalize session!
            with Session(engine) as s:
                lease = s.get(EntertainmentSessionLease, UUID(l1["lease_id"]))
                cmd = s.get(SessionCommand, UUID(cmd_id))
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert lease is not None and lease.status == "unsettled_missing"
                assert cmd is not None and cmd.status == "recovery_required"
                assert ent is not None and ent.status == "active"
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0
                events = s.execute(
                    select(SessionCommandEvent).where(SessionCommandEvent.command_id == UUID(cmd_id))
                ).scalars().all()
                assert [e.event_type for e in events] == ["created", "deadline_elapsed"]

            # Valid late agent completion on recovery_required command + unsettled_missing lease STILL succeeds!
            late_ok = _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd_id}/complete",
                device_id=dev_id, secret=secret, clock=clock,
                json_body={
                    "command_id": cmd_id,
                    "device_id": dev_id,
                    "enforcement_stopped": True,
                    "final_report": {
                        "lease_id": l1["lease_id"],
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 14,
                    },
                },
                idempotency_key=str(uuid4()),
            )
            assert late_ok.status_code == 200, late_ok.text
            assert late_ok.json()["session_status"] == "paused"

            # Now test acknowledged command crossing 30s completion deadline!
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/resume",
                headers=BROWSER_MUT_HEADERS, json={},
            ).status_code == 200
            cmd2 = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/stop",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            assert _agent_request(
                client, method="POST", path=f"/api/v1/agent/commands/{cmd2}/ack",
                device_id=dev_id, secret=secret, clock=clock, json_body={},
            ).status_code == 200

            clock.advance(29)
            assert recovery_service.run_reconciler_tick(engine, now_utc=clock.current).wrote is False
            clock.advance(2)
            t3 = recovery_service.run_reconciler_tick(engine, now_utc=clock.current)
            assert t3.acknowledged_commands_moved == 1

    def test_concurrent_waivers_and_concurrent_reconciler_ticks_serialize_safely(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(45)

            # 4 concurrent reconciler ticks -> EXACTLY 1 marks lease unsettled_missing.
            b1 = Barrier(4)

            def _tick_worker() -> int:
                b1.wait()
                return recovery_service.run_reconciler_tick(
                    engine, now_utc=clock.current
                ).leases_marked_missing

            with ThreadPoolExecutor(max_workers=4) as pool:
                moved = list(pool.map(lambda _: _tick_worker(), range(4)))
            assert sum(moved) == 1

            # 4 concurrent identical waiver calls -> EXACTLY 1 audit row, 3 replays.
            shared_key = str(uuid4())
            b2 = Barrier(4)
            req = recovery_service.RecoveryWaiveRequest(
                lease_id=UUID(l1["lease_id"]),
                target_action="stop",
                confirm_unknown_usage=True,
                review_note="Concurrent identical waiver.",
            )

            def _waive_worker() -> bool:
                b2.wait()
                return recovery_service.waive_lease_recovery(
                    engine,
                    session_id=sess["id"],
                    request=req,
                    idempotency_key=shared_key,
                    now_utc=clock.current,
                ).replayed

            with ThreadPoolExecutor(max_workers=4) as pool:
                replays = list(pool.map(lambda _: _waive_worker(), range(4)))
            assert replays.count(False) == 1
            assert replays.count(True) == 3
            with Session(engine) as s:
                assert len(s.execute(select(LeaseRecoveryAudit)).scalars().all()) == 1

    def test_bounded_batch_and_waiver_vs_completion_race(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock, "PC-0")
            _seed_credits(engine, clock, 180)
            # Test bounded limit=1 parameter caps each category independently.
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(45)

            # Verify batch_size=0 returns no work without mutating anything.
            zero_tick = recovery_service.run_reconciler_tick(
                engine, now_utc=clock.current, batch_size=0
            )
            assert zero_tick.wrote is False

            # Move command to recovery_required and lease to unsettled_missing first.
            t = recovery_service.run_reconciler_tick(engine, now_utc=clock.current, batch_size=1)
            assert t.pending_commands_moved == 1
            assert t.leases_marked_missing == 1

            # Race owner waiver vs late agent completion: EXACTLY ONE valid winner!
            barrier = Barrier(2)
            req = recovery_service.RecoveryWaiveRequest(
                lease_id=UUID(l1["lease_id"]),
                command_id=UUID(cmd_id),
                target_action="pause",
                confirm_unknown_usage=True,
                review_note="Race waiver vs completion.",
            )

            def _do_waive() -> str:
                barrier.wait()
                try:
                    recovery_service.waive_lease_recovery(
                        engine,
                        session_id=sess["id"],
                        request=req,
                        idempotency_key=str(uuid4()),
                        now_utc=clock.current,
                    )
                    return "waived"
                except Exception:
                    return "conflict"

            def _do_complete() -> str:
                barrier.wait()
                res = _agent_request(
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
                            "lease_id": l1["lease_id"],
                            "entertainment_session_id": sess["id"],
                            "sequence_number": 1,
                            "entitlement_type": "wallet",
                            "reported_active_seconds": 10,
                        },
                    },
                    idempotency_key=str(uuid4()),
                )
                return "completed" if res.status_code == 200 else "conflict"

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_do_waive)
                f2 = pool.submit(_do_complete)
                outcomes = {f1.result(), f2.result()}

            assert len(outcomes) == 2
            assert "conflict" in outcomes
            winner = (outcomes - {"conflict"}).pop()
            assert winner in {"waived", "completed"}
            with Session(engine) as s:
                cmd = s.get(SessionCommand, UUID(cmd_id))
                lease = s.get(EntertainmentSessionLease, UUID(l1["lease_id"]))
                ent = s.get(EntertainmentSession, UUID(sess["id"]))
                assert cmd is not None and cmd.status == winner
                assert ent is not None and ent.status == "paused"
                if winner == "waived":
                    assert lease is not None and lease.status == "cancelled"
                    assert len(s.execute(select(LeaseRecoveryAudit)).scalars().all()) == 1
                    assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 0
                else:
                    assert lease is not None and lease.status == "settled"
                    assert len(s.execute(select(LeaseRecoveryAudit)).scalars().all()) == 0
                    assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 1

    def test_reconciler_deadline_vs_ack_and_expiry_vs_late_report_races(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

            # 1) Race lease expiry reconciler vs late valid standalone report.
            clock.advance(41)
            b1 = Barrier(2)

            def _expire_tick() -> int:
                b1.wait()
                return recovery_service.run_reconciler_tick(
                    engine, now_utc=clock.current
                ).leases_marked_missing

            def _late_report() -> int:
                b1.wait()
                return _agent_request(
                    client,
                    method="POST",
                    path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                    device_id=dev_id,
                    secret=secret,
                    clock=clock,
                    json_body={
                        "entertainment_session_id": sess["id"],
                        "sequence_number": 1,
                        "entitlement_type": "wallet",
                        "reported_active_seconds": 12,
                    },
                    idempotency_key=str(uuid4()),
                ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_tick = pool.submit(_expire_tick)
                f_rep = pool.submit(_late_report)
                moved = f_tick.result()
                rep_status = f_rep.result()

            assert rep_status == 200  # Late valid report succeeds regardless of order!
            assert moved in (0, 1)
            with Session(engine) as s:
                lease = s.get(EntertainmentSessionLease, UUID(l1["lease_id"]))
                assert lease is not None and lease.status == "settled"
                assert len(s.execute(select(EntertainmentLeaseReport)).scalars().all()) == 1

            # 2) Race pending deadline reconciler vs agent ack.
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            clock.advance(11)
            b2 = Barrier(2)

            def _deadline_tick() -> int:
                b2.wait()
                return recovery_service.run_reconciler_tick(
                    engine, now_utc=clock.current
                ).pending_commands_moved

            def _ack() -> int:
                b2.wait()
                return _agent_request(
                    client,
                    method="POST",
                    path=f"/api/v1/agent/commands/{cmd_id}/ack",
                    device_id=dev_id,
                    secret=secret,
                    clock=clock,
                    json_body={},
                ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_tick2 = pool.submit(_deadline_tick)
                f_ack = pool.submit(_ack)
                deadline_moved = f_tick2.result()
                ack_status = f_ack.result()

            # Exactly one transition wins: either ack (200, moved=0) or deadline (409, moved=1).
            assert (deadline_moved, ack_status) in ((0, 200), (1, 409))
            with Session(engine) as s:
                cmd = s.get(SessionCommand, UUID(cmd_id))
                assert cmd is not None
                assert cmd.status == ("acknowledged" if ack_status == 200 else "recovery_required")

    def test_lifespan_reconciler_starts_and_shuts_down_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            task = client.app.state.reconciler_task  # type: ignore[attr-defined]
            assert task is not None
            assert not task.done()
        assert task.done()
        assert client.app.state.reconciler_task is None  # type: ignore[attr-defined]
        assert client.app.state.db_engine is None  # type: ignore[attr-defined]

    def test_lifespan_startup_failure_prevents_reconciler_start_and_disposes_engine(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, db_url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev_id, _secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            _start_session(client, dev_id)

        raw_eng = build_engine(db_url)
        try:
            with raw_eng.begin() as conn:
                conn.exec_driver_sql("PRAGMA foreign_keys = OFF")
                conn.exec_driver_sql("UPDATE entertainment_sessions SET device_id = NULL")
        finally:
            raw_eng.dispose()

        app2 = create_app(client.app.state.settings)  # type: ignore[attr-defined]
        with pytest.raises(EntertainmentRecoveryIntegrityError):
            with TestClient(app2, base_url="http://127.0.0.1:8000"):
                pass
        assert app2.state.reconciler_task is None
        assert app2.state.db_engine is None


# ---------------------------------------------------------------------------
# J: Strictly read-only startup integrity scan (all invariants + read-only proof)
# ---------------------------------------------------------------------------

class TestStartupIntegrityScan:
    def test_scan_passes_with_revoked_bound_device_and_is_strictly_read_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 60)
            _start_session(client, dev_id)
            _issue_lease(client, dev_id, secret, clock)
            assert client.post(
                f"/api/v1/devices/{dev_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            ).status_code == 200

            before = _snapshot_all_tables(engine)
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)
            assert _snapshot_all_tables(engine) == before

    def test_scan_passes_for_valid_pause_waiver_audit_even_after_later_resume(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, _url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(41)
            cmd_id = client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/pause",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
            ).json()["command_id"]
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/recovery/waive",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={
                    "lease_id": l1["lease_id"],
                    "command_id": cmd_id,
                    "target_action": "pause",
                    "confirm_unknown_usage": True,
                    "review_note": "Valid pause waiver before later resume.",
                },
            ).status_code == 200
            # Scan passes while paused.
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)
            # Resume session normally -> historical pause waiver audit MUST still pass startup scan.
            assert client.post(
                f"/api/v1/entertainment-sessions/{sess['id']}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={},
            ).status_code == 200
            before = _snapshot_all_tables(engine)
            recovery_service.run_startup_entertainment_integrity_scan(engine, crypto_context=ctx)
            assert _snapshot_all_tables(engine) == before

    def test_scan_allows_retired_signing_key_on_settled_historical_lease_but_rejects_on_outstanding(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, clock, db_url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            _seed_credits(engine, clock, 120)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)
            clock.advance(10)
            assert _agent_request(
                client,
                method="POST",
                path=f"/api/v1/agent/leases/{l1['lease_id']}/report",
                device_id=dev_id,
                secret=secret,
                clock=clock,
                json_body={
                    "entertainment_session_id": sess["id"],
                    "sequence_number": 1,
                    "entitlement_type": "wallet",
                    "reported_active_seconds": 10,
                },
                idempotency_key=str(uuid4()),
            ).status_code == 200
            l2 = _issue_lease(client, dev_id, secret, clock)

        import sqlite3

        db_file = tmp_path / "pr_g.db"
        raw_conn = sqlite3.connect(str(db_file))
        try:
            with raw_conn:
                # Retired key on settled historical lease L1 -> MUST pass startup scan.
                raw_conn.execute(
                    "UPDATE entertainment_session_leases SET signing_key_id = 'retired-key-v0' WHERE id = ?",
                    (UUID(l1["lease_id"]).hex,),
                )
        finally:
            raw_conn.close()

        eng1 = build_engine(db_url)
        try:
            recovery_service.run_startup_entertainment_integrity_scan(eng1, crypto_context=ctx)
        finally:
            eng1.dispose()

        # Retired key on outstanding active lease L2 -> MUST fail closed.
        raw_conn2 = sqlite3.connect(str(db_file))
        try:
            with raw_conn2:
                raw_conn2.execute(
                    "UPDATE entertainment_session_leases SET signing_key_id = 'retired-key-v0' WHERE id = ?",
                    (UUID(l2["lease_id"]).hex,),
                )
        finally:
            raw_conn2.close()

        eng2 = build_engine(db_url)
        try:
            with pytest.raises(EntertainmentRecoveryIntegrityError):
                recovery_service.run_startup_entertainment_integrity_scan(eng2, crypto_context=ctx)
        finally:
            eng2.dispose()

    @pytest.mark.parametrize(
        "corruption",
        [
            "active_session_null_device",
            "command_session_null_device",
            "command_lease_null_device",
            "outstanding_lease_null_device",
            "outstanding_lease_null_target_snapshot_id",
            "outstanding_lease_null_target_snapshot_hash",
            "outstanding_lease_null_signing_key_id",
            "outstanding_lease_null_contract_version",
            "multiple_unresolved_commands",
            "multiple_unsettled_leases",
            "mismatched_command_device",
            "invalid_command_timestamps",
            "completed_command_unresolved_lease",
            "extension_auth_debt_mismatch",
            "completed_stop_active_extension",
            "missing_target_snapshot",
            "missing_signing_key",
            "missing_critical_index",
            "fk_integrity_violation",
            "audit_mismatched_device",
            "audit_mismatched_command_status",
            "audit_mismatched_command_lease",
            "audit_stop_non_completed_session",
            "audit_evidence_unresolved_final_status",
            "audit_evidence_settled_missing_report",
            "audit_evidence_non_completed_command",
            "audit_evidence_mismatched_target_action",
            "zero_lease_event_bound_lease",
            "zero_lease_event_bad_target_action",
            "zero_lease_event_missing_review_note",
            "zero_lease_event_missing_idempotency_key",
            "zero_lease_event_timestamp_mismatch",
            "zero_lease_event_duplicate_key",
            "zero_lease_event_collides_with_audit_key",
            "perm_claim_bad_json",
            "perm_claim_short_expiry",
            "perm_claim_missing_audit",
            "perm_claim_audit_key_mismatch",
            "perm_claim_event_wrong_type_or_actor",
            "perm_claim_event_key_mismatch",
            "perm_claim_event_command_mismatch",
            "perm_claim_malformed_hash",
            "perm_claim_short_hash",
            "perm_claim_malformed_key",
            "perm_claim_bad_status",
        ],
    )
    def test_scan_fails_closed_read_only_on_every_corruption(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corruption: str
    ) -> None:
        client, clock, db_url = _setup_env(tmp_path, monkeypatch)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            ctx = client.app.state.crypto_context  # type: ignore[attr-defined]
            dev_id, secret = _enroll_device(client, clock)
            other_id, _other_sec = _enroll_device(client, clock, "Other")
            target_service.replace_device_targets(
                engine,
                device_id=dev_id,
                targets=[TargetInputSpec("app.exe", "App", True, False)],
                now_utc=clock.current,
            )
            _seed_credits(engine, clock, 60)
            sess = _start_session(client, dev_id)
            l1 = _issue_lease(client, dev_id, secret, clock)

        # Apply corruption directly using a standalone sqlite3 connection (PRAGMA foreign_keys=OFF
        # is a no-op inside an open SQLite transaction, so set it outside the transaction).
        import sqlite3

        db_file = tmp_path / "pr_g.db"
        raw_conn = sqlite3.connect(str(db_file))
        try:
            raw_conn.execute("PRAGMA foreign_keys = OFF")
            with raw_conn:
                if corruption == "active_session_null_device":
                    raw_conn.execute("UPDATE entertainment_sessions SET device_id = NULL")
                elif corruption == "command_session_null_device":
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'pending', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat()),
                    )
                    raw_conn.execute("UPDATE entertainment_sessions SET device_id = NULL")
                elif corruption == "command_lease_null_device":
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'pending', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat()),
                    )
                    raw_conn.execute("UPDATE entertainment_session_leases SET device_id = NULL")
                elif corruption == "outstanding_lease_null_device":
                    raw_conn.execute("UPDATE entertainment_session_leases SET device_id = NULL")
                elif corruption == "outstanding_lease_null_target_snapshot_id":
                    raw_conn.execute("UPDATE entertainment_session_leases SET target_snapshot_id = NULL")
                elif corruption == "outstanding_lease_null_target_snapshot_hash":
                    raw_conn.execute("UPDATE entertainment_session_leases SET target_snapshot_hash = NULL")
                elif corruption == "outstanding_lease_null_signing_key_id":
                    raw_conn.execute("UPDATE entertainment_session_leases SET signing_key_id = NULL")
                elif corruption == "outstanding_lease_null_contract_version":
                    raw_conn.execute("UPDATE entertainment_session_leases SET contract_version = NULL")
                elif corruption == "multiple_unresolved_commands":
                    raw_conn.execute("DROP INDEX uq_session_commands_single_unresolved")
                    for seq in (1, 2):
                        raw_conn.execute(
                            "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                            "VALUES (?, ?, ?, ?, ?, 'pause', 'pending', ?, ?, ?)",
                            (uuid4().hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, seq, str(uuid4()), "a" * 64, clock.current.isoformat()),
                        )
                elif corruption == "multiple_unsettled_leases":
                    raw_conn.execute("DROP INDEX uq_entertainment_lease_single_unsettled")
                    raw_conn.execute(
                        "INSERT INTO entertainment_session_leases (id, device_id, entertainment_session_id, sequence_number, entitlement_type, authorized_seconds, status, issued_at, expires_at, created_at, updated_at) "
                        "VALUES (?, ?, ?, 2, 'wallet', 30, 'active', ?, ?, ?, ?)",
                        (uuid4().hex, UUID(dev_id).hex, UUID(sess["id"]).hex, clock.current.isoformat(), (clock.current + timedelta(seconds=30)).isoformat(), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "mismatched_command_device":
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'pending', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(other_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat()),
                    )
                elif corruption == "invalid_command_timestamps":
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at, acknowledged_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'acknowledged', ?, ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat(), clock.current.isoformat()),
                    )
                    raw_conn.execute("PRAGMA ignore_check_constraints = ON")
                    raw_conn.execute("UPDATE session_commands SET resolved_at = ?", (clock.current.isoformat(),))
                elif corruption == "completed_command_unresolved_lease":
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at, acknowledged_at, completed_at, resolved_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'completed', ?, ?, ?, ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat(), clock.current.isoformat(), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "extension_auth_debt_mismatch":
                    pol_id = raw_conn.execute("SELECT id FROM entertainment_policies LIMIT 1").fetchone()[0]
                    rpol_id = raw_conn.execute("SELECT id FROM reward_policies LIMIT 1").fetchone()[0]
                    req_id = uuid4().hex
                    raw_conn.execute(
                        "INSERT INTO entertainment_extension_requests (id, entertainment_session_id, policy_id, reward_policy_id, requested_seconds, quoted_outstanding_debt_seconds, quoted_productive_repayment_seconds, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, 60, 60, 30, ?, ?)",
                        (req_id, UUID(sess["id"]).hex, pol_id, rpol_id, clock.current.isoformat(), (clock.current + timedelta(minutes=5)).isoformat()),
                    )
                    raw_conn.execute(
                        "INSERT INTO extension_authorizations (id, request_id, entertainment_session_id, policy_id, approved_seconds, consumed_seconds, released_seconds, status, idempotency_key, confirmed_at, created_at) "
                        "VALUES (?, ?, ?, ?, 60, 15, 0, 'active', ?, ?, ?)",
                        (uuid4().hex, req_id, UUID(sess["id"]).hex, pol_id, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "completed_stop_active_extension":
                    raw_conn.execute("UPDATE entertainment_sessions SET status = 'completed', ended_at = ?", (clock.current.isoformat(),))
                    pol_id = raw_conn.execute("SELECT id FROM entertainment_policies LIMIT 1").fetchone()[0]
                    rpol_id = raw_conn.execute("SELECT id FROM reward_policies LIMIT 1").fetchone()[0]
                    req_id = uuid4().hex
                    raw_conn.execute(
                        "INSERT INTO entertainment_extension_requests (id, entertainment_session_id, policy_id, reward_policy_id, requested_seconds, quoted_outstanding_debt_seconds, quoted_productive_repayment_seconds, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, 60, 60, 30, ?, ?)",
                        (req_id, UUID(sess["id"]).hex, pol_id, rpol_id, clock.current.isoformat(), (clock.current + timedelta(minutes=5)).isoformat()),
                    )
                    raw_conn.execute(
                        "INSERT INTO extension_authorizations (id, request_id, entertainment_session_id, policy_id, approved_seconds, consumed_seconds, released_seconds, status, idempotency_key, confirmed_at, created_at) "
                        "VALUES (?, ?, ?, ?, 60, 0, 0, 'active', ?, ?, ?)",
                        (uuid4().hex, req_id, UUID(sess["id"]).hex, pol_id, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "missing_target_snapshot":
                    raw_conn.execute("DELETE FROM enforcement_target_snapshots")
                elif corruption == "missing_signing_key":
                    raw_conn.execute("UPDATE entertainment_session_leases SET signing_key_id = 'unknown-kid'")
                elif corruption == "missing_critical_index":
                    raw_conn.execute("DROP INDEX uq_session_commands_single_unresolved")
                elif corruption == "fk_integrity_violation":
                    raw_conn.execute("UPDATE entertainment_session_leases SET device_id = ?", (uuid4().hex,))
                elif corruption == "audit_mismatched_device":
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, NULL, 'owner_waiver', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Bad device ref', 'owner', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(other_id).hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_mismatched_command_status":
                    cmd_hex = uuid4().hex
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'pending', ?, ?, ?)",
                        (cmd_hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat()),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'owner_waiver', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Cmd still pending', 'owner', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, cmd_hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_mismatched_command_lease":
                    cmd_hex = uuid4().hex
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at, resolved_at) "
                        "VALUES (?, ?, ?, NULL, 1, 'pause', 'waived', ?, ?, ?, ?)",
                        (cmd_hex, UUID(sess["id"]).hex, UUID(dev_id).hex, str(uuid4()), "a" * 64, clock.current.isoformat(), clock.current.isoformat()),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'owner_waiver', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Cmd lease mismatch', 'owner', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, cmd_hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_stop_non_completed_session":
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, NULL, 'owner_waiver', 'stop', 'wallet', 'unsettled_missing', 'cancelled', 'Stop audit on active session', 'owner', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_evidence_unresolved_final_status":
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'unsettled_missing' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, NULL, 'evidence_reconciled', NULL, 'wallet', 'active', 'unsettled_missing', 'Still unresolved', 'reconciler', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_evidence_settled_missing_report":
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'settled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, NULL, 'evidence_reconciled', NULL, 'wallet', 'unsettled_missing', 'settled', 'Settled without report', 'reconciler', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_evidence_non_completed_command":
                    cmd_hex = uuid4().hex
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'pending', ?, ?, ?)",
                        (cmd_hex, UUID(sess["id"]).hex, UUID(dev_id).hex, UUID(l1["lease_id"]).hex, str(uuid4()), "a" * 64, clock.current.isoformat()),
                    )
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'evidence_reconciled', NULL, 'wallet', 'unsettled_missing', 'cancelled', 'Cmd still pending', 'reconciler', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, cmd_hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption == "audit_evidence_mismatched_target_action":
                    raw_conn.execute(
                        "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                        (UUID(l1["lease_id"]).hex,),
                    )
                    raw_conn.execute("PRAGMA ignore_check_constraints = ON")
                    raw_conn.execute(
                        "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                        "VALUES (?, ?, ?, ?, NULL, 'evidence_reconciled', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Non-null target_action', 'reconciler', ?, ?, ?)",
                        (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, str(uuid4()), clock.current.isoformat(), clock.current.isoformat()),
                    )
                elif corruption.startswith("zero_lease_event_"):
                    cmd_hex = uuid4().hex
                    shared_key = str(uuid4())
                    ev_ts = clock.current.isoformat()
                    cmd_lease_hex = UUID(l1["lease_id"]).hex if corruption == "zero_lease_event_bound_lease" else None
                    raw_conn.execute(
                        "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at, resolved_at) "
                        "VALUES (?, ?, ?, ?, 1, 'pause', 'waived', ?, ?, ?, ?)",
                        (cmd_hex, UUID(sess["id"]).hex, UUID(dev_id).hex, cmd_lease_hex, str(uuid4()), "a" * 64, clock.current.isoformat(), ev_ts),
                    )
                    details: dict[str, Any] = {
                        "zero_lease": True,
                        "target_action": "pause",
                        "idempotency_key": shared_key,
                        "review_note": "Valid zero-lease note",
                        "actor_reference": "owner",
                    }
                    occurred_at = ev_ts
                    if corruption == "zero_lease_event_bad_target_action":
                        details["target_action"] = "invalid"
                    elif corruption == "zero_lease_event_missing_review_note":
                        details["review_note"] = "   "
                    elif corruption == "zero_lease_event_missing_idempotency_key":
                        details.pop("idempotency_key")
                    elif corruption == "zero_lease_event_timestamp_mismatch":
                        occurred_at = (clock.current + timedelta(seconds=5)).isoformat()
                    raw_conn.execute(
                        "INSERT INTO session_command_events (id, command_id, event_sequence, event_type, occurred_at, actor_class, details) "
                        "VALUES (?, ?, 1, 'waived', ?, 'owner', ?)",
                        (uuid4().hex, cmd_hex, occurred_at, json.dumps(details)),
                    )
                    if corruption == "zero_lease_event_duplicate_key":
                        raw_conn.execute(
                            "INSERT INTO session_command_events (id, command_id, event_sequence, event_type, occurred_at, actor_class, details) "
                            "VALUES (?, ?, 2, 'waived', ?, 'owner', ?)",
                            (uuid4().hex, cmd_hex, ev_ts, json.dumps(details)),
                        )
                    elif corruption == "zero_lease_event_collides_with_audit_key":
                        raw_conn.execute(
                            "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                            (UUID(l1["lease_id"]).hex,),
                        )
                        raw_conn.execute(
                            "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                            "VALUES (?, ?, ?, ?, NULL, 'owner_waiver', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Key collision', 'owner', ?, ?, ?)",
                            (uuid4().hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, shared_key, ev_ts, ev_ts),
                        )
                elif corruption.startswith("perm_claim_"):
                    claim_key = str(uuid4())
                    claim_hash = "b" * 64
                    claim_status = 200
                    ev_ts = clock.current.isoformat()
                    perm_exp = recovery_service.PERMANENT_IDEMPOTENCY_EXPIRES_AT.isoformat()
                    claim_body = "{}"
                    if corruption == "perm_claim_bad_json":
                        claim_body = "{not-json"
                    elif corruption == "perm_claim_short_expiry":
                        perm_exp = (clock.current + timedelta(days=7)).isoformat()
                        claim_body = json.dumps({"path": "lease", "audit_id": str(uuid4())})
                    elif corruption == "perm_claim_missing_audit":
                        claim_body = json.dumps({"path": "lease", "audit_id": str(uuid4())})
                    elif corruption in (
                        "perm_claim_audit_key_mismatch",
                        "perm_claim_malformed_hash",
                        "perm_claim_short_hash",
                        "perm_claim_malformed_key",
                        "perm_claim_bad_status",
                    ):
                        audit_id = uuid4()
                        if corruption == "perm_claim_malformed_key":
                            # Use the exact same untrimmed key on BOTH audit and claim so ONLY
                            # the malformed-key format check fires (not claim↔audit key mismatch).
                            claim_key = f"  {claim_key}  "
                        audit_key = str(uuid4()) if corruption == "perm_claim_audit_key_mismatch" else claim_key
                        raw_conn.execute(
                            "UPDATE entertainment_session_leases SET status = 'cancelled' WHERE id = ?",
                            (UUID(l1["lease_id"]).hex,),
                        )
                        raw_conn.execute(
                            "INSERT INTO lease_recovery_audits (id, entertainment_session_id, lease_id, device_id, command_id, action, target_action, entitlement_type, previous_lease_status, final_lease_status, review_note, actor_reference, idempotency_key, resolved_at, created_at) "
                            "VALUES (?, ?, ?, ?, NULL, 'owner_waiver', 'pause', 'wallet', 'unsettled_missing', 'cancelled', 'Claim format test', 'owner', ?, ?, ?)",
                            (audit_id.hex, UUID(sess["id"]).hex, UUID(l1["lease_id"]).hex, UUID(dev_id).hex, audit_key, ev_ts, ev_ts),
                        )
                        claim_body = json.dumps({"path": "lease", "audit_id": str(audit_id)})
                        if corruption == "perm_claim_malformed_hash":
                            claim_hash = "B" * 64  # uppercase non-lowercase hex
                        elif corruption == "perm_claim_short_hash":
                            claim_hash = "b" * 32
                        elif corruption == "perm_claim_bad_status":
                            claim_status = 201
                    else:
                        cmd_id = uuid4()
                        ev_id = uuid4()
                        raw_conn.execute(
                            "INSERT INTO session_commands (id, entertainment_session_id, device_id, lease_id, sequence_number, command_type, status, idempotency_key, request_hash, created_at, resolved_at) "
                            "VALUES (?, ?, ?, NULL, 1, 'pause', 'waived', ?, ?, ?, ?)",
                            (cmd_id.hex, UUID(sess["id"]).hex, UUID(dev_id).hex, str(uuid4()), "a" * 64, ev_ts, ev_ts),
                        )
                        ev_type = "created" if corruption == "perm_claim_event_wrong_type_or_actor" else "waived"
                        ev_actor = "agent" if corruption == "perm_claim_event_wrong_type_or_actor" else "owner"
                        ev_key = str(uuid4()) if corruption == "perm_claim_event_key_mismatch" else claim_key
                        raw_conn.execute(
                            "INSERT INTO session_command_events (id, command_id, event_sequence, event_type, occurred_at, actor_class, details) "
                            "VALUES (?, ?, 1, ?, ?, ?, ?)",
                            (
                                ev_id.hex,
                                cmd_id.hex,
                                ev_type,
                                ev_ts,
                                ev_actor,
                                json.dumps(
                                    {
                                        "zero_lease": True,
                                        "target_action": "pause",
                                        "idempotency_key": ev_key,
                                        "review_note": "Note",
                                        "actor_reference": "owner",
                                    }
                                ),
                            ),
                        )
                        claim_cmd_str = str(uuid4()) if corruption == "perm_claim_event_command_mismatch" else str(cmd_id)
                        claim_body = json.dumps({"path": "zero_lease", "command_id": claim_cmd_str, "event_id": str(ev_id)})
                    raw_conn.execute(
                        "INSERT INTO idempotency_records (id, operation, idempotency_key, request_hash, response_status, response_body, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (uuid4().hex, recovery_service.OP_RECOVERY_WAIVE_PERMANENT, claim_key, claim_hash, claim_status, claim_body, ev_ts, perm_exp),
                    )
        finally:
            raw_conn.close()

        raw_eng = build_engine(db_url)
        try:
            before = _snapshot_all_tables(raw_eng)
            with pytest.raises(EntertainmentRecoveryIntegrityError) as exc_info:
                recovery_service.run_startup_entertainment_integrity_scan(raw_eng, crypto_context=ctx)
            if corruption == "perm_claim_malformed_key":
                msg = str(exc_info.value)
                assert "malformed idempotency_key" in msg
                assert "!= audit key" not in msg
            # Scan MUST be strictly read-only even on failure!
            assert _snapshot_all_tables(raw_eng) == before
        finally:
            raw_eng.dispose()
