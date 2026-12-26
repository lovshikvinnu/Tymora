"""Comprehensive unit, adversarial, and restart-recovery tests for Slice K reconciliation."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from tymora_agent.config import AgentConfig
from tymora_agent.logging_setup import close_logging, configure_logging
from tymora_agent.network.errors import TransportError
from tymora_agent.network.http_client import BackendHttpClient, RawHttpResponse
from tymora_agent.reconciliation import (
    EMPTY_TARGETS_SHA256,
    META_LAST_KRL_VERSION,
    META_LAST_RECONCILIATION_REASON,
    META_LAST_RECONCILIATION_STATUS,
    META_LAST_TARGET_HASH,
    META_LAST_TARGET_VERSION,
    reconcile_agent_state,
)
from tymora_agent.security import (
    LEASE_DOMAIN_SEPARATOR,
    KEY_REVOCATION_DOMAIN_SEPARATOR,
    SIGNING_CERT_DOMAIN_SEPARATOR,
    CredentialStore,
    DpapiProtector,
    PinnedTrustAnchor,
    canonicalize_jcs,
)
from tymora_agent.storage import AgentDatabase
from tymora_agent.storage.repository import (
    enqueue_outbox_report,
    get_metadata,
    list_journal_entries,
)

NOW = datetime(2026, 12, 26, 13, 0, 0, tzinfo=timezone.utc)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class _StubDpapi:
    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        return b"S:" + bytes(b ^ 0x5A for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        return bytes(b ^ 0x5A for b in ciphertext[2:])


def _make_krl(
    root_priv: Ed25519PrivateKey,
    *,
    list_version: int = 1,
    revoked_kids: list[str] | None = None,
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
) -> dict:
    rev = {
        "schema_version": 1,
        "list_version": list_version,
        "issued_at": _iso_z(issued_at or (NOW - timedelta(minutes=5))),
        "expires_at": _iso_z(expires_at or (NOW + timedelta(hours=12))),
        "revoked_kids": list(revoked_kids) if revoked_kids is not None else [],
    }
    sig = _b64u(root_priv.sign(KEY_REVOCATION_DOMAIN_SEPARATOR + canonicalize_jcs(rev)))
    return {"revocation_list": rev, "root_signature": sig}


def _make_signed_lease(
    root_priv: Ed25519PrivateKey,
    online_priv: Ed25519PrivateKey,
    *,
    device_id: str,
    session_id: str,
    lease_id: str,
    target_hash: str,
    kid: str = "signing-v1",
    seq: int = 1,
    authorized_seconds: int = 60,
    entitlement_type: str = "wallet",
    extension_authorization_id: str | None = None,
) -> tuple[dict, dict]:
    issued = NOW - timedelta(seconds=5)
    expires = NOW + timedelta(seconds=authorized_seconds - 5)
    cert = {
        "schema_version": 1,
        "kid": kid,
        "algorithm": "Ed25519",
        "public_key": _b64u(online_priv.public_key().public_bytes_raw()),
        "not_before": _iso_z(NOW - timedelta(hours=1)),
        "not_after": _iso_z(NOW + timedelta(days=30)),
    }
    cert_sig = _b64u(root_priv.sign(SIGNING_CERT_DOMAIN_SEPARATOR + canonicalize_jcs(cert)))
    payload = {
        "authorized_seconds": authorized_seconds,
        "contract_version": 1,
        "device_id": device_id,
        "entertainment_session_id": session_id,
        "entitlement_type": entitlement_type,
        "expires_at": _iso_z(expires),
        "extension_authorization_id": extension_authorization_id,
        "issued_at": _iso_z(issued),
        "kid": kid,
        "lease_id": lease_id,
        "policy_snapshot_hash": hashlib.sha256(b'{"max_lease_seconds":900}').hexdigest(),
        "sequence_number": seq,
        "target_snapshot_hash": target_hash,
    }
    sig = _b64u(online_priv.sign(LEASE_DOMAIN_SEPARATOR + canonicalize_jcs(payload)))
    contract = {
        "payload": payload,
        "signature": sig,
        "signing_certificate": {"certificate": cert, "root_signature": cert_sig},
    }
    lease_meta = {
        "lease_id": lease_id,
        "entertainment_session_id": session_id,
        "device_id": device_id,
        "sequence_number": seq,
        "entitlement_type": entitlement_type,
        "authorized_seconds": authorized_seconds,
        "status": "active",
        "issued_at": _iso_z(issued),
        "expires_at": _iso_z(expires),
        "target_snapshot_id": None,
        "target_snapshot_hash": target_hash,
        "signing_key_id": kid,
        "contract_version": 1,
        "extension_authorization_id": extension_authorization_id,
    }
    return lease_meta, contract


def _make_state_payload(
    *,
    device_id: str,
    krl: dict,
    target_version: int = 0,
    target_hash: str | None = None,
    canonical_json: str = "[]",
    snapshot_id: str | None = None,
    effective_target_keys: list[str] | None = None,
    items: list[dict] | None = None,
    exclusions: list[dict] | None = None,
    session: dict | None = None,
    current_lease: dict | None = None,
    active_command: dict | None = None,
    server_time: datetime | None = None,
    device_status: str = "active",
) -> dict:
    t_hash = target_hash if target_hash is not None else EMPTY_TARGETS_SHA256
    return {
        "device": {
            "device_id": device_id,
            "display_name": "Lovshik PC",
            "status": device_status,
            "target_version": target_version,
            "target_hash": t_hash,
            "last_seen_at": _iso_z(NOW),
        },
        "session": session,
        "current_lease": current_lease,
        "active_command_summary": active_command,
        "targets": {
            "target_version": target_version,
            "target_hash": t_hash,
            "snapshot_id": snapshot_id,
            "canonical_json": canonical_json,
            "effective_target_keys": effective_target_keys if effective_target_keys is not None else [],
            "items": items if items is not None else [],
        },
        "target_exclusions": exclusions if exclusions is not None else [],
        "key_revocation_list": krl,
        "entitlement": {
            "available_wallet_seconds": 600,
            "reserved_wallet_seconds": 0,
            "has_active_extension_authorization": False,
            "extension_remaining_exposure_seconds": 0,
            "max_lease_seconds": 900,
        },
        "server_time": _iso_z(server_time or NOW),
    }


def _json_resp(status: int, obj: dict) -> RawHttpResponse:
    return RawHttpResponse(
        status_code=status,
        headers={"content-type": "application/json"},
        body=json.dumps(obj).encode("utf-8"),
    )


def _setup_agent(tmp_path: Path, *, device_id: str | None = None, secret: bytes | None = None):
    agent_dir = tmp_path / "agent"
    cfg = AgentConfig.from_data_dir(agent_dir)
    logger, _h = configure_logging(cfg)
    db = AgentDatabase(cfg.db_path, enforce_windows_acl=False)
    db.initialize()
    store = CredentialStore(
        cfg.data_dir,
        protector=DpapiProtector(api=_StubDpapi()),
        enforce_windows_acl=False,
    )
    did = device_id or str(uuid4())
    sec = secret or os.urandom(32)
    store.save_credential(device_id=did, hmac_secret=sec, display_name="PC")
    return cfg, logger, db, store, did, sec


def test_reconcile_clean_targets_exclusions_lease_and_restart_persistence(tmp_path: Path) -> None:
    root_priv = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())
    cfg, logger, db, store, did, sec = _setup_agent(tmp_path)
    try:
        t1_id, t2_id = str(uuid4()), str(uuid4())
        canonical_entries = [
            {"display_name": "Alpha", "force_terminate": False, "target_key": "alpha.exe"}
        ]
        canonical_json = canonicalize_jcs(canonical_entries).decode("utf-8")
        t_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        snap_id = str(uuid4())
        krl_v2 = _make_krl(root_priv, list_version=2, revoked_kids=[])
        session_id = str(uuid4())
        lease_id = str(uuid4())
        lease_meta, contract = _make_signed_lease(
            root_priv,
            online_priv,
            device_id=did,
            session_id=session_id,
            lease_id=lease_id,
            target_hash=t_hash,
        )
        lease_meta["target_snapshot_id"] = snap_id
        session_obj = {
            "id": session_id,
            "device_id": did,
            "status": "active",
            "started_at": _iso_z(NOW - timedelta(minutes=2)),
            "paused_at": None,
            "total_active_seconds": 30,
            "credits_deducted_seconds": 30,
        }
        items = [
            {"target_id": t1_id, "target_key": "alpha.exe", "display_name": "Alpha", "enabled": True, "force_terminate": False, "effectively_excluded": False},
            {"target_id": t2_id, "target_key": "beta.exe", "display_name": "Beta", "enabled": True, "force_terminate": False, "effectively_excluded": True},
        ]
        exclusions = [
            {
                "exclusion_id": str(uuid4()),
                "target_id": t2_id,
                "target_key": "beta.exe",
                "target_display_name": "Beta",
                "status": "active",
                "duration_seconds": 1800,
                "requested_at": _iso_z(NOW - timedelta(minutes=10)),
                "effective_at": _iso_z(NOW - timedelta(minutes=10)),
                "expires_at": _iso_z(NOW + timedelta(minutes=20)),
                "restoration_requested_at": None,
                "restoration_reason": None,
                "remaining_seconds": 1200,
                "effectively_excluded": True,
                "expiry_elapsed": False,
            }
        ]
        state_obj = _make_state_payload(
            device_id=did,
            krl=krl_v2,
            target_version=1,
            target_hash=t_hash,
            canonical_json=canonical_json,
            snapshot_id=snap_id,
            effective_target_keys=["alpha.exe"],
            items=items,
            exclusions=exclusions,
            session=session_obj,
            current_lease=lease_meta,
        )
        client = BackendHttpClient(
            "https://hub.example.com",
            transport=lambda *_a: _json_resp(200, state_obj),
        )

        # Without signed lease contract: fails closed into recovering.
        o_missing = reconcile_agent_state(
            credential_store=store,
            http_client=client,
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_missing.status == "recovering"
        assert o_missing.reason_code == "LEASE_CONTRACT_REQUIRED"
        assert o_missing.unverified_active_lease is True
        assert o_missing.health_state == "recovering"

        # With valid signed lease contract: reconciled (still health_state='recovering' in Batch 03).
        o_ok = reconcile_agent_state(
            credential_store=store,
            http_client=client,
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
            signed_lease_contract=contract,
        )
        assert o_ok.status == "reconciled"
        assert o_ok.reason_code == "OK"
        assert o_ok.health_state == "recovering"
        assert o_ok.verified_lease is not None and o_ok.verified_lease.lease_id == lease_id
        assert o_ok.verified_krl is not None and o_ok.verified_krl.list_version == 2
        assert get_metadata(db.get_connection(), META_LAST_KRL_VERSION) == "2"
        assert get_metadata(db.get_connection(), META_LAST_TARGET_VERSION) == "1"
        assert get_metadata(db.get_connection(), META_LAST_TARGET_HASH) == t_hash
        assert get_metadata(db.get_connection(), META_LAST_RECONCILIATION_STATUS) == "reconciled"
        assert get_metadata(db.get_connection(), META_LAST_RECONCILIATION_REASON) == "OK"

        # Restart simulation: close and reopen DB, send rolled-back KRL v1 -> rejected!
        db.close()
        db2 = AgentDatabase(cfg.db_path, enforce_windows_acl=False)
        db2.initialize()
        krl_v1 = _make_krl(root_priv, list_version=1)
        rolled_back_state = _make_state_payload(
            device_id=did,
            krl=krl_v1,
            target_version=1,
            target_hash=t_hash,
            canonical_json=canonical_json,
            snapshot_id=snap_id,
            effective_target_keys=["alpha.exe"],
            items=items,
            exclusions=exclusions,
        )
        rb_client = BackendHttpClient(
            "https://hub.example.com",
            transport=lambda *_a: _json_resp(200, rolled_back_state),
        )
        o_rb = reconcile_agent_state(
            credential_store=store,
            http_client=rb_client,
            database=db2,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_rb.status == "needs_attention"
        assert o_rb.reason_code == "KRL_ROLLBACK_REJECTED"
        assert o_rb.health_state == "needs_attention"
        assert get_metadata(db2.get_connection(), META_LAST_KRL_VERSION) == "2"
        assert len(list_journal_entries(db2.get_connection())) == 3
        db2.close()
    finally:
        if db.is_open:
            db.close()
        close_logging(logger)

    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert sec.hex() not in log_text


def test_reconcile_adversarial_failures_and_fail_closed_states(tmp_path: Path) -> None:
    root_priv = Ed25519PrivateKey.generate()
    wrong_root = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())
    cfg, logger, db, store, did, sec = _setup_agent(tmp_path)
    try:
        # 1. Backend unreachable -> recovering (never crashes, never invents state).
        def _boom(*_a):
            raise TransportError("offline")

        o_down = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=_boom),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_down.status == "recovering"
        assert o_down.reason_code == "BACKEND_UNREACHABLE"

        # 2. 401 auth failure and 403 DEVICE_REVOKED -> needs_attention.
        o_401 = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient(
                "https://hub.example.com",
                transport=lambda *_a: _json_resp(401, {"error": {"code": "UNAUTHORIZED", "message": "bad sig"}}),
            ),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_401.status == "needs_attention" and o_401.reason_code == "AUTH_FAILED"

        o_rev = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient(
                "https://hub.example.com",
                transport=lambda *_a: _json_resp(403, {"error": {"code": "DEVICE_REVOKED", "message": "revoked"}}),
            ),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_rev.status == "needs_attention" and o_rev.reason_code == "DEVICE_REVOKED"

        # 3. Clock skew exceeded -> needs_attention.
        skewed = _make_state_payload(
            device_id=did,
            krl=_make_krl(root_priv),
            server_time=NOW + timedelta(seconds=120),
        )
        o_skew = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, skewed)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_skew.status == "needs_attention" and o_skew.reason_code == "CLOCK_SKEW_EXCEEDED"

        # 4. Wrong-root-signed KRL -> needs_attention.
        bad_krl = _make_state_payload(device_id=did, krl=_make_krl(wrong_root))
        o_krl = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, bad_krl)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_krl.status == "needs_attention" and o_krl.reason_code == "INVALID_KRL"

        # 5. Tampered canonical target snapshot -> needs_attention.
        bad_target = _make_state_payload(
            device_id=did,
            krl=_make_krl(root_priv),
            target_version=1,
            target_hash=hashlib.sha256(b"tampered").hexdigest(),
            canonical_json='[{"display_name":"A","force_terminate":false,"target_key":"a.exe"}]',
            snapshot_id=str(uuid4()),
            effective_target_keys=["a.exe"],
            items=[{"target_id": str(uuid4()), "target_key": "a.exe", "display_name": "A", "enabled": True, "force_terminate": False, "effectively_excluded": False}],
        )
        o_tgt = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, bad_target)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_tgt.status == "needs_attention" and o_tgt.reason_code == "INVALID_TARGET_SNAPSHOT"

        # 6. Extra schema field -> needs_attention (INVALID_STATE_SCHEMA).
        extra = _make_state_payload(device_id=did, krl=_make_krl(root_priv))
        extra["unexpected"] = 123
        o_schema = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, extra)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_schema.status == "needs_attention" and o_schema.reason_code == "INVALID_STATE_SCHEMA"

        # 7. Revoked lease signing key -> needs_attention AND KRL version advances!
        sid = str(uuid4())
        lid = str(uuid4())
        lease_meta, contract = _make_signed_lease(
            root_priv, online_priv, device_id=did, session_id=sid, lease_id=lid,
            target_hash=EMPTY_TARGETS_SHA256, kid="revoked-k1"
        )
        rev_krl = _make_krl(root_priv, list_version=5, revoked_kids=["revoked-k1"])
        rev_state = _make_state_payload(
            device_id=did,
            krl=rev_krl,
            session={
                "id": sid, "device_id": did, "status": "active",
                "started_at": _iso_z(NOW), "paused_at": None,
                "total_active_seconds": 0, "credits_deducted_seconds": None,
            },
            current_lease=lease_meta,
        )
        o_rev_key = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, rev_state)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
            signed_lease_contract=contract,
        )
        assert o_rev_key.status == "needs_attention" and o_rev_key.reason_code == "SIGNING_KEY_REVOKED"
        assert get_metadata(db.get_connection(), META_LAST_KRL_VERSION) == "5"

        # 8. Unsettled missing lease & recovery_required command -> needs_attention.
        unsettled = {**lease_meta, "signing_key_id": "ok-k1", "status": "unsettled_missing"}
        unsettled_state = _make_state_payload(
            device_id=did,
            krl=_make_krl(root_priv, list_version=5),
            session={
                "id": sid, "device_id": did, "status": "active",
                "started_at": _iso_z(NOW), "paused_at": None,
                "total_active_seconds": 0, "credits_deducted_seconds": None,
            },
            current_lease=unsettled,
        )
        o_unsettled = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, unsettled_state)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_unsettled.status == "needs_attention" and o_unsettled.reason_code == "LEASE_UNSETTLED_MISSING"

        cmd_state = _make_state_payload(
            device_id=did,
            krl=_make_krl(root_priv, list_version=5),
            session={
                "id": sid, "device_id": did, "status": "active",
                "started_at": _iso_z(NOW), "paused_at": None,
                "total_active_seconds": 0, "credits_deducted_seconds": None,
            },
            active_command={
                "command_id": str(uuid4()), "command_type": "pause",
                "status": "recovery_required", "lease_id": lid, "sequence_number": 1,
            },
        )
        o_cmd = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, cmd_state)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_cmd.status == "needs_attention" and o_cmd.reason_code == "COMMAND_RECOVERY_REQUIRED"

        # 9. Pending local outbox report -> recovering (never deleted or altered!).
        pending_lid = str(uuid4())
        with db.immediate_transaction() as conn:
            enqueue_outbox_report(
                conn,
                lease_id=pending_lid,
                idempotency_key=str(uuid4()),
                request_body='{"reported_active_seconds":10}',
                created_at=_iso_z(NOW),
            )
        idle_ok = _make_state_payload(device_id=did, krl=_make_krl(root_priv, list_version=5))
        o_outbox = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, idle_ok)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_outbox.status == "recovering"
        assert o_outbox.reason_code == "PENDING_OUTBOX_REPORTS"
        assert o_outbox.pending_outbox_lease_ids == (pending_lid,)

        # 10. Leftover credential backup blocks reconciliation fail-closed.
        bak = cfg.data_dir / f".{store.path.name}.bak-{uuid4().hex}"
        bak.write_bytes(store.path.read_bytes())
        o_bak = reconcile_agent_state(
            credential_store=store,
            http_client=BackendHttpClient("https://hub.example.com", transport=lambda *_a: _json_resp(200, idle_ok)),
            database=db,
            trust_anchor=anchor,
            now_utc=NOW,
        )
        assert o_bak.status == "needs_attention"
        assert o_bak.reason_code == "CREDENTIAL_UNAVAILABLE"

        # No wallet or debt tables exist in local agent SQLite.
        tables = {
            r[0] for r in db.get_connection().execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert not any("wallet" in t or "debt" in t or "credit" in t for t in tables)
    finally:
        db.close()
        close_logging(logger)

    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert sec.hex() not in log_text
