"""Focused Stage 3.4 PR B tests: owner-managed device friendly names and append-only audit."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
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
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.agent_enrollment import reset_enrollment_rate_limiters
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
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import build_engine
from app.main import create_app
from app.models.enforcement import (
    DeviceCredentialAudit,
    DeviceManagementAudit,
    EnforcementDevice,
    EnforcementEnrollmentToken,
)
from app.repositories import enforcement_repository
from app.services import device_service, idempotency_service
from app.services.device_service import AuthenticatedDevice

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}


def _setup_app(
    tmp_path: Path,
    *,
    allow_trusted_local_services: bool = False,
) -> tuple[TestClient, str]:
    reset_enrollment_rate_limiters()
    db_path = tmp_path / "pr_b_rename.db"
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
    app = create_app(settings)

    @app.get("/api/v1/agent/_probe")
    def _agent_probe(
        device: Annotated[AuthenticatedDevice, Depends(require_authenticated_device)],
    ) -> dict[str, str]:
        return {"device_id": str(device.device_id)}

    return TestClient(app, base_url="http://127.0.0.1:8000"), db_url


def _enroll_device(
    client: TestClient,
    *,
    display_name: str = "Initial PC",
    replaces_device_id: str | None = None,
) -> dict[str, str]:
    engine = client.app.state.db_engine  # type: ignore[attr-defined]
    tok = device_service.create_enrollment_token(
        engine, created_by="owner", replaces_device_id=replaces_device_id
    )
    resp = client.post(
        "/api/v1/agent/enrollments",
        headers={"Host": "127.0.0.1:8000"},
        json={"enrollment_token": tok.enrollment_token, "display_name": display_name},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _sign_agent_request(
    device_id: str,
    secret_b64: str,
    method: str,
    path: str,
    body: bytes = b"",
) -> dict[str, str]:
    ts = int(utc_now().timestamp())
    nonce = b64url_encode(secrets.token_bytes(16))
    msg = build_canonical_hmac_message(
        method=method,
        raw_path=path.encode("ascii"),
        query_string=b"",
        timestamp=ts,
        nonce_b64=nonce,
        body=body,
    )
    sig = compute_hmac_signature(secret=decode_device_secret(secret_b64), message=msg)
    return {
        "Host": "127.0.0.1:8000",
        "X-Tymora-Device-Id": device_id,
        "X-Tymora-Timestamp": str(ts),
        "X-Tymora-Nonce": nonce,
        "X-Tymora-Signature": sig,
    }


def _snapshot_device(engine, device_id: str) -> dict[str, object]:
    with Session(engine) as s:
        d = s.get(EnforcementDevice, UUID(device_id))
        assert d is not None
        return {
            "id": d.id,
            "display_name": d.display_name,
            "status": d.status,
            "credential_ciphertext": bytes(d.credential_ciphertext),
            "credential_key_id": d.credential_key_id,
            "credential_version": d.credential_version,
            "replaced_device_id": d.replaced_device_id,
            "created_at": d.created_at,
            "revoked_at": d.revoked_at,
            "revoke_reason": d.revoke_reason,
            "target_version": d.target_version,
            "target_hash": d.target_hash,
        }


class TestDeviceFriendlyNameManagement:
    def test_rename_trims_writes_dedicated_audit_and_preserves_security_identity(
        self, tmp_path: Path
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            # Create an initial device, revoke it, and enroll a replacement to verify provenance stays intact.
            old_dev = _enroll_device(client, display_name="Old Box")
            client.post(
                f"/api/v1/devices/{old_dev['device_id']}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": "decommission"},
            )
            enrolled = _enroll_device(
                client, display_name="Initial PC", replaces_device_id=old_dev["device_id"]
            )
            device_id = enrolled["device_id"]
            before = _snapshot_device(engine, device_id)
            with Session(engine) as s:
                cred_audits_before = len(s.execute(select(DeviceCredentialAudit)).scalars().all())
                tokens_before = [
                    (t.id, t.redeemed_at, t.redeemed_device_id, t.replaces_device_id)
                    for t in s.execute(
                        select(EnforcementEnrollmentToken).order_by(EnforcementEnrollmentToken.created_at.asc())
                    ).scalars().all()
                ]

            idem_key = str(uuid4())
            resp = client.patch(
                f"/api/v1/devices/{device_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": idem_key},
                json={"display_name": "   My Windows PC   "},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json() == {
                "device_id": device_id,
                "display_name": "My Windows PC",
                "replayed": False,
            }

            after = _snapshot_device(engine, device_id)
            assert after["display_name"] == "My Windows PC"
            for unchanged_field in (
                "id",
                "status",
                "credential_ciphertext",
                "credential_key_id",
                "credential_version",
                "replaced_device_id",
                "created_at",
                "revoked_at",
                "revoke_reason",
                "target_version",
                "target_hash",
            ):
                assert after[unchanged_field] == before[unchanged_field]

            # DeviceCredentialAudit and enrollment token history untouched.
            with Session(engine) as s:
                assert len(s.execute(select(DeviceCredentialAudit)).scalars().all()) == cred_audits_before
                tokens_after = [
                    (t.id, t.redeemed_at, t.redeemed_device_id, t.replaces_device_id)
                    for t in s.execute(
                        select(EnforcementEnrollmentToken).order_by(EnforcementEnrollmentToken.created_at.asc())
                    ).scalars().all()
                ]
                assert tokens_after == tokens_before

                # Dedicated append-only DeviceManagementAudit created.
                audits = enforcement_repository.list_management_audits_for_device(s, UUID(device_id))
                assert len(audits) == 1
                audit = audits[0]
                assert audit.device_id == UUID(device_id)
                assert audit.action == "display_name_changed"
                assert audit.previous_display_name == "Initial PC"
                assert audit.new_display_name == "My Windows PC"
                assert audit.actor_reference == "owner"
                assert audit.idempotency_key == idem_key
                assert audit.created_at is not None

            # Existing HMAC secret still authenticates after rename.
            probe = client.get(
                "/api/v1/agent/_probe",
                headers=_sign_agent_request(device_id, enrolled["hmac_secret"], "GET", "/api/v1/agent/_probe"),
            )
            assert probe.status_code == 200
            assert probe.json() == {"device_id": device_id}

            # GET /api/v1/devices exposes the updated name with zero secret fields.
            listing = client.get("/api/v1/devices", headers=BROWSER_GET_HEADERS)
            assert listing.status_code == 200
            match = [d for d in listing.json()["devices"] if d["device_id"] == device_id][0]
            assert match["display_name"] == "My Windows PC"
            assert enrolled["hmac_secret"] not in listing.text

    def test_min_max_length_and_validation_errors(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            enrolled = _enroll_device(client, display_name="Start")
            device_id = enrolled["device_id"]

            # Min (1 char) and max (120 chars) valid names succeed.
            for valid_name in ("A", "  " + ("X" * 120) + "  "):
                r = client.patch(
                    f"/api/v1/devices/{device_id}/display-name",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                    json={"display_name": valid_name},
                )
                assert r.status_code == 200, r.text
                assert r.json()["display_name"] == valid_name.strip()

            # Invalid payloads rejected with 422.
            for bad_body in (
                {"display_name": ""},
                {"display_name": "   "},
                {"display_name": "Z" * 121},
                {"display_name": 123},
                {"display_name": "Valid", "extra": True},
                {},
            ):
                r = client.patch(
                    f"/api/v1/devices/{device_id}/display-name",
                    headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                    json=bad_body,
                )
                assert r.status_code == 422, f"Expected 422 for {bad_body!r}, got {r.status_code}"
                assert r.json()["error"]["code"] == "VALIDATION_ERROR"

            # Missing Idempotency-Key -> 400; invalid UUIDv4 key -> 422.
            r_missing_key = client.patch(
                f"/api/v1/devices/{device_id}/display-name",
                headers=BROWSER_MUT_HEADERS,
                json={"display_name": "No Key"},
            )
            assert r_missing_key.status_code == 400
            assert r_missing_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

            r_bad_key = client.patch(
                f"/api/v1/devices/{device_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": "not-a-uuid"},
                json={"display_name": "Bad Key"},
            )
            assert r_bad_key.status_code == 422

            # Unknown device -> 404 DEVICE_NOT_FOUND; malformed device UUID -> 422.
            r_missing_dev = client.patch(
                f"/api/v1/devices/{uuid4()}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"display_name": "Ghost"},
            )
            assert r_missing_dev.status_code == 404
            assert r_missing_dev.json()["error"]["code"] == "DEVICE_NOT_FOUND"

            r_bad_dev = client.patch(
                "/api/v1/devices/not-a-uuid/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"display_name": "BadUUID"},
            )
            assert r_bad_dev.status_code == 422

    @pytest.mark.parametrize("reason", ["decommission", "compromise"])
    def test_renaming_revoked_device_does_not_reactivate(
        self, tmp_path: Path, reason: str
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            enrolled = _enroll_device(client, display_name="Retired PC")
            device_id = enrolled["device_id"]
            rev = client.post(
                f"/api/v1/devices/{device_id}/revoke",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"reason": reason},
            )
            assert rev.status_code == 200
            before = _snapshot_device(engine, device_id)

            renamed = client.patch(
                f"/api/v1/devices/{device_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"display_name": f"Retired ({reason})"},
            )
            assert renamed.status_code == 200
            assert renamed.json()["display_name"] == f"Retired ({reason})"

            after = _snapshot_device(engine, device_id)
            assert after["status"] == "revoked"
            assert after["revoked_at"] == before["revoked_at"]
            assert after["revoke_reason"] == reason
            assert after["credential_ciphertext"] == before["credential_ciphertext"]
            assert after["credential_key_id"] == before["credential_key_id"]
            assert after["credential_version"] == before["credential_version"]

            with Session(engine) as s:
                audits = enforcement_repository.list_management_audits_for_device(s, UUID(device_id))
                assert len(audits) == 1
                assert audits[0].new_display_name == f"Retired ({reason})"

    def test_idempotency_replay_conflict_and_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev1 = _enroll_device(client, display_name="Desk")
            dev2 = _enroll_device(client, display_name="Laptop")
            d1_id, d2_id = dev1["device_id"], dev2["device_id"]

            idem_key = str(uuid4())
            r1 = client.patch(
                f"/api/v1/devices/{d1_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": idem_key},
                json={"display_name": "Studio Desk"},
            )
            assert r1.status_code == 200
            assert r1.json()["replayed"] is False

            # Same key + equivalent trimmed payload replays cleanly with zero duplicate audit.
            r_replay = client.patch(
                f"/api/v1/devices/{d1_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": idem_key},
                json={"display_name": "  Studio Desk  "},
            )
            assert r_replay.status_code == 200
            assert r_replay.json() == {
                "device_id": d1_id,
                "display_name": "Studio Desk",
                "replayed": True,
            }

            # Same key + different name -> 409 IDEMPOTENCY_KEY_CONFLICT.
            r_diff_name = client.patch(
                f"/api/v1/devices/{d1_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": idem_key},
                json={"display_name": "Other Desk"},
            )
            assert r_diff_name.status_code == 409
            assert r_diff_name.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            # Same key + different device -> 409 IDEMPOTENCY_KEY_CONFLICT.
            r_diff_dev = client.patch(
                f"/api/v1/devices/{d2_id}/display-name",
                headers={**BROWSER_MUT_HEADERS, "Idempotency-Key": idem_key},
                json={"display_name": "Studio Desk"},
            )
            assert r_diff_dev.status_code == 409
            assert r_diff_dev.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

            with Session(engine) as s:
                assert len(s.execute(select(DeviceManagementAudit)).scalars().all()) == 1

            # Inject failure during idempotency record store -> rolls back name AND audit atomically.
            def _boom(*_args, **_kwargs):
                raise RuntimeError("simulated persistence failure")

            monkeypatch.setattr(idempotency_service, "store_cached_response", _boom)
            with pytest.raises(RuntimeError, match="simulated persistence failure"):
                device_service.update_device_display_name(
                    engine,
                    device_id=d1_id,
                    display_name="Should Rollback",
                    idempotency_key=str(uuid4()),
                )

            with Session(engine) as s:
                dev_row = s.get(EnforcementDevice, UUID(d1_id))
                assert dev_row is not None and dev_row.display_name == "Studio Desk"
                assert len(s.execute(select(DeviceManagementAudit)).scalars().all()) == 1

    def test_concurrent_renames_same_key_and_distinct_keys_preserve_audit_consistency(
        self, tmp_path: Path
    ) -> None:
        client, db_url = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            enrolled = _enroll_device(client, display_name="Base PC")
            device_id = enrolled["device_id"]

            # 1. Competing requests with the SAME idempotency key across separate connections.
            workers = 4
            same_key = str(uuid4())
            engines_same = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier_same = Barrier(workers)

            def _same_key_attempt(idx: int) -> bool:
                we = engines_same[idx]
                barrier_same.wait()
                res = device_service.update_device_display_name(
                    we,
                    device_id=device_id,
                    display_name="Single Winner",
                    idempotency_key=same_key,
                )
                assert res.display_name == "Single Winner"
                return res.replayed

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    replayed_flags = list(pool.map(_same_key_attempt, range(workers)))
            finally:
                for we in engines_same:
                    we.dispose()

            assert replayed_flags.count(False) == 1
            assert replayed_flags.count(True) == workers - 1
            with Session(engine) as s:
                audits = enforcement_repository.list_management_audits_for_device(s, UUID(device_id))
                assert len(audits) == 1
                assert audits[0].previous_display_name == "Base PC"
                assert audits[0].new_display_name == "Single Winner"

            # 2. Competing requests with DISTINCT keys serialize cleanly into a contiguous chain.
            distinct_names = [f"Name-{i}" for i in range(workers)]
            base_time = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
            engines_diff = [build_engine(db_url, busy_timeout_ms=5000) for _ in range(workers)]
            barrier_diff = Barrier(workers)

            def _diff_key_attempt(idx: int) -> str:
                we = engines_diff[idx]
                barrier_diff.wait()
                res = device_service.update_device_display_name(
                    we,
                    device_id=device_id,
                    display_name=distinct_names[idx],
                    idempotency_key=str(uuid4()),
                    now_utc=base_time + timedelta(seconds=idx),
                )
                return res.display_name

            try:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    results = list(pool.map(_diff_key_attempt, range(workers)))
            finally:
                for we in engines_diff:
                    we.dispose()

            assert sorted(results) == sorted(distinct_names)
            with Session(engine) as s:
                audits = enforcement_repository.list_management_audits_for_device(s, UUID(device_id))
                assert len(audits) == 1 + workers
                dev_row = s.get(EnforcementDevice, UUID(device_id))
                assert dev_row is not None
                # Exact edge-balance invariant: transitions form a single chain from Base PC to final display_name.
                prev_c = Counter(a.previous_display_name for a in audits)
                new_c = Counter(a.new_display_name for a in audits)
                assert prev_c - new_c == Counter({"Base PC": 1})
                assert new_c - prev_c == Counter({dev_row.display_name: 1})

    def test_owner_route_security_and_csrf_enforced_with_trusted_local_enabled(
        self, tmp_path: Path
    ) -> None:
        client, _ = _setup_app(tmp_path, allow_trusted_local_services=True)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            enrolled = _enroll_device(client, display_name="Secure PC")
            device_id = enrolled["device_id"]
            path = f"/api/v1/devices/{device_id}/display-name"

            # Non-browser caller rejected even with X-Tymora-Request and trusted local services enabled.
            r_non_browser = client.patch(
                path,
                headers={
                    "Host": "127.0.0.1:8000",
                    REQUIRED_CUSTOM_HEADER: "1",
                    "Idempotency-Key": str(uuid4()),
                },
                json={"display_name": "Bypass Attempt"},
            )
            assert r_non_browser.status_code == 403
            assert r_non_browser.json()["error"]["code"] == "LOCAL_SERVICE_NOT_ENABLED"

            # Agent HMAC caller without browser headers rejected.
            agent_body = json.dumps({"display_name": "Agent Attempt"}).encode("utf-8")
            r_agent = client.patch(
                path,
                headers={
                    **_sign_agent_request(device_id, enrolled["hmac_secret"], "PATCH", path, body=agent_body),
                    "Content-Type": "application/json",
                    "Idempotency-Key": str(uuid4()),
                },
                content=agent_body,
            )
            assert r_agent.status_code == 403

            # Disallowed Origin rejected.
            r_origin = client.patch(
                path,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "https://evil.example",
                    REQUIRED_CUSTOM_HEADER: "1",
                    "Idempotency-Key": str(uuid4()),
                },
                json={"display_name": "Evil Origin"},
            )
            assert r_origin.status_code == 403
            assert r_origin.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"

            # Cross-site Sec-Fetch-Site rejected.
            r_site = client.patch(
                path,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": "http://127.0.0.1:5173",
                    "Sec-Fetch-Site": "cross-site",
                    REQUIRED_CUSTOM_HEADER: "1",
                    "Idempotency-Key": str(uuid4()),
                },
                json={"display_name": "Cross Site"},
            )
            assert r_site.status_code == 403
            assert r_site.json()["error"]["code"] == "CSRF_FAILED"

            # Missing X-Tymora-Request rejected.
            r_csrf = client.patch(
                path,
                headers={**BROWSER_GET_HEADERS, "Idempotency-Key": str(uuid4())},
                json={"display_name": "No CSRF"},
            )
            assert r_csrf.status_code == 403
            assert r_csrf.json()["error"]["code"] == "CSRF_FAILED"

            # OPTIONS preflight: disallowed origin -> 403, allowed origin -> 200.
            assert (
                client.options(
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "https://evil.example",
                        "Access-Control-Request-Method": "PATCH",
                    },
                ).status_code
                == 403
            )
            assert (
                client.options(
                    path,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://127.0.0.1:5173",
                        "Access-Control-Request-Method": "PATCH",
                    },
                ).status_code
                == 200
            )

            # None of the rejected requests modified the device or created an audit row.
            with Session(engine) as s:
                dev = s.get(EnforcementDevice, UUID(device_id))
                assert dev is not None and dev.display_name == "Secure PC"
                assert s.execute(select(DeviceManagementAudit)).scalars().all() == []
