"""Cross-implementation compatibility test: windows_agent Batch 02 <-> real FastAPI backend.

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
import pytest

AGENT_ROOT = Path(__file__).resolve().parents[2] / "windows_agent"
if str(AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(AGENT_ROOT))

from app.api.v1.agent_enrollment import reset_enrollment_rate_limiters
from app.core.config import Settings
from app.core.crypto import (
    build_canonical_hmac_message as backend_build_canonical_hmac_message,
    compute_hmac_signature as backend_compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
)
from app.core.time import utc_now
from app.main import create_app
from app.services import device_service

from tymora_agent.network import (
    AuthenticationError,
    BackendHttpClient,
    DeviceRevokedError,
    HeartbeatPayload,
    RawHttpResponse,
    build_canonical_message as agent_build_canonical_message,
    compute_signature_hex as agent_compute_signature_hex,
)
from tymora_agent.security import CredentialStore, DeviceCredential, DpapiProtector

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}


class _StubDpapi:
    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        return b"S:" + bytes(b ^ 0xA5 for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        return bytes(b ^ 0xA5 for b in ciphertext[2:])


def _build_backend_client(tmp_path: Path) -> TestClient:
    reset_enrollment_rate_limiters()
    now = utc_now().replace(microsecond=0)
    db_path = tmp_path / "compat.db"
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
    return TestClient(create_app(settings), base_url="http://127.0.0.1:8000")


def test_hmac_canonical_message_and_signature_byte_for_byte_match_backend() -> None:
    secret = secrets.token_bytes(32)
    nonce = "AQIDBAUGBwgJCgsMDQ4PEBESEw"  # unpadded b64url >=16B
    ts = int(utc_now().timestamp())

    cases = [
        ("GET", b"/api/v1/agent/state", b"", b""),
        ("GET", b"/api/v1/agent/state", b"a=1&b=hello%20world", b""),
        ("POST", b"/api/v1/agent/heartbeat", b"", b'{"health_state":"recovering","pending_report_count":0,"active_target_ids":[]}'),
    ]
    for method, raw_path, query, body in cases:
        combined = raw_path + (b"?" + query if query else b"")
        backend_msg = backend_build_canonical_hmac_message(
            method=method,
            raw_path=raw_path,
            query_string=query,
            timestamp=ts,
            nonce_b64=nonce,
            body=body,
        )
        agent_msg = agent_build_canonical_message(
            method=method,
            raw_path_and_query=combined,
            timestamp=ts,
            nonce_b64=nonce,
            body=body,
        )
        assert agent_msg == backend_msg
        assert agent_compute_signature_hex(secret=secret, message=agent_msg) == backend_compute_hmac_signature(
            secret=secret, message=backend_msg
        )


def test_agent_client_end_to_end_enrollment_heartbeat_wrong_secret_and_revocation(
    tmp_path: Path,
) -> None:
    test_client = _build_backend_client(tmp_path)

    def _testclient_transport(_base, method: str, raw_path: bytes, headers: dict[str, str], body: bytes, *_rest):
        resp = test_client.request(
            method,
            raw_path.decode("ascii"),
            headers=headers,
            content=body if body else None,
        )
        return RawHttpResponse(
            status_code=resp.status_code,
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=resp.content,
        )

    with test_client:
        tok = device_service.create_enrollment_token(
            test_client.app.state.db_engine,  # type: ignore[attr-defined]
            created_by="owner",
        )
        store = CredentialStore(
            tmp_path / "agent_store",
            protector=DpapiProtector(api=_StubDpapi()),
            enforce_windows_acl=False,
        )
        agent_client = BackendHttpClient("http://127.0.0.1:8000", transport=_testclient_transport)

        # 1. Real enrollment redemption + DPAPI store persistence.
        enrolled = agent_client.redeem_enrollment(
            enrollment_token=tok.enrollment_token,
            display_name="Compat Windows PC",
            credential_store=store,
        )
        assert enrolled.status == "active"
        cred = store.load_credential()
        assert cred.device_id == enrolled.device_id

        # 2. Real authenticated heartbeat acknowledged by backend and visible on owner GET /api/v1/devices.
        ack = agent_client.send_heartbeat(
            cred,
            HeartbeatPayload(health_state="recovering", pending_report_count=0, active_target_ids=()),
        )
        assert ack.device_id == cred.device_id
        assert ack.health_state == "recovering"
        assert ack.pending_report_count == 0

        devices_resp = test_client.get("/api/v1/devices", headers=BROWSER_GET_HEADERS)
        assert devices_resp.status_code == 200
        dev_row = next(d for d in devices_resp.json()["devices"] if d["device_id"] == cred.device_id)
        assert dev_row["health_status"] == "recovering"
        assert dev_row["is_online"] is True

        # 3. Wrong secret fails with AuthenticationError (HTTP 401).
        wrong_cred = DeviceCredential(device_id=cred.device_id, hmac_secret=secrets.token_bytes(32))
        with pytest.raises(AuthenticationError):
            agent_client.send_heartbeat(wrong_cred, HeartbeatPayload(health_state="recovering"))

        # 4. Revoked device fails with DeviceRevokedError (HTTP 403).
        device_service.revoke_device(
            test_client.app.state.db_engine,  # type: ignore[attr-defined]
            device_id=cred.device_id,
            reason="decommission",
            review_note="compat test",
            actor_reference="owner",
            idempotency_key=str(uuid4()),
        )
        with pytest.raises(DeviceRevokedError):
            agent_client.send_heartbeat(cred, HeartbeatPayload(health_state="recovering"))
