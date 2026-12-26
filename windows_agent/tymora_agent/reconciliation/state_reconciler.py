"""Fail-closed backend state reconciliation and startup recovery (Slice K).

Never estimates missing usage, invents lease time, creates wallet/debt state locally,
or trusts an unverified HTTP response. Persists only non-secret reconciliation metadata
and append-only recovery journal records in the local SQLite store.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any

from tymora_agent.network.errors import (
    AuthenticationError,
    DeviceRevokedError,
    HttpStatusError,
    MalformedResponseError,
    NetworkError,
    RedirectRejectedError,
    ResponseTooLargeError,
    TransportError,
)
from tymora_agent.network.http_client import BackendHttpClient
from tymora_agent.reconciliation.models import (
    AgentStateSnapshot,
    AgentTargetsSnapshot,
    ReconciliationOutcome,
    StateValidationError,
    parse_agent_state,
)
from tymora_agent.security.credential_store import CredentialStore, CredentialStoreError
from tymora_agent.security.ed25519_verify import (
    KeyRevokedError,
    PinnedTrustAnchor,
    RevocationListError,
    VerificationError,
    VerifiedKeyRevocationList,
    VerifiedLeaseContract,
    verify_key_revocation_list_envelope,
    verify_signed_lease_contract,
)
from tymora_agent.security.jcs import (
    JCSSerializationError,
    canonicalize_jcs,
    loads_json_strict,
)
from tymora_agent.storage.database import AgentDatabase
from tymora_agent.storage.repository import (
    append_journal_entry,
    get_metadata,
    set_metadata,
    utc_now_iso,
)

EMPTY_TARGETS_SHA256 = hashlib.sha256(b"[]").hexdigest()
DEFAULT_MAX_CLOCK_SKEW_SECONDS = 60

META_LAST_KRL_VERSION = "last_verified_krl_version"
META_LAST_RECONCILED_AT = "last_reconciled_at"
META_LAST_RECONCILIATION_STATUS = "last_reconciliation_status"
META_LAST_RECONCILIATION_REASON = "last_reconciliation_reason"
META_LAST_TARGET_VERSION = "last_reconciled_target_version"
META_LAST_TARGET_HASH = "last_reconciled_target_hash"
META_RECONCILED_DEVICE_ID = "reconciled_device_id"
META_RECONCILED_SESSION_ID = "reconciled_session_id"

_CANONICAL_TARGET_ENTRY_KEYS = frozenset({"display_name", "force_terminate", "target_key"})


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("now_utc must be timezone-aware UTC.")
    return dt.astimezone(timezone.utc)


def _utf16_sort_key(text: str) -> bytes:
    return text.encode("utf-16-be", errors="strict")


def verify_canonical_targets_snapshot(
    targets: AgentTargetsSnapshot,
    *,
    device_target_version: int,
    device_target_hash: str,
) -> None:
    """Verify canonical JCS target snapshot bytes, SHA-256 hash, and effective key agreement."""
    if targets.target_version != device_target_version:
        raise StateValidationError("targets.target_version does not match device.target_version.")
    if targets.target_hash != device_target_hash:
        raise StateValidationError("targets.target_hash does not match device.target_hash.")

    if targets.target_version == 0:
        if targets.snapshot_id is not None:
            raise StateValidationError("target_version=0 must have snapshot_id=null.")
        if targets.canonical_json != "[]" or targets.target_hash != EMPTY_TARGETS_SHA256:
            raise StateValidationError(
                "target_version=0 does not match canonical empty target snapshot."
            )
    else:
        if targets.snapshot_id is None:
            raise StateValidationError("target_version > 0 requires a non-null snapshot_id.")

    raw_bytes = targets.canonical_json.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest != targets.target_hash:
        raise StateValidationError("Canonical target snapshot SHA-256 does not match target_hash.")

    try:
        parsed = loads_json_strict(targets.canonical_json)
    except (json.JSONDecodeError, JCSSerializationError) as exc:
        raise StateValidationError(
            f"targets.canonical_json is not valid unambiguous JSON ({type(exc).__name__})."
        ) from exc
    if not isinstance(parsed, list):
        raise StateValidationError("targets.canonical_json must be a JSON array.")
    try:
        recanon = canonicalize_jcs(parsed)
    except JCSSerializationError as exc:
        raise StateValidationError(f"targets.canonical_json is not valid RFC 8785 JCS: {exc}") from exc
    if recanon != raw_bytes:
        raise StateValidationError("targets.canonical_json is not canonically JCS-encoded.")

    seen_snapshot_keys: set[str] = set()
    snapshot_keys: list[str] = []
    for idx, entry in enumerate(parsed):
        if not isinstance(entry, Mapping) or set(entry.keys()) != _CANONICAL_TARGET_ENTRY_KEYS:
            raise StateValidationError(f"Canonical target snapshot entry[{idx}] has invalid keys.")
        key = entry["target_key"]
        name = entry["display_name"]
        force = entry["force_terminate"]
        if not isinstance(key, str) or not key.strip():
            raise StateValidationError(f"Canonical target snapshot entry[{idx}] has invalid target_key.")
        if not isinstance(name, str) or not name.strip():
            raise StateValidationError(f"Canonical target snapshot entry[{idx}] has invalid display_name.")
        if not isinstance(force, bool):
            raise StateValidationError(f"Canonical target snapshot entry[{idx}] force_terminate must be bool.")
        low = key.lower()
        if low in seen_snapshot_keys:
            raise StateValidationError("Canonical target snapshot contains duplicate target_key.")
        seen_snapshot_keys.add(low)
        snapshot_keys.append(key)

    expected_sorted_snapshot = sorted(snapshot_keys, key=_utf16_sort_key)
    if snapshot_keys != expected_sorted_snapshot:
        raise StateValidationError("Canonical target snapshot entries are not UTF-16 sorted.")

    expected_effective = sorted(
        (item.target_key for item in targets.items if item.enabled and not item.effectively_excluded),
        key=_utf16_sort_key,
    )
    if list(targets.effective_target_keys) != expected_effective:
        raise StateValidationError("targets.effective_target_keys disagrees with targets.items.")
    if expected_effective != expected_sorted_snapshot:
        raise StateValidationError(
            "targets.effective_target_keys disagrees with canonical target snapshot."
        )


def _list_unresolved_outbox_lease_ids(database: AgentDatabase) -> tuple[str, ...]:
    conn = database.get_connection()
    rows = conn.execute(
        "SELECT lease_id FROM report_outbox WHERE status IN ('pending', 'needs_attention') "
        "ORDER BY created_at ASC, lease_id ASC"
    ).fetchall()
    return tuple(str(r["lease_id"]) for r in rows)


def _read_stored_krl_version(database: AgentDatabase) -> int | None:
    raw = get_metadata(database.get_connection(), META_LAST_KRL_VERSION)
    if raw is None:
        return None
    try:
        val = int(raw)
    except ValueError:
        return None
    return val if val >= 1 else None


def _persist_reconciliation_record(
    database: AgentDatabase,
    *,
    status: str,
    reason_code: str,
    reference_id: str | None,
    details: dict[str, Any],
    now_iso: str,
    advance_krl_version: int | None = None,
    state: AgentStateSnapshot | None = None,
) -> None:
    journal_state = (
        "resolved"
        if status == "reconciled"
        else ("needs_attention" if status == "needs_attention" else "reconciling")
    )
    with database.immediate_transaction() as conn:
        set_metadata(conn, key=META_LAST_RECONCILED_AT, value=now_iso, updated_at=now_iso)
        set_metadata(conn, key=META_LAST_RECONCILIATION_STATUS, value=status, updated_at=now_iso)
        set_metadata(conn, key=META_LAST_RECONCILIATION_REASON, value=reason_code, updated_at=now_iso)
        if advance_krl_version is not None:
            current_raw = get_metadata(conn, META_LAST_KRL_VERSION)
            current_ver = int(current_raw) if (current_raw is not None and current_raw.isdigit()) else 0
            if advance_krl_version >= current_ver:
                set_metadata(
                    conn,
                    key=META_LAST_KRL_VERSION,
                    value=str(advance_krl_version),
                    updated_at=now_iso,
                )
        if state is not None and status != "needs_attention":
            set_metadata(
                conn,
                key=META_RECONCILED_DEVICE_ID,
                value=state.device.device_id,
                updated_at=now_iso,
            )
            set_metadata(
                conn,
                key=META_LAST_TARGET_VERSION,
                value=str(state.targets.target_version),
                updated_at=now_iso,
            )
            set_metadata(
                conn,
                key=META_LAST_TARGET_HASH,
                value=state.targets.target_hash,
                updated_at=now_iso,
            )
            set_metadata(
                conn,
                key=META_RECONCILED_SESSION_ID,
                value=state.session.id if state.session is not None else "",
                updated_at=now_iso,
            )
        append_journal_entry(
            conn,
            event_type="state_reconciliation",
            state=journal_state,
            reference_id=reference_id,
            details_json=json.dumps({"reason_code": reason_code, **details}, separators=(",", ":")),
            created_at=now_iso,
        )


def _fail_and_record(
    database: AgentDatabase,
    *,
    status: str,
    reason_code: str,
    detail: str,
    now_iso: str,
    reference_id: str | None = None,
    pending_outbox: tuple[str, ...] = (),
    advance_krl_version: int | None = None,
    state: AgentStateSnapshot | None = None,
    verified_krl: VerifiedKeyRevocationList | None = None,
) -> ReconciliationOutcome:
    health_state = "needs_attention" if status == "needs_attention" else "recovering"
    _persist_reconciliation_record(
        database,
        status=status,
        reason_code=reason_code,
        reference_id=reference_id,
        details={"detail": detail, "pending_outbox_count": len(pending_outbox)},
        now_iso=now_iso,
        advance_krl_version=advance_krl_version,
        state=state,
    )
    logging.getLogger("tymora_agent").warning(
        "event=state_reconciliation status=%s reason_code=%s",
        status,
        reason_code,
    )
    return ReconciliationOutcome(
        status=status,  # type: ignore[arg-type]
        reason_code=reason_code,
        detail=detail,
        health_state=health_state,  # type: ignore[arg-type]
        state=state,
        verified_krl=verified_krl,
        pending_outbox_lease_ids=pending_outbox,
    )


def reconcile_agent_state(
    *,
    credential_store: CredentialStore,
    http_client: BackendHttpClient,
    database: AgentDatabase,
    trust_anchor: PinnedTrustAnchor,
    now_utc: datetime | None = None,
    max_clock_skew_seconds: int = DEFAULT_MAX_CLOCK_SKEW_SECONDS,
    signed_lease_contract: Mapping[str, Any] | None = None,
) -> ReconciliationOutcome:
    """Fetch, cryptographically verify, and reconcile backend state into local agent storage.

    Note: ``health_state`` never reports ``'healthy'`` in Batch 03 because process discovery,
    monitoring, and enforcement are not yet implemented; clean reconciliation reports
    ``status='reconciled'`` with ``health_state='recovering'``.
    """
    if max_clock_skew_seconds < 0:
        raise ValueError("max_clock_skew_seconds must be non-negative.")
    resolved_now = _ensure_utc(now_utc)
    now_iso = resolved_now.isoformat().replace("+00:00", "Z") if now_utc is not None else utc_now_iso()
    pending_outbox = _list_unresolved_outbox_lease_ids(database)

    # 1. Load device credential (fails closed on missing/corrupt/leftover-backup states).
    try:
        credential = credential_store.load_credential()
    except CredentialStoreError as exc:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="CREDENTIAL_UNAVAILABLE",
            detail=f"Local device credential cannot be loaded ({type(exc).__name__}).",
            now_iso=now_iso,
            pending_outbox=pending_outbox,
        )

    stored_krl_version = _read_stored_krl_version(database)

    # 2. Fetch authenticated GET /api/v1/agent/state.
    try:
        raw_state = http_client.get_agent_state(credential)
    except DeviceRevokedError:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="DEVICE_REVOKED",
            detail="Backend reports this device credential has been revoked.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )
    except AuthenticationError:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="AUTH_FAILED",
            detail="Backend rejected device HMAC authentication.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )
    except TransportError:
        return _fail_and_record(
            database,
            status="recovering",
            reason_code="BACKEND_UNREACHABLE",
            detail="Backend is temporarily unreachable; failing closed until reconciled.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )
    except (RedirectRejectedError, ResponseTooLargeError, MalformedResponseError, HttpStatusError, NetworkError) as exc:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="INVALID_BACKEND_RESPONSE",
            detail=f"Backend state fetch failed ({type(exc).__name__}).",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )

    # 3. Strict response-schema validation.
    try:
        state = parse_agent_state(raw_state)
    except StateValidationError as exc:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="INVALID_STATE_SCHEMA",
            detail=str(exc),
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )

    # 4. Device identity & status check.
    if state.device.device_id != credential.device_id:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="DEVICE_MISMATCH",
            detail="Backend state device_id does not match enrolled local credential.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )
    if state.device.status != "active":
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="DEVICE_REVOKED",
            detail="Backend state reports device status is not active.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )

    # 5. Clock skew sanity check.
    skew = abs((state.server_time - resolved_now).total_seconds())
    if skew > max_clock_skew_seconds:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="CLOCK_SKEW_EXCEEDED",
            detail=f"Server/local UTC clock skew ({skew:.1f}s) exceeds limit ({max_clock_skew_seconds}s).",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )

    # 6. Verify root-signed KRL against pinned offline trust anchor (reject rollback & expiry).
    try:
        verified_krl = verify_key_revocation_list_envelope(
            trust_anchor=trust_anchor,
            envelope=state.key_revocation_list_envelope,
            now_utc=resolved_now,
            min_list_version=stored_krl_version,
        )
    except RevocationListError as exc:
        code = "KRL_ROLLBACK_REJECTED" if "rollback" in str(exc).lower() else "INVALID_KRL"
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code=code,
            detail=str(exc),
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )
    except VerificationError as exc:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="INVALID_KRL",
            detail=str(exc),
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
        )

    # 7. Verify canonical target snapshot hash, JCS bytes, and exclusion consistency.
    try:
        verify_canonical_targets_snapshot(
            state.targets,
            device_target_version=state.device.target_version,
            device_target_hash=state.device.target_hash,
        )
        items_by_id = {item.target_id: item for item in state.targets.items}
        for excl in state.target_exclusions:
            if excl.target_id in items_by_id:
                if items_by_id[excl.target_id].effectively_excluded != excl.effectively_excluded:
                    raise StateValidationError(
                        "target_exclusions effectively_excluded disagrees with targets.items."
                    )
    except StateValidationError as exc:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="INVALID_TARGET_SNAPSHOT",
            detail=str(exc),
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
            advance_krl_version=verified_krl.list_version,
            verified_krl=verified_krl,
        )

    # 8. Cross-field session / lease / command consistency checks.
    if state.session is not None and state.session.device_id != credential.device_id:
        return _fail_and_record(
            database,
            status="needs_attention",
            reason_code="SESSION_DEVICE_MISMATCH",
            detail="Backend session is not bound to this device.",
            now_iso=now_iso,
            reference_id=credential.device_id,
            pending_outbox=pending_outbox,
            advance_krl_version=verified_krl.list_version,
            verified_krl=verified_krl,
        )

    if state.current_lease is not None:
        if state.session is None or state.current_lease.entertainment_session_id != state.session.id:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="LEASE_SESSION_MISMATCH",
                detail="current_lease does not match active backend session.",
                now_iso=now_iso,
                reference_id=state.current_lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if state.current_lease.device_id != credential.device_id:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="LEASE_DEVICE_MISMATCH",
                detail="current_lease is not bound to this device.",
                now_iso=now_iso,
                reference_id=state.current_lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if state.current_lease.status in ("active", "unsettled_missing") and (
            state.session.status != "active"
        ):
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="LEASE_SESSION_STATUS_MISMATCH",
                detail=f"Unsettled lease ({state.current_lease.status}) incompatible with session status {state.session.status!r}.",
                now_iso=now_iso,
                reference_id=state.current_lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if (
            state.current_lease.signing_key_id is not None
            and state.current_lease.signing_key_id in verified_krl.revoked_kids
        ):
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="SIGNING_KEY_REVOKED",
                detail=f"Current lease signing key is revoked by KRL v{verified_krl.list_version}.",
                now_iso=now_iso,
                reference_id=state.current_lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if state.current_lease.status == "unsettled_missing":
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="LEASE_UNSETTLED_MISSING",
                detail="Backend reports an unsettled_missing lease requiring recovery.",
                now_iso=now_iso,
                reference_id=state.current_lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
                state=state,
            )

    # Validate unresolved command bindings against frozen Stage 3.3 semantics (ADR-010):
    # - Command sequence_number is per-session command sequence (independent of lease sequence_number).
    # - An unresolved command requires an active session (paused/completed sessions cannot hold one).
    # - If current_lease is present, command.lease_id MUST equal current_lease.lease_id.
    # - Zero-lease commands (command.lease_id=None) are valid ONLY when current_lease is None.
    if state.active_command_summary is not None:
        cmd = state.active_command_summary
        if state.session is None:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="COMMAND_WITHOUT_SESSION",
                detail="active_command_summary present without an active session.",
                now_iso=now_iso,
                reference_id=cmd.command_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if state.session.status != "active":
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="COMMAND_SESSION_STATUS_MISMATCH",
                detail=f"Unresolved command incompatible with session status {state.session.status!r}.",
                now_iso=now_iso,
                reference_id=cmd.command_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if state.current_lease is not None:
            if cmd.lease_id != state.current_lease.lease_id:
                return _fail_and_record(
                    database,
                    status="needs_attention",
                    reason_code="COMMAND_LEASE_MISMATCH",
                    detail="Unresolved command lease_id does not match current unsettled lease.",
                    now_iso=now_iso,
                    reference_id=cmd.command_id,
                    pending_outbox=pending_outbox,
                    advance_krl_version=verified_krl.list_version,
                    verified_krl=verified_krl,
                )
        elif cmd.lease_id is not None:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="COMMAND_LEASE_MISMATCH",
                detail="Unresolved command references a lease_id while backend reports no current lease.",
                now_iso=now_iso,
                reference_id=cmd.command_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        if cmd.status == "recovery_required":
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="COMMAND_RECOVERY_REQUIRED",
                detail="Backend reports an unresolved command in recovery_required state.",
                now_iso=now_iso,
                reference_id=cmd.command_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
                state=state,
            )

    # 9. Verify supplied signed lease contract against pinned trust anchor, KRL, and state bindings.
    verified_lease: VerifiedLeaseContract | None = None
    unverified_active_lease = False
    if state.current_lease is not None and signed_lease_contract is not None:
        lease = state.current_lease
        if (
            lease.target_snapshot_hash is None
            or lease.signing_key_id is None
            or lease.contract_version is None
        ):
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="INCOMPLETE_LEASE_METADATA",
                detail="Backend current_lease is missing required signing metadata.",
                now_iso=now_iso,
                reference_id=lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        try:
            verified_lease = verify_signed_lease_contract(
                trust_anchor=trust_anchor,
                contract=signed_lease_contract,
                verified_krl=verified_krl,
                now_utc=resolved_now,
                require_currently_valid=(lease.status == "active"),
                expected_device_id=credential.device_id,
                expected_session_id=lease.entertainment_session_id,
                expected_lease_id=lease.lease_id,
                expected_sequence_number=lease.sequence_number,
                expected_entitlement_type=lease.entitlement_type,
                expected_authorized_seconds=lease.authorized_seconds,
                expected_target_snapshot_hash=lease.target_snapshot_hash,
                expected_kid=lease.signing_key_id,
                expected_contract_version=lease.contract_version,
                expected_extension_authorization_id=lease.extension_authorization_id,
                check_extension_authorization_id=True,
                expected_issued_at=lease.issued_at,
                expected_expires_at=lease.expires_at,
            )
        except KeyRevokedError as exc:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="SIGNING_KEY_REVOKED",
                detail=str(exc),
                now_iso=now_iso,
                reference_id=lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
        except VerificationError as exc:
            return _fail_and_record(
                database,
                status="needs_attention",
                reason_code="INVALID_LEASE_CONTRACT",
                detail=str(exc),
                now_iso=now_iso,
                reference_id=lease.lease_id,
                pending_outbox=pending_outbox,
                advance_krl_version=verified_krl.list_version,
                verified_krl=verified_krl,
            )
    elif state.current_lease is not None and state.current_lease.status == "active":
        unverified_active_lease = True

    # 10. Determine final reconciliation outcome (never grant unverified entitlement).
    if state.active_command_summary is not None:
        status = "recovering"
        reason_code = "PENDING_COMMAND"
        detail = f"Backend has unresolved {state.active_command_summary.command_type} command."
    elif state.current_lease is None and signed_lease_contract is not None:
        status = "recovering"
        reason_code = "STALE_LOCAL_LEASE_CONTRACT"
        detail = "Local lease contract present while backend reports no active lease."
    elif unverified_active_lease:
        status = "recovering"
        reason_code = "LEASE_CONTRACT_REQUIRED"
        detail = "Active lease metadata present without verified signed lease contract."
    elif pending_outbox:
        status = "recovering"
        reason_code = "PENDING_OUTBOX_REPORTS"
        detail = f"{len(pending_outbox)} local outbox report(s) await backend delivery."
    else:
        status = "reconciled"
        reason_code = "OK"
        detail = "Backend state, KRL, target snapshot, and bindings verified."

    _persist_reconciliation_record(
        database,
        status=status,
        reason_code=reason_code,
        reference_id=state.session.id if state.session is not None else credential.device_id,
        details={
            "detail": detail,
            "krl_version": verified_krl.list_version,
            "target_version": state.targets.target_version,
            "pending_outbox_count": len(pending_outbox),
            "lease_verified": verified_lease is not None,
        },
        now_iso=now_iso,
        advance_krl_version=verified_krl.list_version,
        state=state,
    )
    logging.getLogger("tymora_agent").info(
        "event=state_reconciliation status=%s reason_code=%s krl_version=%d target_version=%d",
        status,
        reason_code,
        verified_krl.list_version,
        state.targets.target_version,
    )
    # Note: Batch 03 reports health_state="recovering" even after clean reconciliation
    # because process monitoring and enforcement are not yet implemented.
    return ReconciliationOutcome(
        status=status,  # type: ignore[arg-type]
        reason_code=reason_code,
        detail=detail,
        health_state="recovering",
        state=state,
        verified_krl=verified_krl,
        verified_lease=verified_lease,
        pending_outbox_lease_ids=pending_outbox,
        unverified_active_lease=unverified_active_lease,
    )
