"""Stage 3.3 PR E (T5) sequential entertainment lease engine service.

Scope strictly bounded to T5:
- Read-only authenticated agent reconciliation state (GET /api/v1/agent/state).
- Initial lease issuance and sequential renewal with D2 cutoff semantics
  (POST /api/v1/agent/leases/renew).
- Standalone ordinary lease usage reporting and settlement
  (POST /api/v1/agent/leases/{lease_id}/report).
- Ed25519-signed RFC 8785 JCS lease contracts using the exact 16-byte domain
  separator ``Tymora-Lease-v1\\n`` and embedded root-signed certificates.

Pause/Stop commands (PR F) and recovery/reconciler (PR G) are NOT implemented here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import (
    CryptoOperationError,
    CryptoVerificationError,
    sign_lease_payload,
    verify_key_revocation_list,
    verify_signing_certificate,
)
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    InternalError,
    NotFoundError,
    ValidationError,
)
from app.core.ids import parse_uuidv4
from app.core.jcs import canonicalize_jcs
from app.core.key_custody import CryptoRuntimeContext
from app.core.time import coerce_utc, ensure_utc, to_utc_iso, utc_now
from app.database.session import immediate_transaction
from app.models.enforcement import EnforcementDevice
from app.models.entertainment import EntertainmentSession, EntertainmentSessionLease
from app.models.policy import EntertainmentPolicy
from app.repositories import (
    debt_repository,
    enforcement_repository,
    entertainment_repository,
    target_exclusion_repository,
    wallet_repository,
)
from app.schemas.agent_leases import (
    AgentActiveCommandSummary,
    AgentDeviceState,
    AgentEntitlementState,
    AgentLeaseState,
    AgentSessionState,
    AgentStateResponse,
    AgentTargetExclusionState,
    AgentTargetItem,
    AgentTargetsState,
    IssuedLeaseResponse,
    LeaseRenewRequest,
    LeaseRenewResponse,
    LeaseSettlementResponse,
    PriorLeaseReportInput,
    SignedCertificateEnvelope,
    SignedKeyRevocationListEnvelope,
    SignedLeaseContract,
    StandaloneLeaseReportRequest,
)
from app.services import (
    debt_service,
    device_service,
    entertainment_policy_service,
    idempotency_service,
    target_exclusion_service,
    wallet_service,
)
from app.services.device_service import ServiceUnavailableError

LEASE_CONTRACT_VERSION = 1
OP_AGENT_LEASE_RENEW = "agent_lease_renew"
EMPTY_TARGETS_CANONICAL_JSON = "[]"
EMPTY_TARGETS_SHA256 = hashlib.sha256(b"[]").hexdigest()

DenialReason = Literal["INSUFFICIENT_CREDITS", "EXTENSION_NOT_AVAILABLE"]


def _resolve_now(now_utc: datetime | None = None) -> datetime:
    return ensure_utc(now_utc) if now_utc is not None else ensure_utc(utc_now())


def _parse_uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _verify_crypto_context_for_state(
    crypto_context: CryptoRuntimeContext | None,
    *,
    now_utc: datetime,
) -> CryptoRuntimeContext:
    """Fail closed if crypto context, revocation list, or active signing key is invalid/revoked."""
    if crypto_context is None:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Cryptographic key context is not configured.",
        )
    try:
        verified_list = verify_key_revocation_list(
            root_public_key=crypto_context.root_public_key,
            revocation_list=crypto_context.key_revocation_list,
            root_signature=crypto_context.key_revocation_list_signature,
            now_utc=now_utc,
        )
    except (CryptoOperationError, CryptoVerificationError) as exc:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Configured key revocation list is invalid or expired.",
        ) from exc

    if crypto_context.signing_key_id in verified_list["revoked_kids"]:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Active signing key has been revoked.",
        )
    return crypto_context


def _verify_crypto_context_for_signing(
    crypto_context: CryptoRuntimeContext | None,
    *,
    now_utc: datetime,
) -> CryptoRuntimeContext:
    """Fail closed before any settlement/issuance if signing key or cert is invalid/expired/revoked."""
    ctx = _verify_crypto_context_for_state(crypto_context, now_utc=now_utc)
    try:
        cert_pub = verify_signing_certificate(
            root_public_key=ctx.root_public_key,
            certificate=ctx.signing_certificate,
            root_signature=ctx.signing_certificate_signature,
            now_utc=now_utc,
            expected_kid=ctx.signing_key_id,
        )
    except (CryptoOperationError, CryptoVerificationError) as exc:
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Configured signing certificate is invalid or expired.",
        ) from exc

    if cert_pub.public_bytes_raw() != ctx.signing_private_key.public_key().public_bytes_raw():
        raise ServiceUnavailableError(
            code="CRYPTO_UNAVAILABLE",
            message="Active signing private key does not match its certificate.",
        )
    return ctx


def _compute_policy_snapshot_hash(policy: EntertainmentPolicy) -> str:
    payload = {
        "max_extension_seconds": policy.max_extension_seconds,
        "max_lease_seconds": policy.max_lease_seconds,
        "max_outstanding_debt_seconds": policy.max_outstanding_debt_seconds,
        "policy_id": str(policy.id),
    }
    return hashlib.sha256(canonicalize_jcs(payload)).hexdigest()


def _resolve_target_snapshot_in_tx(
    session: Session, device: EnforcementDevice
) -> tuple[UUID | None, str, str]:
    """Resolve and verify the device's current canonical target snapshot.

    Returns ``(snapshot_id_or_none, target_hash, canonical_json)``.
    A freshly enrolled device with ``target_version == 0`` has no snapshot row yet
    and binds ``EMPTY_TARGETS_SHA256`` with ``snapshot_id = None``.
    """
    if device.target_version == 0:
        if device.target_hash != EMPTY_TARGETS_SHA256:
            raise InternalError(
                "Device target_version=0 does not match canonical empty target hash.",
                details={"device_id": str(device.id)},
            )
        return None, device.target_hash, EMPTY_TARGETS_CANONICAL_JSON

    snapshot = enforcement_repository.get_target_snapshot_by_device_and_version(
        session, device.id, device.target_version
    )
    if snapshot is None or snapshot.hash != device.target_hash:
        raise InternalError(
            "Device target snapshot is missing or hash does not match current target_hash.",
            details={"device_id": str(device.id), "target_version": device.target_version},
        )
    return snapshot.id, snapshot.hash, snapshot.canonical_json


def _build_signed_lease_contract(
    *,
    ctx: CryptoRuntimeContext,
    lease: EntertainmentSessionLease,
    policy: EntertainmentPolicy,
    target_snapshot_hash: str,
) -> SignedLeaseContract:
    """Build and Ed25519-sign a versioned RFC 8785 JCS lease contract (Tymora-Lease-v1\\n)."""
    if lease.device_id is None:
        raise InternalError("Cannot sign a lease without a bound device_id.")

    policy_snapshot_hash = _compute_policy_snapshot_hash(policy)
    unsigned_payload: dict[str, Any] = {
        "authorized_seconds": lease.authorized_seconds,
        "contract_version": LEASE_CONTRACT_VERSION,
        "device_id": str(lease.device_id),
        "entertainment_session_id": str(lease.entertainment_session_id),
        "entitlement_type": lease.entitlement_type,
        "expires_at": to_utc_iso(coerce_utc(lease.expires_at)),
        "extension_authorization_id": (
            str(lease.extension_authorization_id)
            if lease.extension_authorization_id is not None
            else None
        ),
        "issued_at": to_utc_iso(coerce_utc(lease.issued_at)),
        "kid": ctx.signing_key_id,
        "lease_id": str(lease.id),
        "policy_snapshot_hash": policy_snapshot_hash,
        "sequence_number": lease.sequence_number,
        "target_snapshot_hash": target_snapshot_hash,
    }
    signature = sign_lease_payload(
        private_key=ctx.signing_private_key,
        payload=unsigned_payload,
    )
    return SignedLeaseContract(
        payload=unsigned_payload,
        signature=signature,
        signing_certificate=SignedCertificateEnvelope(
            certificate=dict(ctx.signing_certificate),
            root_signature=ctx.signing_certificate_signature,
        ),
    )


def _assert_active_device(device: EnforcementDevice | None) -> EnforcementDevice:
    if device is None:
        raise ForbiddenError(code="DEVICE_REVOKED", message="Device is not active.")
    if device.status != "active":
        raise ForbiddenError(
            code="DEVICE_REVOKED",
            message="Device credential has been revoked.",
        )
    return device


def _apply_session_usage_counters_in_tx(
    session: Session,
    *,
    ent_session: EntertainmentSession,
    entitlement_type: Literal["wallet", "extension"],
    reported_active_seconds: int,
    replayed: bool,
    resolved_now: datetime,
) -> None:
    """Update shared session usage clock exactly once for accepted (non-replayed) reports.

    Open segments keep ``duration_seconds = NULL`` until closed by Pause/Stop (PR F)
    or waiver (PR G). ``credits_deducted_seconds`` accumulates positive wallet spends only.
    """
    if replayed:
        return
    ent_session.total_active_seconds += reported_active_seconds
    if entitlement_type == "wallet" and reported_active_seconds > 0:
        ent_session.credits_deducted_seconds = (
            ent_session.credits_deducted_seconds or 0
        ) + reported_active_seconds
    ent_session.updated_at = resolved_now
    session.flush()


def _settle_lease_in_tx(
    session: Session,
    *,
    device: EnforcementDevice,
    lease_id: UUID,
    expected_session_id: UUID,
    expected_sequence_number: int,
    expected_entitlement_type: Literal["wallet", "extension"],
    reported_active_seconds: int,
    report_idempotency_key: str,
    resolved_now: datetime,
) -> LeaseSettlementResponse:
    """Validate bindings, block command-bound/cancelled leases, settle, and update counters."""
    lease = wallet_repository.get_lease_by_id(session, lease_id)
    if lease is None:
        raise NotFoundError(
            code="LEASE_NOT_FOUND",
            message=f"Entertainment lease {lease_id} was not found.",
            details={"lease_id": str(lease_id)},
        )

    # Cross-row binding validation (T1 enforces entity-existence FKs only).
    if lease.device_id != device.id:
        raise ForbiddenError(
            code="DEVICE_MISMATCH",
            message="Lease is not bound to the authenticated device.",
        )
    if lease.entertainment_session_id != expected_session_id:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Lease does not belong to the specified entertainment session.",
        )
    if lease.sequence_number != expected_sequence_number:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Lease sequence number does not match persisted lease.",
        )
    if lease.entitlement_type != expected_entitlement_type:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Lease entitlement type does not match persisted lease.",
        )

    # Standalone settlement is forbidden when bound to an unresolved Pause/Stop command (PR F).
    unresolved_cmd = entertainment_repository.get_unresolved_command_for_lease(
        session, lease.id
    )
    if unresolved_cmd is not None:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Lease is bound to an unresolved command and cannot be settled standalone.",
            details={"command_id": str(unresolved_cmd.id), "command_status": unresolved_cmd.status},
        )

    if lease.status == "cancelled":
        raise ConflictError(
            code="LEASE_ALREADY_RESOLVED",
            message="Lease has already been cancelled or resolved.",
            details={"lease_id": str(lease.id)},
        )

    if resolved_now < coerce_utc(lease.issued_at):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Cannot settle a lease before its server issuance timestamp.",
        )

    if (
        isinstance(reported_active_seconds, bool)
        or not isinstance(reported_active_seconds, int)
        or reported_active_seconds < 0
        or reported_active_seconds > lease.authorized_seconds
    ):
        raise ValidationError(
            "reported_active_seconds must be an integer between 0 and authorized_seconds.",
            details={
                "reported_active_seconds": reported_active_seconds,
                "authorized_seconds": lease.authorized_seconds,
            },
        )

    ent_session = wallet_repository.get_entertainment_session_by_id(
        session, lease.entertainment_session_id
    )
    if ent_session is None:
        raise InternalError("Lease references missing entertainment session.")
    if ent_session.device_id != device.id:
        raise ForbiddenError(
            code="DEVICE_MISMATCH",
            message="Session is not bound to the authenticated device.",
        )

    if expected_entitlement_type == "wallet":
        w_res = wallet_service.settle_lease_reservation_in_tx(
            session,
            lease_id=lease.id,
            reported_active_seconds=reported_active_seconds,
            idempotency_key=report_idempotency_key,
            now_utc=resolved_now,
        )
        _apply_session_usage_counters_in_tx(
            session,
            ent_session=ent_session,
            entitlement_type="wallet",
            reported_active_seconds=w_res.reported_active_seconds,
            replayed=w_res.replayed,
            resolved_now=resolved_now,
        )
        return LeaseSettlementResponse(
            lease_id=w_res.lease_id,
            report_id=w_res.report_id,
            entertainment_session_id=w_res.entertainment_session_id,
            entitlement_type="wallet",
            reported_active_seconds=w_res.reported_active_seconds,
            released_seconds=w_res.released_seconds,
            settlement_outcome=w_res.settlement_outcome,
            wallet_transaction_id=w_res.transaction_id,
            debt_lot_id=None,
            authorization_status=None,
            authorization_consumed_seconds=None,
            remaining_exposure_seconds=None,
            outstanding_debt_seconds=None,
            available_balance_seconds=w_res.available_balance_seconds,
            reserved_balance_seconds=w_res.reserved_balance_seconds,
            session_total_active_seconds=ent_session.total_active_seconds,
            session_credits_deducted_seconds=ent_session.credits_deducted_seconds,
            replayed=w_res.replayed,
        )

    d_res = debt_service.settle_extension_lease_report_in_tx(
        session,
        lease_id=lease.id,
        reported_active_seconds=reported_active_seconds,
        idempotency_key=report_idempotency_key,
    )
    _apply_session_usage_counters_in_tx(
        session,
        ent_session=ent_session,
        entitlement_type="extension",
        reported_active_seconds=d_res.reported_active_seconds,
        replayed=d_res.replayed,
        resolved_now=resolved_now,
    )
    return LeaseSettlementResponse(
        lease_id=d_res.lease_id,
        report_id=d_res.report_id,
        entertainment_session_id=d_res.entertainment_session_id,
        entitlement_type="extension",
        reported_active_seconds=d_res.reported_active_seconds,
        released_seconds=0,
        settlement_outcome=d_res.settlement_outcome,
        wallet_transaction_id=None,
        debt_lot_id=d_res.debt_lot_id,
        authorization_status=d_res.authorization_status,
        authorization_consumed_seconds=d_res.authorization_consumed_seconds,
        remaining_exposure_seconds=d_res.remaining_exposure_seconds,
        outstanding_debt_seconds=d_res.outstanding_debt_seconds,
        available_balance_seconds=wallet_repository.sum_available_balance(
            session, now_utc=resolved_now
        ),
        reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
            session
        ),
        session_total_active_seconds=ent_session.total_active_seconds,
        session_credits_deducted_seconds=ent_session.credits_deducted_seconds,
        replayed=d_res.replayed,
    )


def _try_issue_next_lease_in_tx(
    session: Session,
    *,
    ctx: CryptoRuntimeContext,
    device: EnforcementDevice,
    ent_session: EntertainmentSession,
    reservation_idempotency_key: str,
    prior_entitlement_type: Literal["wallet", "extension"] | None,
) -> tuple[IssuedLeaseResponse | None, DenialReason | None]:
    """Attempt to issue and sign the next bounded wallet or extension lease inside tx.

    Delegates wallet bounding and reservation to
    ``wallet_service.reserve_bounded_credits_for_lease_in_tx()`` so ONE trusted
    server UTC timestamp governs expiry materialization, earliest-lot-expiry
    clamping, boundary validation, reservation creation, lease ``issued_at`` /
    ``expires_at``, and contract signing (zero TOCTOU mismatch, no caller-supplied
    timestamp). Always passes ``EntertainmentPolicy.max_lease_seconds`` explicitly.
    Never rolls back any prior settlement on exhaustion; returns ``(None, denial_reason)``
    for the caller to handle per D2.
    """
    active_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
        session
    )
    snapshot_id, snapshot_hash, _canonical_json = _resolve_target_snapshot_in_tx(
        session, device
    )
    next_seq = (
        entertainment_repository.get_max_lease_sequence_number(session, ent_session.id) + 1
    )

    # Wallet entitlement takes priority whenever spendable unexpired credit exists.
    w_lease = None
    try:
        w_lease = wallet_service.reserve_bounded_credits_for_lease_in_tx(
            session,
            entertainment_session_id=ent_session.id,
            sequence_number=next_seq,
            idempotency_key=reservation_idempotency_key,
            max_lease_seconds=active_policy.max_lease_seconds,
        )
    except ConflictError as exc:
        if exc.code != "INSUFFICIENT_CREDITS":
            raise
        # Never fall through to extension while unexpired spendable wallet credit > 0.
        if exc.details.get("available_seconds", 0) > 0:
            return None, "INSUFFICIENT_CREDITS"

    if w_lease is not None:
        lease_row = wallet_repository.get_lease_by_id(session, w_lease.lease_id)
        if lease_row is None:
            raise InternalError("Newly reserved wallet lease could not be re-read.")
        lease_row.device_id = device.id
        lease_row.target_snapshot_id = snapshot_id
        lease_row.target_snapshot_hash = snapshot_hash
        lease_row.signing_key_id = ctx.signing_key_id
        lease_row.contract_version = LEASE_CONTRACT_VERSION
        session.flush()

        contract = _build_signed_lease_contract(
            ctx=ctx,
            lease=lease_row,
            policy=active_policy,
            target_snapshot_hash=snapshot_hash,
        )
        return (
            IssuedLeaseResponse(
                lease_id=lease_row.id,
                entertainment_session_id=lease_row.entertainment_session_id,
                device_id=device.id,
                sequence_number=lease_row.sequence_number,
                entitlement_type="wallet",
                authorized_seconds=lease_row.authorized_seconds,
                issued_at=coerce_utc(lease_row.issued_at),
                expires_at=coerce_utc(lease_row.expires_at),
                target_snapshot_id=snapshot_id,
                target_version=device.target_version,
                target_snapshot_hash=snapshot_hash,
                signing_key_id=ctx.signing_key_id,
                contract_version=LEASE_CONTRACT_VERSION,
                extension_authorization_id=None,
                available_balance_seconds=w_lease.available_balance_seconds,
                reserved_balance_seconds=w_lease.reserved_balance_seconds,
                extension_remaining_exposure_seconds=0,
                contract=contract,
            ),
            None,
        )

    # Wallet balance is zero — never issue extension while wallet reservations are still active.
    wallet_reserved = wallet_repository.sum_total_active_reserved_seconds(session)
    if wallet_reserved > 0:
        return None, "INSUFFICIENT_CREDITS"

    ext_auth = debt_repository.get_active_extension_authorization_for_session(
        session, ent_session.id
    )
    if ext_auth is None:
        if (
            prior_entitlement_type == "extension"
            or debt_repository.has_any_extension_authorization_for_session(
                session, ent_session.id
            )
        ):
            return None, "EXTENSION_NOT_AVAILABLE"
        return None, "INSUFFICIENT_CREDITS"

    remaining_exposure = debt_service.reconcile_extension_authorization_in_tx(
        session, ext_auth
    )
    if ext_auth.status != "active" or remaining_exposure <= 0:
        return None, "EXTENSION_NOT_AVAILABLE"

    auth_policy = debt_repository.get_entertainment_policy_by_id(
        session, ext_auth.policy_id
    )
    if auth_policy is None:
        raise InternalError("Extension authorization references missing policy.")
    effective_max_lease = min(
        active_policy.max_lease_seconds, auth_policy.max_lease_seconds
    )
    requested_ext_seconds = min(effective_max_lease, remaining_exposure)
    if requested_ext_seconds < 1:
        return None, "EXTENSION_NOT_AVAILABLE"

    try:
        e_lease = debt_service.issue_extension_lease_in_tx(
            session,
            entertainment_session_id=ent_session.id,
            extension_authorization_id=ext_auth.id,
            sequence_number=next_seq,
            requested_seconds=requested_ext_seconds,
            idempotency_key=reservation_idempotency_key,
        )
    except ConflictError as exc:
        if exc.code in ("EXTENSION_NOT_AVAILABLE", "DEBT_LIMIT_EXCEEDED"):
            return None, "EXTENSION_NOT_AVAILABLE"
        raise

    lease_row = wallet_repository.get_lease_by_id(session, e_lease.lease_id)
    if lease_row is None:
        raise InternalError("Newly issued extension lease could not be re-read.")
    lease_row.device_id = device.id
    lease_row.target_snapshot_id = snapshot_id
    lease_row.target_snapshot_hash = snapshot_hash
    lease_row.signing_key_id = ctx.signing_key_id
    lease_row.contract_version = LEASE_CONTRACT_VERSION
    session.flush()

    contract = _build_signed_lease_contract(
        ctx=ctx,
        lease=lease_row,
        policy=active_policy,
        target_snapshot_hash=snapshot_hash,
    )
    return (
        IssuedLeaseResponse(
            lease_id=lease_row.id,
            entertainment_session_id=lease_row.entertainment_session_id,
            device_id=device.id,
            sequence_number=lease_row.sequence_number,
            entitlement_type="extension",
            authorized_seconds=lease_row.authorized_seconds,
            issued_at=coerce_utc(lease_row.issued_at),
            expires_at=coerce_utc(lease_row.expires_at),
            target_snapshot_id=snapshot_id,
            target_version=device.target_version,
            target_snapshot_hash=snapshot_hash,
            signing_key_id=ctx.signing_key_id,
            contract_version=LEASE_CONTRACT_VERSION,
            extension_authorization_id=e_lease.extension_authorization_id,
            available_balance_seconds=0,
            reserved_balance_seconds=0,
            extension_remaining_exposure_seconds=e_lease.remaining_exposure_seconds,
            contract=contract,
        ),
        None,
    )


# ---------------------------------------------------------------------------
# Public service operations
# ---------------------------------------------------------------------------

def get_agent_state(
    session_factory: sessionmaker[Session],
    *,
    crypto_context: CryptoRuntimeContext | None,
    device_id: UUID | str,
    now_utc: datetime | None = None,
) -> AgentStateResponse:
    """Strictly read-only reconciliation snapshot for an authenticated active device."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    resolved_now = _resolve_now(now_utc)
    ctx = _verify_crypto_context_for_state(crypto_context, now_utc=resolved_now)

    with session_factory() as session:
        device = _assert_active_device(
            enforcement_repository.get_device_by_id(session, parsed_device_id)
        )
        snapshot_id, snapshot_hash, canonical_json = _resolve_target_snapshot_in_tx(
            session, device
        )
        target_rows = enforcement_repository.list_targets_for_device(session, device.id)
        non_terminal_exclusions = (
            target_exclusion_repository.list_non_terminal_exclusions_for_device(
                session, device.id
            )
        )
        excluded_target_ids = {
            e.target_id
            for e in non_terminal_exclusions
            if e.status in target_exclusion_repository.EFFECTIVE_EXCLUDED_STATUSES
        }
        effective_target_keys = sorted(
            (
                t.target_key
                for t in target_rows
                if bool(t.enabled) and t.id not in excluded_target_ids
            ),
            key=lambda key: key.encode("utf-16-be"),
        )
        active_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
            session
        )

        # Only expose the open session if it is bound to THIS exact device.
        open_session = entertainment_repository.get_current_open_session(session)
        bound_session = (
            open_session
            if open_session is not None and open_session.device_id == device.id
            else None
        )

        current_lease_state: AgentLeaseState | None = None
        active_cmd_state: AgentActiveCommandSummary | None = None
        has_active_ext = False
        ext_remaining = 0

        if bound_session is not None:
            unsettled = wallet_repository.get_unsettled_lease_for_session(
                session, bound_session.id
            )
            if unsettled is not None and unsettled.device_id == device.id:
                current_lease_state = AgentLeaseState(
                    lease_id=unsettled.id,
                    entertainment_session_id=unsettled.entertainment_session_id,
                    device_id=unsettled.device_id,
                    sequence_number=unsettled.sequence_number,
                    entitlement_type=unsettled.entitlement_type,  # type: ignore[arg-type]
                    authorized_seconds=unsettled.authorized_seconds,
                    status=unsettled.status,  # type: ignore[arg-type]
                    issued_at=coerce_utc(unsettled.issued_at),
                    expires_at=coerce_utc(unsettled.expires_at),
                    target_snapshot_id=unsettled.target_snapshot_id,
                    target_snapshot_hash=unsettled.target_snapshot_hash,
                    signing_key_id=unsettled.signing_key_id,
                    contract_version=unsettled.contract_version,
                    extension_authorization_id=unsettled.extension_authorization_id,
                )
            unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
                session, bound_session.id
            )
            if unresolved_cmd is not None:
                active_cmd_state = AgentActiveCommandSummary(
                    command_id=unresolved_cmd.id,
                    command_type=unresolved_cmd.command_type,  # type: ignore[arg-type]
                    status=unresolved_cmd.status,  # type: ignore[arg-type]
                    lease_id=unresolved_cmd.lease_id,
                    sequence_number=unresolved_cmd.sequence_number,
                )
            ext_auth = debt_repository.get_active_extension_authorization_for_session(
                session, bound_session.id
            )
            if ext_auth is not None:
                has_active_ext = True
                ext_remaining = ext_auth.approved_seconds - ext_auth.consumed_seconds

        available_wallet = wallet_repository.sum_available_balance(
            session, now_utc=resolved_now
        )
        reserved_wallet = wallet_repository.sum_total_active_reserved_seconds(session)

        return AgentStateResponse(
            device=AgentDeviceState(
                device_id=device.id,
                display_name=device.display_name,
                status=device.status,  # type: ignore[arg-type]
                target_version=device.target_version,
                target_hash=device.target_hash,
                last_seen_at=(
                    coerce_utc(device.last_seen_at)
                    if device.last_seen_at is not None
                    else None
                ),
            ),
            session=(
                AgentSessionState(
                    id=bound_session.id,
                    device_id=device.id,
                    status=bound_session.status,  # type: ignore[arg-type]
                    started_at=coerce_utc(bound_session.started_at),
                    paused_at=(
                        coerce_utc(bound_session.paused_at)
                        if bound_session.paused_at is not None
                        else None
                    ),
                    total_active_seconds=bound_session.total_active_seconds,
                    credits_deducted_seconds=bound_session.credits_deducted_seconds,
                )
                if bound_session is not None
                else None
            ),
            current_lease=current_lease_state,
            active_command_summary=active_cmd_state,
            targets=AgentTargetsState(
                target_version=device.target_version,
                target_hash=snapshot_hash,
                snapshot_id=snapshot_id,
                canonical_json=canonical_json,
                effective_target_keys=effective_target_keys,
                items=[
                    AgentTargetItem(
                        target_id=t.id,
                        target_key=t.target_key,
                        display_name=t.display_name,
                        enabled=bool(t.enabled),
                        force_terminate=bool(t.force_terminate),
                        effectively_excluded=t.id in excluded_target_ids,
                    )
                    for t in target_rows
                ],
            ),
            target_exclusions=[
                AgentTargetExclusionState(
                    exclusion_id=e.id,
                    target_id=e.target_id,
                    target_key=e.target_key,
                    target_display_name=e.target_display_name,
                    status=e.status,  # type: ignore[arg-type]
                    duration_seconds=e.duration_seconds,
                    requested_at=view.requested_at,
                    effective_at=view.effective_at,
                    expires_at=view.expires_at,
                    restoration_requested_at=view.restoration_requested_at,
                    restoration_reason=view.restoration_reason,
                    remaining_seconds=view.remaining_seconds,
                    effectively_excluded=view.effectively_excluded,
                    expiry_elapsed=view.expiry_elapsed,
                )
                for e in non_terminal_exclusions
                for view in (
                    target_exclusion_service.compute_exclusion_view(
                        e, now_utc=resolved_now
                    ),
                )
            ],
            key_revocation_list=SignedKeyRevocationListEnvelope(
                revocation_list=dict(ctx.key_revocation_list),
                root_signature=ctx.key_revocation_list_signature,
            ),
            entitlement=AgentEntitlementState(
                available_wallet_seconds=available_wallet,
                reserved_wallet_seconds=reserved_wallet,
                has_active_extension_authorization=has_active_ext,
                extension_remaining_exposure_seconds=ext_remaining,
                max_lease_seconds=active_policy.max_lease_seconds,
            ),
            server_time=resolved_now,
        )


def renew_lease(
    engine: Engine,
    *,
    crypto_context: CryptoRuntimeContext | None,
    device_id: UUID | str,
    request: LeaseRenewRequest,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> LeaseRenewResponse:
    """Initial issuance or sequential renewal inside BEGIN IMMEDIATE with D2 semantics."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)
    ctx = _verify_crypto_context_for_signing(crypto_context, now_utc=resolved_now)

    prior: PriorLeaseReportInput | None = request.prior_report
    prior_key: str | None = None
    if prior is not None:
        prior_key = idempotency_service.validate_idempotency_key(
            prior.idempotency_key if prior.idempotency_key is not None else normalized_key
        )

    request_hash = idempotency_service.compute_request_hash(
        operation=OP_AGENT_LEASE_RENEW,
        target_resource_id=parsed_device_id,
        payload=request.model_dump(mode="json"),
    )

    with immediate_transaction(engine) as tx:
        # 1. Re-read and validate active device inside BEGIN IMMEDIATE.
        device = _assert_active_device(
            enforcement_repository.get_device_by_id(tx, parsed_device_id)
        )

        # 2. Idempotent replay for identical lost-response retries (normal AND D2 cutoff).
        cached = idempotency_service.lookup_cached_response(
            tx,
            operation=OP_AGENT_LEASE_RENEW,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            replayed_resp = LeaseRenewResponse.model_validate_json(cached.body)
            if replayed_resp.prior_settlement is not None:
                replayed_resp = replayed_resp.model_copy(
                    update={
                        "prior_settlement": replayed_resp.prior_settlement.model_copy(
                            update={"replayed": True}
                        )
                    }
                )
            return replayed_resp

        # 3. Resolve current open session and validate exact device binding & active status.
        ent_session = entertainment_repository.get_current_open_session(tx)
        if ent_session is None:
            raise NotFoundError(
                code="ENTERTAINMENT_SESSION_NOT_FOUND",
                message="No active entertainment session exists.",
            )
        if ent_session.device_id != device.id:
            raise ForbiddenError(
                code="DEVICE_MISMATCH",
                message="Entertainment session is not bound to this device.",
            )
        if ent_session.status != "active":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot issue or renew leases for session in status {ent_session.status!r}.",
            )

        # 4. D2 mandatory ordering: check unresolved command BEFORE any settlement or issuance!
        unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
            tx, ent_session.id
        )
        if unresolved_cmd is not None:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Lease renewal is blocked by an unresolved transition command.",
                details={
                    "command_id": str(unresolved_cmd.id),
                    "command_status": unresolved_cmd.status,
                },
            )

        # 5. Enforce single-unsettled-lease invariant before settling/issuing.
        unsettled = wallet_repository.get_unsettled_lease_for_session(tx, ent_session.id)
        prior_settlement: LeaseSettlementResponse | None = None
        prior_entitlement_type: Literal["wallet", "extension"] | None = None

        if prior is None:
            if unsettled is not None:
                raise ConflictError(
                    code="LEASE_UNRECONCILED",
                    message="Entertainment session already has an unsettled lease.",
                    details={
                        "existing_lease_id": str(unsettled.id),
                        "existing_lease_status": unsettled.status,
                    },
                )
        else:
            if unsettled is not None and unsettled.id != prior.lease_id:
                raise ConflictError(
                    code="LEASE_UNRECONCILED",
                    message="Session has a different unsettled lease than the one reported.",
                    details={"existing_lease_id": str(unsettled.id)},
                )
            assert prior_key is not None
            prior_settlement = _settle_lease_in_tx(
                tx,
                device=device,
                lease_id=prior.lease_id,
                expected_session_id=ent_session.id,
                expected_sequence_number=prior.sequence_number,
                expected_entitlement_type=prior.entitlement_type,
                reported_active_seconds=prior.reported_active_seconds,
                report_idempotency_key=prior_key,
                resolved_now=resolved_now,
            )
            prior_entitlement_type = prior.entitlement_type

        # 5b. Safe-boundary reconciliation for temporary target exclusions BEFORE issuing
        #     the next signed lease so no new lease can ever bind an obsolete target snapshot.
        target_exclusion_service.reconcile_device_exclusions_in_tx(
            tx,
            device=device,
            now_utc=resolved_now,
        )

        # 6. Attempt next lease issuance (explicitly passing active policy max_lease_seconds).
        next_lease, denial_reason = _try_issue_next_lease_in_tx(
            tx,
            ctx=ctx,
            device=device,
            ent_session=ent_session,
            reservation_idempotency_key=normalized_key,
            prior_entitlement_type=prior_entitlement_type,
        )

        # 7. D2: If prior settlement succeeded and next lease cannot be issued,
        #    COMMIT the prior settlement and return HTTP 200 cutoff response.
        if next_lease is None:
            assert denial_reason is not None
            if prior_settlement is None:
                msg = (
                    "Insufficient unexpired wallet credits to issue a lease."
                    if denial_reason == "INSUFFICIENT_CREDITS"
                    else "Extension entitlement is not available to issue a lease."
                )
                raise ConflictError(code=denial_reason, message=msg)

            cutoff_response = LeaseRenewResponse(
                prior_settlement=prior_settlement,
                next_lease=None,
                cutoff_required=True,
                denial_reason=denial_reason,
            )
            idempotency_service.store_cached_response(
                tx,
                operation=OP_AGENT_LEASE_RENEW,
                idempotency_key=normalized_key,
                request_hash=request_hash,
                response_status=200,
                response_body=cutoff_response.model_dump_json(),
                now_utc=resolved_now,
            )
            return cutoff_response

        response = LeaseRenewResponse(
            prior_settlement=prior_settlement,
            next_lease=next_lease,
            cutoff_required=False,
            denial_reason=None,
        )
        idempotency_service.store_cached_response(
            tx,
            operation=OP_AGENT_LEASE_RENEW,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=response.model_dump_json(),
            now_utc=resolved_now,
        )
        return response


def report_lease(
    engine: Engine,
    *,
    device_id: UUID | str,
    lease_id: UUID | str,
    request: StandaloneLeaseReportRequest,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> LeaseSettlementResponse:
    """Ordinary natural-expiry standalone lease report and atomic settlement."""
    parsed_device_id = _parse_uuid(device_id, field_name="device_id")
    parsed_lease_id = _parse_uuid(lease_id, field_name="lease_id")
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)

    with immediate_transaction(engine) as tx:
        device = _assert_active_device(
            enforcement_repository.get_device_by_id(tx, parsed_device_id)
        )
        settlement = _settle_lease_in_tx(
            tx,
            device=device,
            lease_id=parsed_lease_id,
            expected_session_id=request.entertainment_session_id,
            expected_sequence_number=request.sequence_number,
            expected_entitlement_type=request.entitlement_type,
            reported_active_seconds=request.reported_active_seconds,
            report_idempotency_key=normalized_key,
            resolved_now=resolved_now,
        )
        if not settlement.replayed:
            target_exclusion_service.reconcile_device_exclusions_in_tx(
                tx,
                device=device,
                now_utc=resolved_now,
            )
        return settlement
