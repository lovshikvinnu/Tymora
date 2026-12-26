"""Cross-implementation compatibility test: windows_agent Batch 05 (N+O) <-> real FastAPI backend.

Lives in backend/tests/ so windows_agent/ keeps zero imports from backend.app.
"""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import secrets
import sys
from uuid import uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

AGENT_ROOT = Path(__file__).resolve().parents[2] / "windows_agent"
if str(AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(AGENT_ROOT))

from app.api.v1.agent_enrollment import reset_enrollment_rate_limiters
from app.core.config import Settings
from app.core.crypto import create_key_revocation_list, create_signing_certificate
from app.core.time import utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.focus import FocusSession
from app.services import device_service, policy_service, wallet_service

from tymora_agent.accounting import (
    SharedEntertainmentClock,
    deliver_pending_reports,
    persist_lease_report,
    start_clock_from_reconciliation,
)
from tymora_agent.enforcement import parse_enforcement_preferences
from tymora_agent.monitoring.models import ActiveAppSnapshot
from tymora_agent.network import BackendHttpClient, RawHttpResponse, sign_request
from tymora_agent.reconciliation import reconcile_agent_state
from tymora_agent.security import CredentialStore, DpapiProtector, PinnedTrustAnchor
from tymora_agent.storage import AgentDatabase
from tymora_agent.storage.repository import get_outbox_report

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_WRITE_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    "X-Tymora-Request": "1",
}


class _StubDpapi:
    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        return b"S:" + bytes(b ^ 0x5A for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        return bytes(b ^ 0x5A for b in ciphertext[2:])


def _build_env(tmp_path: Path):
    reset_enrollment_rate_limiters()
    now = utc_now().replace(microsecond=0)
    db_path = tmp_path / "compat_no.db"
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
        not_before=now - timedelta(hours=1),
        not_after=now + timedelta(days=30),
    )
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(json.dumps({"certificate": cert, "root_signature": cert_sig}), encoding="utf-8")
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(days=30),
        revoked_kids=[],
    )
    rev_path = tmp_path / "revocation.json"
    rev_path.write_text(json.dumps({"revocation_list": rev_list, "root_signature": rev_sig}), encoding="utf-8")

    settings = Settings(
        _env_file=None,
        env="test",
        database_url=db_url,
        hmac_master_key_id="master-v1",
        hmac_master_key_file=str(hmac_path),
        signing_key_id="signing-v1",
        signing_private_key_file=str(sign_path),
        signing_certificate_file=str(cert_path),
        root_public_key_file=str(root_path),
        key_revocation_list_file=str(rev_path),
    )
    return TestClient(create_app(settings), base_url="http://127.0.0.1:8000"), root_priv.public_key().public_bytes_raw()


def test_end_to_end_clock_outbox_report_replay_and_preferences_against_real_backend(tmp_path: Path) -> None:
    api, root_pub_raw = _build_env(tmp_path)
    anchor = PinnedTrustAnchor.from_raw_bytes(root_pub_raw)

    with api:
        def _bridge(_base, method, raw_path_and_query, headers, body, _timeout, _max_bytes):
            resp = api.request(
                method,
                raw_path_and_query.decode("ascii"),
                headers=headers,
                content=body if body else None,
            )
            return RawHttpResponse(
                status_code=resp.status_code,
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=resp.content,
            )

        agent_dir = tmp_path / "win_agent"
        db = AgentDatabase(agent_dir / "agent.db", enforce_windows_acl=False)
        db.initialize()
        store = CredentialStore(agent_dir, protector=DpapiProtector(api=_StubDpapi()), enforce_windows_acl=False)
        http = BackendHttpClient("http://127.0.0.1:8000", transport=_bridge)

        # Enroll & fetch synchronized enforcement preferences from real backend.
        tok = device_service.create_enrollment_token(api.app.state.db_engine, created_by="owner")
        enrolled = http.redeem_enrollment(
            enrollment_token=tok.enrollment_token,
            display_name="Batch05 PC",
            credential_store=store,
        )
        cred = store.load_credential()
        prefs = parse_enforcement_preferences(http.get_enforcement_preferences(cred))
        assert prefs.exhaustion_mode == "close_and_lock"
        assert prefs.save_warning_seconds == 30 and prefs.close_wait_seconds == 30

        # Seed 600s wallet credit and start entertainment session.
        now_utc = utc_now().replace(microsecond=0)
        with immediate_transaction(api.app.state.db_engine) as tx:
            policy = policy_service.get_active_policy_or_error(tx)
            focus_id = uuid4()
            tx.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy.id,
                    title="Batch05 Seed",
                    category="coding",
                    session_mode="manual_online",
                    status="completed",
                    started_at=now_utc - timedelta(minutes=30),
                    ended_at=now_utc,
                    total_active_seconds=1800,
                    reward_seconds_granted=600,
                    created_at=now_utc,
                    updated_at=now_utc,
                )
            )
            tx.flush()
            wallet_service.earn_credits_in_tx(
                tx,
                focus_session_id=focus_id,
                policy_id=policy.id,
                requested_reward_seconds=600,
                idempotency_key=str(uuid4()),
                now_utc=now_utc,
            )

        ent_start = api.post(
            "/api/v1/entertainment-sessions",
            headers={**BROWSER_WRITE_HEADERS, "Idempotency-Key": str(uuid4())},
            json={"device_id": enrolled.device_id, "activity_label": "Batch05 Gaming"},
        )
        assert ent_start.status_code == 201, ent_start.text

        # Issue real backend Ed25519/JCS signed lease.
        renew_body = json.dumps({"prior_report": None}, separators=(",", ":")).encode("utf-8")
        auth_headers = sign_request(
            credential=cred,
            method="POST",
            raw_path_and_query=b"/api/v1/agent/leases/renew",
            body=renew_body,
        )
        renew_resp = api.post(
            "/api/v1/agent/leases/renew",
            headers={
                **auth_headers,
                "Host": "127.0.0.1:8000",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            content=renew_body,
        )
        assert renew_resp.status_code == 200, renew_resp.text
        contract = renew_resp.json()["next_lease"]["contract"]

        # Reconcile -> start shared clock ONLY from reconciled verified lease.
        rec = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
            signed_lease_contract=contract,
        )
        assert rec.status == "reconciled"
        start_utc = utc_now()
        clk = start_clock_from_reconciliation(rec, now_monotonic=10.0, now_utc=start_utc)
        assert isinstance(clk, SharedEntertainmentClock)
        clk.tick(
            app_snapshot=ActiveAppSnapshot(
                observed_at_utc=start_utc,
                observed_at_monotonic=10.0,
                active_app_ids=frozenset({"game-a"}),
                active_process_counts=(("game-a", 2),),
                in_transition_grace_app_ids=frozenset(),
                monitor_state="running",
                last_error_code=None,
                reconciliation_count=1,
                ignored_stale_or_duplicate_events=0,
            ),
            now_monotonic=10.0,
            now_utc=start_utc,
        )
        clk.tick(
            app_snapshot=ActiveAppSnapshot(
                observed_at_utc=start_utc + timedelta(seconds=12),
                observed_at_monotonic=22.0,
                active_app_ids=frozenset({"game-a", "game-b"}),
                active_process_counts=(("game-a", 2), ("game-b", 1)),
                in_transition_grace_app_ids=frozenset(),
                monitor_state="running",
                last_error_code=None,
                reconciliation_count=2,
                ignored_stale_or_duplicate_events=0,
            ),
            now_monotonic=22.0,
            now_utc=start_utc + timedelta(seconds=12),
        )
        report_payload = clk.build_report_payload()
        assert report_payload.reported_active_seconds == 12

        # Persist report to outbox BEFORE delivery, then deliver to real backend!
        persisted = persist_lease_report(db, report_payload)
        delivered = deliver_pending_reports(database=db, credential_store=store, http_client=http)
        assert len(delivered) == 1 and delivered[0].outcome == "acknowledged"
        outbox_row = get_outbox_report(db.get_connection(), report_payload.lease_id)
        assert outbox_row is not None and outbox_row.status == "acknowledged"

        # Verify exact idempotent replay against real backend (does NOT double charge wallet!).
        replay_resp = http.send_lease_report(
            cred,
            lease_id=report_payload.lease_id,
            request_body=persisted.request_body.encode("utf-8"),
            idempotency_key=persisted.idempotency_key,
        )
        assert replay_resp["replayed"] is True
        assert replay_resp["available_balance_seconds"] == 588  # 600 - 12 exactly once!
        assert replay_resp["debt_lot_id"] is None
        db.close()
