"""Cross-implementation compatibility test: windows_agent Batch 03 (J+K) <-> real FastAPI backend.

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
from app.core.crypto import (
    create_key_revocation_list,
    create_signing_certificate,
)
from app.core.jcs import canonicalize_jcs as backend_canonicalize_jcs
from app.core.time import utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.focus import FocusSession
from app.services import device_service, policy_service, wallet_service

from tymora_agent.network import BackendHttpClient, RawHttpResponse
from tymora_agent.reconciliation import META_LAST_KRL_VERSION, reconcile_agent_state
from tymora_agent.security import (
    CredentialStore,
    DpapiProtector,
    PinnedTrustAnchor,
    canonicalize_jcs as agent_canonicalize_jcs,
)
from tymora_agent.storage import AgentDatabase
from tymora_agent.storage.repository import get_metadata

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
    db_path = tmp_path / "compat_jk.db"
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
        list_version=2,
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
    app = create_app(settings)
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    return client, root_priv.public_key().public_bytes_raw()


def test_jcs_byte_for_byte_matches_backend() -> None:
    vectors = [
        {"z": 1, "a": 2, "b/c": "slash/ok", "\ue000": "bmp", "\U0001f600": "surrogate_pair"},
        [{"display_name": "Game \u00e9", "force_terminate": False, "target_key": "game.exe"}],
        {"k": [True, False, None, 0, -9007199254740991, 9007199254740991]},
    ]
    for vec in vectors:
        assert agent_canonicalize_jcs(vec) == backend_canonicalize_jcs(vec)


def test_end_to_end_agent_crypto_and_state_reconciliation_against_real_backend(tmp_path: Path) -> None:
    api, root_pub_raw = _build_env(tmp_path)
    anchor = PinnedTrustAnchor.from_raw_bytes(root_pub_raw)
    wrong_anchor = PinnedTrustAnchor.from_raw_bytes(Ed25519PrivateKey.generate().public_key().public_bytes_raw())

    with api:
        def _bridge_transport(base, method, raw_path_and_query, headers, body, timeout, max_bytes):
            url = raw_path_and_query.decode("ascii")
            resp = api.request(
                method,
                url,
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
        store = CredentialStore(
            agent_dir,
            protector=DpapiProtector(api=_StubDpapi()),
            enforce_windows_acl=False,
        )
        http = BackendHttpClient("http://127.0.0.1:8000", transport=_bridge_transport)

        # 1. Create enrollment token via owner service & enroll via agent HTTP client.
        token_res = device_service.create_enrollment_token(
            api.app.state.db_engine,
            created_by="owner",
        )
        enrolled = http.redeem_enrollment(
            enrollment_token=token_res.enrollment_token,
            display_name="Batch03 PC",
            credential_store=store,
        )

        # 2. Configure a target via owner API so canonical target snapshot is non-empty.
        put_targets = api.put(
            f"/api/v1/devices/{enrolled.device_id}/targets",
            headers={**BROWSER_WRITE_HEADERS, "Idempotency-Key": str(uuid4())},
            json={
                "targets": [
                    {
                        "target_key": "steam.exe",
                        "display_name": "Steam Client",
                        "enabled": True,
                        "force_terminate": False,
                    }
                ]
            },
        )
        assert put_targets.status_code == 200, put_targets.text

        # 3. Clean idle reconciliation against real GET /api/v1/agent/state.
        o_idle = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
        )
        assert o_idle.status == "reconciled", o_idle
        assert o_idle.health_state == "recovering"
        assert o_idle.verified_krl is not None and o_idle.verified_krl.list_version == 2
        assert o_idle.state is not None and o_idle.state.targets.effective_target_keys == ("steam.exe",)
        assert get_metadata(db.get_connection(), META_LAST_KRL_VERSION) == "2"

        # 4. Wrong pinned root anchor MUST fail closed!
        o_wrong_root = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=wrong_anchor,
        )
        assert o_wrong_root.status == "needs_attention"
        assert o_wrong_root.reason_code == "INVALID_KRL"

        # 5. Seed wallet credit -> start entertainment session -> issue real Ed25519/JCS signed lease.
        now_utc = utc_now().replace(microsecond=0)
        with immediate_transaction(api.app.state.db_engine) as tx:
            policy = policy_service.get_active_policy_or_error(tx)
            focus_id = uuid4()
            tx.add(
                FocusSession(
                    id=focus_id,
                    policy_id=policy.id,
                    title="Batch03 Seed Focus",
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
            json={"device_id": enrolled.device_id, "activity_label": "Steam Gaming"},
        )
        assert ent_start.status_code == 201, ent_start.text

        cred = store.load_credential()
        renew_body = json.dumps({"prior_report": None}, separators=(",", ":")).encode("utf-8")
        from tymora_agent.network import sign_request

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

        # 6. Without contract -> recovering (LEASE_CONTRACT_REQUIRED).
        o_no_contract = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
        )
        assert o_no_contract.status == "recovering"
        assert o_no_contract.reason_code == "LEASE_CONTRACT_REQUIRED"

        # 7. With real backend-signed lease contract -> reconciled + verified_lease!
        o_with_contract = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
            signed_lease_contract=contract,
        )
        assert o_with_contract.status == "reconciled", o_with_contract
        assert o_with_contract.verified_lease is not None
        assert o_with_contract.verified_lease.lease_id == renew_resp.json()["next_lease"]["lease_id"]
        assert o_with_contract.verified_lease.device_id == enrolled.device_id

        # 8. Tampered signed lease contract -> needs_attention!
        tampered = {**contract, "payload": {**contract["payload"], "authorized_seconds": 99999}}
        o_tampered = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
            signed_lease_contract=tampered,
        )
        assert o_tampered.status == "needs_attention"
        assert o_tampered.reason_code == "INVALID_LEASE_CONTRACT"

        # 9. Revoking the device causes fail-closed needs_attention (DEVICE_REVOKED).
        device_service.revoke_device(
            api.app.state.db_engine,
            device_id=enrolled.device_id,
            reason="compromise",
            review_note="batch 03 compat test",
            actor_reference="owner",
            idempotency_key=str(uuid4()),
        )
        o_rev = reconcile_agent_state(
            credential_store=store,
            http_client=http,
            database=db,
            trust_anchor=anchor,
        )
        assert o_rev.status == "needs_attention"
        assert o_rev.reason_code == "DEVICE_REVOKED"
        db.close()
