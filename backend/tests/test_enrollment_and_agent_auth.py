"""Focused Stage 3.3 T2 + T3 tests: enrollment, CLI, devices API, revocation, and HMAC auth."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import secrets
from threading import Barrier
from typing import Annotated
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Depends
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.v1.agent_enrollment import (
    _SlidingWindowRateLimiter,
    reset_enrollment_rate_limiters,
)
from app.core.agent_auth import require_authenticated_device
from app.core.config import Settings
from app.core.crypto import (
    b64url_encode,
    build_canonical_hmac_message,
    compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
    decode_device_secret,
)
from app.core.exceptions import ConflictError, ValidationError
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import build_engine
from app.main import create_app
from app.models.enforcement import DeviceCredentialAudit, DeviceRequestNonce, EnforcementDevice
from app.models.wallet import IdempotencyRecord
from app.services import device_service
from app.services.device_service import AuthenticatedDevice

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
    REQUIRED_CUSTOM_HEADER: "1",
}


def _setup_app(
    tmp_path: Path,
    *,
    allow_trusted_local_services: bool = False,
    max_active_enforcement_devices: int | None = None,
) -> tuple[TestClient, str, bytes]:
    reset_enrollment_rate_limiters()
    db_path = tmp_path / "t2_t3.db"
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
    now = utc_now()
    cert, sig = create_signing_certificate(
        root_private_key=root_priv,
        kid="signing-v1",
        online_public_key=online_priv.public_key(),
        not_before=now - timedelta(hours=1),
        not_after=now + timedelta(days=30),
    )
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(json.dumps({"certificate": cert, "root_signature": sig}), encoding="utf-8")
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(days=30),
        revoked_kids=[],
    )
    rev_path = tmp_path / "revocation_list.json"
    rev_path.write_text(
        json.dumps({"revocation_list": rev_list, "root_signature": rev_sig}),
        encoding="utf-8",
    )

    settings_kwargs: dict[str, object] = {
        "_env_file": None,
        "env": "test",
        "database_url": db_url,
        "allow_trusted_local_services": allow_trusted_local_services,
        "hmac_master_key_id": "master-v1",
        "hmac_master_key_file": str(hmac_path),
        "signing_key_id": "signing-v1",
        "signing_private_key_file": str(sign_path),
        "signing_certificate_file": str(cert_path),
        "root_public_key_file": str(root_path),
        "key_revocation_list_file": str(rev_path),
    }
    if max_active_enforcement_devices is not None:
        settings_kwargs["max_active_enforcement_devices"] = max_active_enforcement_devices
    settings = Settings(**settings_kwargs)  # type: ignore[arg-type]
    app = create_app(settings)

    # Test-only probe routes exercising require_authenticated_device (no PR D–G routes added to app).
    @app.get("/api/v1/agent/_probe")
    def _agent_probe(
        device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    ) -> dict[str, str]:
        return {"device_id": str(device.device_id)}

    @app.post("/api/v1/agent/_probe-conflict")
    def _agent_probe_conflict(
        _device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    ) -> dict[str, str]:
        raise ConflictError(code="TEST_CONFLICT", message="Domain conflict after auth.")

    @app.post("/api/v1/agent/_probe-validation")
    def _agent_probe_validation(
        _device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    ) -> dict[str, str]:
        raise ValidationError("Domain 422 after auth.")

    client = TestClient(app, base_url="http://127.0.0.1:8000")
    return client, db_url, master_key


def _sign_headers(
    *,
    device_id: str,
    secret_bytes: bytes,
    method: str,
    raw_path: bytes,
    query_string: bytes = b"",
    body: bytes = b"",
    timestamp: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    ts = int(utc_now().timestamp()) if timestamp is None else timestamp
    nonce_val = nonce or b64url_encode(secrets.token_bytes(16))
    canonical = build_canonical_hmac_message(
        method=method,
        raw_path=raw_path,
        query_string=query_string,
        timestamp=ts,
        nonce_b64=nonce_val,
        body=body,
    )
    sig = compute_hmac_signature(secret=secret_bytes, message=canonical)
    return {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": nonce_val,
        "X-Tymora-Signature": sig,
    }


class TestEnrollmentAndDevicesContract:
    def test_enrollment_d7_single_use_no_idempotency_no_cache_and_lost_response_recovery(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        client, db_url, master_key = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            created = device_service.create_enrollment_token(engine, created_by="owner")

            # DB stores ONLY SHA-256 verifier, never plaintext token.
            with engine.connect() as conn:
                stored_verifier = conn.execute(
                    text("SELECT token_verifier FROM enforcement_enrollment_tokens")
                ).scalar_one()
                assert stored_verifier != created.enrollment_token
                assert len(stored_verifier) == 64

            # Initial enrollment: NO Idempotency-Key, NO HMAC headers -> 201 with secret once.
            resp = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": created.enrollment_token, "display_name": "  Work Laptop  "},
            )
            assert resp.status_code == 201
            assert resp.headers.get("cache-control") == "no-store"
            body = resp.json()
            assert body["display_name"] == "Work Laptop"
            assert body["status"] == "active"
            assert body["replaced_device_id"] is None
            first_device_id = body["device_id"]
            first_secret = body["hmac_secret"]
            assert len(decode_device_secret(first_secret)) == 32

            # Never cached in idempotency_records (D7).
            with engine.connect() as conn:
                assert conn.execute(select(IdempotencyRecord)).all() == []

            # Duplicate redemption cannot create another device or replay secret.
            dup = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": created.enrollment_token, "display_name": "Retry"},
            )
            assert dup.status_code == 409
            assert dup.json()["error"]["code"] == "ENROLLMENT_TOKEN_USED"
            assert first_secret not in dup.text

            # Lost-response recovery via read-only CLI inspection -> non-secret metadata only.
            status = device_service.inspect_enrollment_token_status(engine, token_id=created.token_id)
            assert status.status == "redeemed"
            assert str(status.redeemed_device_id) == first_device_id
            assert not hasattr(status, "token_verifier")
            assert not hasattr(status, "hmac_secret")
            assert not hasattr(status, "credential_ciphertext")

            # Owner revokes unusable device (decommission), creates replacement token (D4).
            revoke_key = str(uuid4())
            rev = client.post(
                f"/api/v1/devices/{first_device_id}/revoke",
                headers={**BROWSER_HEADERS, "Idempotency-Key": revoke_key},
                json={"reason": "decommission", "review_note": "Lost enrollment HTTP 201."},
            )
            assert rev.status_code == 200
            assert rev.json()["status"] == "revoked"
            assert rev.json()["revoke_reason"] == "decommission"

            # Re-enrollment creates a NEW device_id preserving provenance; old device stays revoked.
            repl_tok = device_service.create_enrollment_token(
                engine, created_by="owner", replaces_device_id=first_device_id
            )
            resp2 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": repl_tok.enrollment_token, "display_name": "Work Laptop #2"},
            )
            assert resp2.status_code == 201
            second_device_id = resp2.json()["device_id"]
            assert second_device_id != first_device_id
            assert resp2.json()["replaced_device_id"] == first_device_id

            # GET /api/v1/devices contract: browser-only, exact non-secret fields, created_at DESC, id DESC.
            listing = client.get(
                "/api/v1/devices",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            assert listing.status_code == 200
            devices = listing.json()["devices"]
            assert [d["device_id"] for d in devices] == [second_device_id, first_device_id]
            expected_keys = {
                "device_id", "display_name", "status", "created_at", "replaced_device_id",
                "last_seen_at", "revoked_at", "revoke_reason", "target_version", "target_hash",
                "last_heartbeat_at", "is_online", "is_stale", "health_status",
                "pending_report_count", "active_target_ids",
            }
            for item in devices:
                assert set(item.keys()) == expected_keys
            raw_listing = listing.text
            assert first_secret not in raw_listing
            assert resp2.json()["hmac_secret"] not in raw_listing
            assert "credential_ciphertext" not in raw_listing
            assert "credential_key_id" not in raw_listing
            assert created.enrollment_token not in raw_listing
            assert repl_tok.enrollment_token not in raw_listing

            # Audit trail preserves provenance.
            with Session(engine) as orm_session:
                audits = orm_session.execute(
                    select(DeviceCredentialAudit).order_by(DeviceCredentialAudit.created_at.asc())
                ).scalars().all()
                assert [a.action for a in audits] == ["enrollment", "revocation", "re-enrollment"]
                assert audits[2].replaced_device_id == UUID(first_device_id)
                assert audits[0].idempotency_key is None
                assert audits[2].idempotency_key is None
                assert audits[1].idempotency_key == revoke_key

            # Secrets and plaintext tokens never appear in logs.
            log_text = "\n".join(r.getMessage() for r in caplog.records)
            for forbidden in (
                created.enrollment_token,
                repl_tok.enrollment_token,
                first_secret,
                resp2.json()["hmac_secret"],
                master_key.hex(),
            ):
                assert forbidden not in log_text

    def test_concurrent_redemption_allows_exactly_one_device(self, tmp_path: Path) -> None:
        client, db_url, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            created = device_service.create_enrollment_token(engine, created_by="owner")
            barrier = Barrier(4)

            def _attempt(idx: int) -> int:
                barrier.wait()
                try:
                    device_service.redeem_enrollment_token(
                        engine,
                        crypto_context=client.app.state.crypto_context,  # type: ignore[attr-defined]
                        enrollment_token=created.enrollment_token,
                        display_name=f"Race-{idx}",
                    )
                    return 201
                except ConflictError:
                    return 409

            with ThreadPoolExecutor(max_workers=4) as pool:
                outcomes = sorted(pool.map(_attempt, range(4)))
            assert outcomes == [201, 409, 409, 409]
            with engine.connect() as conn:
                assert len(conn.execute(select(EnforcementDevice)).all()) == 1

    def test_expired_invalid_display_name_and_browser_origin_rejected(self, tmp_path: Path) -> None:
        client, _, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            past = utc_now() - timedelta(hours=1)
            expired_tok = device_service.create_enrollment_token(
                engine, created_by="owner", ttl_seconds=60, now_utc=past
            )
            r_exp = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": expired_tok.enrollment_token, "display_name": "Late"},
            )
            assert r_exp.status_code == 401
            assert r_exp.json()["error"]["code"] == "ENROLLMENT_TOKEN_EXPIRED"

            r_bad_tok = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": "not-a-valid-token", "display_name": "Bad"},
            )
            assert r_bad_tok.status_code == 401
            assert r_bad_tok.json()["error"]["code"] == "ENROLLMENT_TOKEN_INVALID"

            r_name = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": "anything", "display_name": "   "},
            )
            assert r_name.status_code == 422

            r_browser = client.post(
                "/api/v1/agent/enrollments",
                headers=BROWSER_HEADERS,
                json={"enrollment_token": "anything", "display_name": "Browser"},
            )
            assert r_browser.status_code == 403
            assert r_browser.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"


class TestActiveDeviceEnrollmentCap:
    def test_default_limit_of_five_rejects_sixth_keeps_token_pending_and_allows_retry_after_revoke(
        self, tmp_path: Path
    ) -> None:
        client, _, _ = _setup_app(tmp_path)
        with client:
            assert client.app.state.settings.max_active_enforcement_devices == 5  # type: ignore[attr-defined]
            engine = client.app.state.db_engine  # type: ignore[attr-defined]

            enrolled_ids: list[str] = []
            for idx in range(5):
                tok = device_service.create_enrollment_token(engine, created_by="owner")
                resp = client.post(
                    "/api/v1/agent/enrollments",
                    headers={"Host": "127.0.0.1:8000"},
                    json={"enrollment_token": tok.enrollment_token, "display_name": f"PC-{idx + 1}"},
                )
                assert resp.status_code == 201
                enrolled_ids.append(resp.json()["device_id"])

            # Sixth enrollment is rejected with 409 DEVICE_LIMIT_REACHED.
            sixth_tok = device_service.create_enrollment_token(engine, created_by="owner")
            rejected = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": sixth_tok.enrollment_token, "display_name": "PC-6"},
            )
            assert rejected.status_code == 409
            err = rejected.json()["error"]
            assert err["code"] == "DEVICE_LIMIT_REACHED"
            assert "active-device limit" in err["message"].lower()
            assert err["details"] == {"active_device_count": 5, "max_active_devices": 5}
            assert "hmac_secret" not in rejected.text

            # Token remains pending/unconsumed, no 6th device, no 6th audit, no idempotency record.
            tok_status = device_service.inspect_enrollment_token_status(engine, token_id=sixth_tok.token_id)
            assert tok_status.status == "pending"
            assert tok_status.redeemed_at is None
            assert tok_status.redeemed_device_id is None
            with Session(engine) as orm_session:
                assert len(orm_session.execute(select(EnforcementDevice)).scalars().all()) == 5
                assert len(orm_session.execute(select(DeviceCredentialAudit)).scalars().all()) == 5
                assert orm_session.execute(select(IdempotencyRecord)).all() == []

            # Revoke one active device; the exact same pending token can now be redeemed.
            rev = client.post(
                f"/api/v1/devices/{enrolled_ids[0]}/revoke",
                headers={**BROWSER_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission", "review_note": "Free slot for PC-6."},
            )
            assert rev.status_code == 200

            retried = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": sixth_tok.enrollment_token, "display_name": "PC-6"},
            )
            assert retried.status_code == 201
            assert retried.json()["status"] == "active"
            assert len(decode_device_secret(retried.json()["hmac_secret"])) == 32

            # Revoked historical device does not count; total=6, active=5.
            with Session(engine) as orm_session:
                all_devices = orm_session.execute(select(EnforcementDevice)).scalars().all()
                active_devices = [d for d in all_devices if d.status == "active"]
                assert len(all_devices) == 6
                assert len(active_devices) == 5
                assert orm_session.execute(select(IdempotencyRecord).where(
                    IdempotencyRecord.operation != "device_revoke"
                )).all() == []

    def test_custom_limit_env_setting_revoked_exclusion_and_token_validation_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.config import get_settings

        monkeypatch.setenv("TYMORA_MAX_ACTIVE_ENFORCEMENT_DEVICES", "2")
        get_settings.cache_clear()
        try:
            configured = Settings(_env_file=None, env="test")
            assert configured.max_active_enforcement_devices == 2
        finally:
            get_settings.cache_clear()

        client, _, _ = _setup_app(tmp_path, max_active_enforcement_devices=2)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            t1 = device_service.create_enrollment_token(engine, created_by="owner")
            d1 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t1.enrollment_token, "display_name": "Dev-1"},
            ).json()["device_id"]

            # Revoke via compromise -> does not count toward active cap.
            assert client.post(
                f"/api/v1/devices/{d1}/revoke",
                headers={**BROWSER_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            ).status_code == 200

            t2 = device_service.create_enrollment_token(engine, created_by="owner")
            d2 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t2.enrollment_token, "display_name": "Dev-2"},
            )
            assert d2.status_code == 201

            t3 = device_service.create_enrollment_token(engine, created_by="owner")
            d3 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t3.enrollment_token, "display_name": "Dev-3"},
            )
            assert d3.status_code == 201

            # At cap (2 active, 1 revoked historical): invalid/used/expired token errors still fire first.
            r_invalid = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": "not-a-valid-token", "display_name": "Bad"},
            )
            assert r_invalid.status_code == 401
            assert r_invalid.json()["error"]["code"] == "ENROLLMENT_TOKEN_INVALID"

            r_used = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t3.enrollment_token, "display_name": "Reuse"},
            )
            assert r_used.status_code == 409
            assert r_used.json()["error"]["code"] == "ENROLLMENT_TOKEN_USED"

            expired_tok = device_service.create_enrollment_token(
                engine, created_by="owner", ttl_seconds=60, now_utc=utc_now() - timedelta(hours=1)
            )
            r_expired = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": expired_tok.enrollment_token, "display_name": "Exp"},
            )
            assert r_expired.status_code == 401
            assert r_expired.json()["error"]["code"] == "ENROLLMENT_TOKEN_EXPIRED"

            # Valid pending token fails with 409 DEVICE_LIMIT_REACHED.
            t4 = device_service.create_enrollment_token(engine, created_by="owner")
            r_limit = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t4.enrollment_token, "display_name": "Dev-4"},
            )
            assert r_limit.status_code == 409
            assert r_limit.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"
            assert r_limit.json()["error"]["details"] == {
                "active_device_count": 2,
                "max_active_devices": 2,
            }

    def test_replacement_enrollment_never_auto_revokes_active_device(self, tmp_path: Path) -> None:
        client, _, _ = _setup_app(tmp_path, max_active_enforcement_devices=1)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            t1 = device_service.create_enrollment_token(engine, created_by="owner")
            resp1 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": t1.enrollment_token, "display_name": "Primary"},
            )
            assert resp1.status_code == 201
            primary_id = resp1.json()["device_id"]

            # Create replacement token pointing at the active device.
            repl_tok = device_service.create_enrollment_token(
                engine, created_by="owner", replaces_device_id=primary_id
            )
            resp2 = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": repl_tok.enrollment_token, "display_name": "Replacement"},
            )
            assert resp2.status_code == 409
            assert resp2.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"
            assert "hmac_secret" not in resp2.text

            # Primary remains active; replacement token stays pending; only 1 device and 1 audit exist.
            tok_status = device_service.inspect_enrollment_token_status(engine, token_id=repl_tok.token_id)
            assert tok_status.status == "pending"
            assert tok_status.redeemed_device_id is None
            with Session(engine) as orm_session:
                devices = orm_session.execute(select(EnforcementDevice)).scalars().all()
                assert len(devices) == 1
                assert str(devices[0].id) == primary_id
                assert devices[0].status == "active"
                assert devices[0].revoked_at is None
                assert len(orm_session.execute(select(DeviceCredentialAudit)).scalars().all()) == 1

    @pytest.mark.parametrize("bad_limit", [0, -1, True, False, 2.5])
    def test_service_rejects_invalid_max_active_devices(
        self, tmp_path: Path, bad_limit: object
    ) -> None:
        client, _, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            tok = device_service.create_enrollment_token(engine, created_by="owner")
            with pytest.raises(ValidationError):
                device_service.redeem_enrollment_token(
                    engine,
                    crypto_context=client.app.state.crypto_context,  # type: ignore[attr-defined]
                    enrollment_token=tok.enrollment_token,
                    display_name="BadLimit",
                    max_active_devices=bad_limit,  # type: ignore[arg-type]
                )
            tok_status = device_service.inspect_enrollment_token_status(engine, token_id=tok.token_id)
            assert tok_status.status == "pending"

    def test_concurrent_enrollment_across_separate_connections_enforces_cap(
        self, tmp_path: Path
    ) -> None:
        cap = 2
        workers = 6
        client, db_url, _ = _setup_app(tmp_path, max_active_enforcement_devices=cap)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            crypto_context = client.app.state.crypto_context  # type: ignore[attr-defined]
            tokens = [
                device_service.create_enrollment_token(engine, created_by="owner")
                for _ in range(workers)
            ]

            # Build distinct SQLAlchemy engines (separate SQLite connections) per competing worker.
            worker_engines = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier = Barrier(workers)

            def _attempt(idx: int) -> tuple[int, str | None]:
                tok = tokens[idx]
                worker_engine = worker_engines[idx]
                barrier.wait()
                try:
                    result = device_service.redeem_enrollment_token(
                        worker_engine,
                        crypto_context=crypto_context,
                        enrollment_token=tok.enrollment_token,
                        display_name=f"Concurrent-{idx}",
                        max_active_devices=cap,
                    )
                    assert len(decode_device_secret(result.hmac_secret)) == 32
                    return 201, None
                except ConflictError as exc:
                    return 409, exc.code

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    results = list(pool.map(_attempt, range(workers)))
            finally:
                for we in worker_engines:
                    we.dispose()

            statuses = sorted(r[0] for r in results)
            assert statuses == [201] * cap + [409] * (workers - cap)
            error_codes = [r[1] for r in results if r[0] == 409]
            assert error_codes == ["DEVICE_LIMIT_REACHED"] * (workers - cap)

            # Inspect DB state: exactly `cap` active devices, `cap` audits, no idempotency rows.
            with Session(engine) as orm_session:
                devices = orm_session.execute(select(EnforcementDevice)).scalars().all()
                audits = orm_session.execute(select(DeviceCredentialAudit)).scalars().all()
                assert len(devices) == cap
                assert sum(1 for d in devices if d.status == "active") == cap
                assert len(audits) == cap
                assert orm_session.execute(select(IdempotencyRecord)).all() == []

            # Every rejected token remains pending/unconsumed; every winning token is redeemed.
            pending_tokens = []
            redeemed_count = 0
            for idx, (http_status, _) in enumerate(results):
                st = device_service.inspect_enrollment_token_status(
                    engine, token_id=tokens[idx].token_id
                )
                if http_status == 201:
                    assert st.status == "redeemed"
                    assert st.redeemed_device_id is not None
                    redeemed_count += 1
                else:
                    assert st.status == "pending"
                    assert st.redeemed_at is None
                    assert st.redeemed_device_id is None
                    pending_tokens.append(tokens[idx])
            assert redeemed_count == cap
            assert len(pending_tokens) == workers - cap

            # Revoke one active device and redeem one of the previously rejected pending tokens.
            with Session(engine) as orm_session:
                victim_id = orm_session.execute(
                    select(EnforcementDevice.id).where(EnforcementDevice.status == "active")
                ).scalars().first()
            assert victim_id is not None
            device_service.revoke_device(
                engine,
                device_id=victim_id,
                reason="decommission",
                idempotency_key=str(uuid4()),
            )
            retried = device_service.redeem_enrollment_token(
                engine,
                crypto_context=crypto_context,
                enrollment_token=pending_tokens[0].enrollment_token,
                display_name="Retry-After-Race",
                max_active_devices=cap,
            )
            assert retried.status == "active"
            with Session(engine) as orm_session:
                devices_after = orm_session.execute(select(EnforcementDevice)).scalars().all()
                assert len(devices_after) == cap + 1
                assert sum(1 for d in devices_after if d.status == "active") == cap


class TestRouteIsolationAndHMACAuth:
    def test_route_isolation_blocks_trusted_local_bypass(self, tmp_path: Path) -> None:
        client, _, _ = _setup_app(tmp_path, allow_trusted_local_services=True)
        with client:
            # Non-browser mutation on owner route rejected EVEN when trusted local services enabled!
            r_owner = client.post(
                f"/api/v1/devices/{uuid4()}/revoke",
                headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1", "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            )
            assert r_owner.status_code == 403
            assert r_owner.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

            # Unauthenticated GET on /api/v1/agent/* rejected even with trusted local bypass enabled!
            r_agent = client.get(
                "/api/v1/agent/_probe",
                headers={"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1"},
            )
            assert r_agent.status_code == 401
            assert r_agent.json()["error"]["code"] == "AGENT_AUTH_FAILED"

    def test_hmac_verification_order_skew_replay_and_pre_handler_commit(self, tmp_path: Path) -> None:
        client, _, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            tok = device_service.create_enrollment_token(engine, created_by="owner")
            enrolled = client.post(
                "/api/v1/agent/enrollments",
                headers={"Host": "127.0.0.1:8000"},
                json={"enrollment_token": tok.enrollment_token, "display_name": "Agent Box"},
            ).json()
            device_id = enrolled["device_id"]
            secret_bytes = decode_device_secret(enrolled["hmac_secret"])

            # Invalid signature MUST NOT consume a nonce.
            bad_nonce = b64url_encode(secrets.token_bytes(16))
            bad_headers = _sign_headers(
                device_id=device_id,
                secret_bytes=secret_bytes,
                method="GET",
                raw_path=b"/api/v1/agent/_probe",
                nonce=bad_nonce,
            )
            bad_headers["X-Tymora-Signature"] = "0" * 64
            r_bad = client.get("/api/v1/agent/_probe", headers=bad_headers)
            assert r_bad.status_code == 401
            with engine.connect() as conn:
                assert conn.execute(select(DeviceRequestNonce)).all() == []

            # Stale timestamp (> 60s skew) MUST NOT consume a nonce.
            stale_headers = _sign_headers(
                device_id=device_id,
                secret_bytes=secret_bytes,
                method="GET",
                raw_path=b"/api/v1/agent/_probe",
                timestamp=int(utc_now().timestamp()) - 61,
            )
            r_stale = client.get("/api/v1/agent/_probe", headers=stale_headers)
            assert r_stale.status_code == 401
            with engine.connect() as conn:
                assert conn.execute(select(DeviceRequestNonce)).all() == []

            # Valid request with raw query string succeeds; duplicate nonce fails 401 REPLAY_DETECTED.
            good_nonce = b64url_encode(secrets.token_bytes(16))
            good_headers = _sign_headers(
                device_id=device_id,
                secret_bytes=secret_bytes,
                method="GET",
                raw_path=b"/api/v1/agent/_probe",
                query_string=b"b=2&a=1",
                nonce=good_nonce,
            )
            r_ok = client.get("/api/v1/agent/_probe?b=2&a=1", headers=good_headers)
            assert r_ok.status_code == 200
            assert r_ok.json() == {"device_id": device_id}

            r_replay = client.get("/api/v1/agent/_probe?b=2&a=1", headers=good_headers)
            assert r_replay.status_code == 401
            assert r_replay.json()["error"]["code"] == "REPLAY_DETECTED"

            # Nonce commits BEFORE domain handler even if handler returns 409 or 422.
            for path, expected_status in (
                ("/api/v1/agent/_probe-conflict", 409),
                ("/api/v1/agent/_probe-validation", 422),
            ):
                raw_body = b'{  "raw" : true }'
                nonce_tx = b64url_encode(secrets.token_bytes(16))
                hdrs = _sign_headers(
                    device_id=device_id,
                    secret_bytes=secret_bytes,
                    method="POST",
                    raw_path=path.encode("ascii"),
                    body=raw_body,
                    nonce=nonce_tx,
                )
                hdrs["Content-Type"] = "application/json"
                resp = client.post(path, headers=hdrs, content=raw_body)
                assert resp.status_code == expected_status

                # Exact nonce is already persisted & committed; replay rejected.
                replay = client.post(path, headers=hdrs, content=raw_body)
                assert replay.status_code == 401
                assert replay.json()["error"]["code"] == "REPLAY_DETECTED"

            # Compromised device is hard-blocked even when allow_decommissioned_final_report=True.
            client.post(
                f"/api/v1/devices/{device_id}/revoke",
                headers={**BROWSER_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "compromise"},
            )
            comp_hdrs = _sign_headers(
                device_id=device_id,
                secret_bytes=secret_bytes,
                method="GET",
                raw_path=b"/api/v1/agent/_probe",
            )
            with pytest.raises(Exception) as exc_info:
                device_service.authenticate_agent_request(
                    engine,
                    crypto_context=client.app.state.crypto_context,  # type: ignore[attr-defined]
                    method="GET",
                    raw_path=b"/api/v1/agent/_probe",
                    query_string=b"",
                    headers=comp_hdrs,
                    body=b"",
                    allow_decommissioned_final_report=True,
                )
            assert "revoked" in str(exc_info.value).lower()

    @pytest.mark.parametrize("allow_trusted", [False, True])
    def test_owner_get_devices_requires_browser_regardless_of_trusted_local_services(
        self, tmp_path: Path, allow_trusted: bool
    ) -> None:
        client, _, _ = _setup_app(tmp_path, allow_trusted_local_services=allow_trusted)
        with client:
            # Non-browser GET (Host only, or Host + X-Tymora-Request) -> 403 LOCAL_SERVICE_NOT_ENABLED
            for hdrs in (
                {"Host": "127.0.0.1:8000"},
                {"Host": "127.0.0.1:8000", REQUIRED_CUSTOM_HEADER: "1"},
            ):
                resp = client.get("/api/v1/devices", headers=hdrs)
                assert resp.status_code == 403
                assert resp.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

            # Non-browser HEAD also rejected
            assert (
                client.head("/api/v1/devices", headers={"Host": "127.0.0.1:8000"}).status_code
                == 403
            )

            # Browser GET with disallowed Origin -> 403 ORIGIN_NOT_ALLOWED
            bad_origin = client.get(
                "/api/v1/devices",
                headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"},
            )
            assert bad_origin.status_code == 403
            assert bad_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

            # Browser GET with cross-site Sec-Fetch-Site -> 403 CSRF_FAILED
            cross_site = client.get(
                "/api/v1/devices",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "cross-site",
                },
            )
            assert cross_site.status_code == 403
            assert cross_site.json()["error"]["code"] == "CSRF_FAILED"

            # Allowlisted browser GET succeeds without X-Tymora-Request (mutation-only header)
            ok = client.get(
                "/api/v1/devices",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            assert ok.status_code == 200
            assert ok.json() == {"devices": []}

            # OPTIONS preflight: allowed origin succeeds, disallowed origin rejected
            preflight_bad = client.options(
                "/api/v1/devices",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert preflight_bad.status_code == 403
            assert preflight_bad.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

            preflight_ok = client.options(
                "/api/v1/devices",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert preflight_ok.status_code == 200

    def test_enrollment_rate_limiter_prunes_expired_and_caps_buckets(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.api.v1 import agent_enrollment

        clock = [100.0]
        monkeypatch.setattr(agent_enrollment.time, "monotonic", lambda: clock[0])

        limiter = _SlidingWindowRateLimiter(max_attempts=2, window_seconds=10.0, max_buckets=5)
        for i in range(5):
            limiter.check_and_record(f"tok:{i}")
        assert limiter.bucket_count == 5

        # Flooding past max_buckets evicts oldest entries without unbounded growth.
        for i in range(5, 12):
            limiter.check_and_record(f"tok:{i}")
        assert limiter.bucket_count == 5

        # Advance past the window; next check prunes all expired buckets so only the new key remains.
        clock[0] = 120.0
        limiter.check_and_record("tok:fresh")
        assert limiter.bucket_count == 1

        # Verify source and token limiters are independent so token floods cannot evict src: buckets.
        assert agent_enrollment.enrollment_source_limiter is not agent_enrollment.enrollment_token_limiter

    def test_owner_cli_create_and_inspect_and_revoke_idempotency(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from app.cli import owner_cli
        from app.core.config import get_settings

        client, db_url, _ = _setup_app(tmp_path)
        monkeypatch.setenv("TYMORA_DATABASE_URL", db_url)
        get_settings.cache_clear()
        try:
            with client:
                rc_create = owner_cli.main(
                    ["create-enrollment-token", "--created-by", "owner-cli", "--ttl-seconds", "300"]
                )
                assert rc_create == 0
                created_json = json.loads(capsys.readouterr().out)
                token_id = created_json["token_id"]
                plaintext_token = created_json["enrollment_token"]

                # Pending inspection returns non-secret metadata only.
                rc_pending = owner_cli.main(["inspect-enrollment-token", "--token-id", token_id])
                assert rc_pending == 0
                pending_json = json.loads(capsys.readouterr().out)
                assert pending_json["status"] == "pending"
                assert pending_json["redeemed_device_id"] is None
                assert "token_verifier" not in pending_json
                assert plaintext_token not in json.dumps(pending_json)

                # Redeem and re-inspect.
                enrolled = client.post(
                    "/api/v1/agent/enrollments",
                    headers={"Host": "127.0.0.1:8000"},
                    json={"enrollment_token": plaintext_token, "display_name": "CLI Box"},
                )
                assert enrolled.status_code == 201
                device_id = enrolled.json()["device_id"]

                rc_redeemed = owner_cli.main(["inspect-enrollment-token", "--token-id", token_id])
                assert rc_redeemed == 0
                redeemed_json = json.loads(capsys.readouterr().out)
                assert redeemed_json["status"] == "redeemed"
                assert redeemed_json["redeemed_device_id"] == device_id
                assert "token_verifier" not in redeemed_json
                assert "credential_ciphertext" not in redeemed_json
                assert "credential_key_id" not in redeemed_json
                assert enrolled.json()["hmac_secret"] not in json.dumps(redeemed_json)

                # Revoke idempotency replay, mismatch 409, and second-key 409 DEVICE_ALREADY_REVOKED.
                revoke_key = str(uuid4())
                r1 = client.post(
                    f"/api/v1/devices/{device_id}/revoke",
                    headers={**BROWSER_HEADERS, "Idempotency-Key": revoke_key},
                    json={"reason": "decommission"},
                )
                assert r1.status_code == 200
                r_replay = client.post(
                    f"/api/v1/devices/{device_id}/revoke",
                    headers={**BROWSER_HEADERS, "Idempotency-Key": revoke_key},
                    json={"reason": "decommission"},
                )
                assert r_replay.status_code == 200
                assert r_replay.json()["replayed"] is True

                r_mismatch = client.post(
                    f"/api/v1/devices/{device_id}/revoke",
                    headers={**BROWSER_HEADERS, "Idempotency-Key": revoke_key},
                    json={"reason": "compromise"},
                )
                assert r_mismatch.status_code == 409
                assert r_mismatch.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

                r_already = client.post(
                    f"/api/v1/devices/{device_id}/revoke",
                    headers={**BROWSER_HEADERS, "Idempotency-Key": str(uuid4())},
                    json={"reason": "decommission"},
                )
                assert r_already.status_code == 409
                assert r_already.json()["error"]["code"] == "DEVICE_ALREADY_REVOKED"
        finally:
            get_settings.cache_clear()
