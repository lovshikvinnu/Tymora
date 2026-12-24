"""Extension quote, confirmation, authorization accounting, lease, and debt ledger services."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import (
    ConflictError,
    InternalError,
    NotFoundError,
    TymoraError,
    ValidationError,
)
from app.core.ids import parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, to_utc_iso, utc_now
from app.database.session import immediate_transaction
from app.models.debt import (
    DebtLot,
    EntertainmentExtensionRequest,
    ExtensionAuthorization,
)
from app.models.entertainment import EntertainmentLeaseReport, EntertainmentSessionLease
from app.repositories import debt_repository, entertainment_repository, wallet_repository
from app.services import (
    entertainment_policy_service,
    idempotency_service,
    policy_service,
    wallet_service,
)
from app.services.idempotency_service import validate_idempotency_key

logger = logging.getLogger(__name__)

EXTENSION_QUOTE_TTL_SECONDS = 300
OP_EXTENSION_REQUEST = "extension_request"

_VALID_AUTHORIZATION_STATUSES = frozenset({"active", "consumed", "released", "revoked"})
_VALID_DEBT_TRANSACTION_TYPES = frozenset({"grant", "repay"})


@dataclass(frozen=True, slots=True)
class ExtensionQuoteResult:
    """Outcome of creating or replaying a non-binding extension quote."""

    request_id: UUID
    entertainment_session_id: UUID
    policy_id: UUID
    reward_policy_id: UUID
    requested_seconds: int
    quoted_outstanding_debt_seconds: int
    quoted_productive_repayment_seconds: int
    max_extension_seconds: int
    max_outstanding_debt_seconds: int
    created_at: datetime
    expires_at: datetime
    idempotency_key: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class ExtensionAuthorizationResult:
    """Auditable state of an ExtensionAuthorization."""

    authorization_id: UUID
    request_id: UUID
    entertainment_session_id: UUID
    policy_id: UUID
    approved_seconds: int
    consumed_seconds: int
    released_seconds: int
    remaining_exposure_seconds: int
    status: Literal["active", "consumed", "released", "revoked"]
    idempotency_key: str
    confirmed_at: datetime
    released_at: datetime | None
    resolved_at: datetime | None
    revocation_reason: str | None
    replayed: bool


@dataclass(frozen=True, slots=True)
class ExtensionLeaseResult:
    """Outcome of issuing or replaying an extension-entitlement lease."""

    lease_id: UUID
    entertainment_session_id: UUID
    extension_authorization_id: UUID
    sequence_number: int
    authorized_seconds: int
    issued_at: datetime
    expires_at: datetime
    idempotency_key: str
    remaining_exposure_seconds: int
    replayed: bool


@dataclass(frozen=True, slots=True)
class ExtensionLeaseSettlementResult:
    """Outcome of settling an extension-entitlement lease report (0s or >0s).

    Replay semantics: on permanent idempotent replay (``replayed=True``),
    ``lease_id``, ``report_id``, ``entertainment_session_id``,
    ``extension_authorization_id``, ``reported_active_seconds``,
    ``settlement_outcome``, ``debt_lot_id``, and ``idempotency_key`` are
    guaranteed to match the immutable original durable report and debt lot,
    while aggregate authorization/ledger fields (``authorization_status``,
    ``authorization_consumed_seconds``, ``remaining_exposure_seconds``,
    ``outstanding_debt_seconds``) reflect current reconciled state at replay time.
    """

    lease_id: UUID
    report_id: UUID
    entertainment_session_id: UUID
    extension_authorization_id: UUID
    reported_active_seconds: int
    settlement_outcome: Literal["settled_debt", "settled_zero"]
    debt_lot_id: UUID | None
    authorization_status: Literal["active", "consumed", "released", "revoked"]
    authorization_consumed_seconds: int
    remaining_exposure_seconds: int
    outstanding_debt_seconds: int
    idempotency_key: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class OpenDebtLotSlice:
    """Open unpaid DebtLot snapshot ordered FIFO for future repayment."""

    debt_lot_id: UUID
    extension_authorization_id: UUID
    lease_report_id: UUID
    amount_seconds: int
    repaid_seconds: int
    remaining_seconds: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DebtLedgerSnapshot:
    """Point-in-time read-only debt and active extension exposure summary."""

    outstanding_debt_seconds: int
    active_extension_exposure_seconds: int
    total_debt_and_exposure_seconds: int
    max_outstanding_debt_seconds: int
    remaining_debt_capacity_seconds: int
    open_debt_lots: tuple[OpenDebtLotSlice, ...]
    as_of: datetime


@dataclass(frozen=True, slots=True)
class PlannedDebtRepaymentSlice:
    """Single deterministic FIFO debt-lot repayment slice (no database writes)."""

    debt_lot_id: UUID
    seconds_repaid: int
    lot_remaining_before: int
    lot_remaining_after: int


@dataclass(frozen=True, slots=True)
class FifoRepaymentPlan:
    """Read-only FIFO debt repayment plan for an atomic focus reward settlement."""

    gross_reward_seconds: int
    debt_repaid_seconds: int
    wallet_requested_seconds: int
    starting_outstanding_debt_seconds: int
    remaining_outstanding_debt_seconds: int
    allocations: tuple[PlannedDebtRepaymentSlice, ...]


@dataclass(frozen=True, slots=True)
class DebtTransactionItem:
    """Read-only debt grant or repayment entry returned by history queries."""

    id: UUID
    transaction_type: Literal["grant", "repay"]
    amount_seconds: int
    debt_lot_id: UUID
    extension_authorization_id: UUID | None
    lease_report_id: UUID | None
    repayment_allocation_id: UUID | None
    settlement_id: UUID | None
    focus_session_id: UUID | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DebtTransactionsPage:
    """Read-only paginated debt grant and repayment history."""

    items: tuple[DebtTransactionItem, ...]
    total: int
    limit: int
    offset: int


def _validate_strict_int(
    value: int, *, field_name: str, minimum: int, maximum: int = POSTGRES_INT32_MAX
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise ValidationError(
            f"{field_name} must be an integer between {minimum} and {maximum} "
            "(booleans are not allowed)."
        )
    return value


def _validate_uuidv4(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _validate_empty_confirmation_payload(payload: Mapping[str, Any] | None) -> None:
    if payload is None:
        return
    if not isinstance(payload, Mapping) or len(payload) > 0:
        raise ValidationError(
            "Extension confirmation accepts an empty body {} only; "
            "caller-supplied durations or policy overrides are forbidden."
        )


def _validate_revocation_reason(reason: str) -> str:
    if not isinstance(reason, str):
        raise ValidationError("revocation_reason must be a non-empty string.")
    trimmed = reason.strip()
    if not trimmed:
        raise ValidationError("revocation_reason must be non-empty.")
    if len(trimmed) > 500:
        raise ValidationError("revocation_reason cannot exceed 500 characters.")
    return trimmed


def _resolve_trusted_utc_now() -> datetime:
    """Resolve the authoritative server UTC timestamp for debt/extension mutations.

    Production callers cannot supply custom timestamps. Tests override module-level
    ``debt_service.utc_now`` (for example via ``monkeypatch.setattr``) to inject a
    deterministic clock through this internal seam.
    """
    return ensure_utc(utc_now())


def _resolve_trusted_lease_issuance_time() -> datetime:
    """Resolve the authoritative server UTC timestamp for issuing an extension lease."""
    return _resolve_trusted_utc_now()


def _remaining_exposure(auth: ExtensionAuthorization) -> int:
    if auth.status != "active":
        return 0
    return auth.approved_seconds - auth.consumed_seconds


def _build_authorization_result(
    auth: ExtensionAuthorization, *, replayed: bool
) -> ExtensionAuthorizationResult:
    return ExtensionAuthorizationResult(
        authorization_id=auth.id,
        request_id=auth.request_id,
        entertainment_session_id=auth.entertainment_session_id,
        policy_id=auth.policy_id,
        approved_seconds=auth.approved_seconds,
        consumed_seconds=auth.consumed_seconds,
        released_seconds=auth.released_seconds,
        remaining_exposure_seconds=_remaining_exposure(auth),
        status=auth.status,  # type: ignore[arg-type]
        idempotency_key=auth.idempotency_key,
        confirmed_at=coerce_utc(auth.confirmed_at),
        released_at=coerce_utc(auth.released_at) if auth.released_at is not None else None,
        resolved_at=coerce_utc(auth.resolved_at) if auth.resolved_at is not None else None,
        revocation_reason=auth.revocation_reason,
        replayed=replayed,
    )


def _compute_outstanding_debt_checked(session: Session) -> int:
    return debt_repository.sum_outstanding_debt(session)


def reconcile_extension_authorization_in_tx(
    session: Session, auth: ExtensionAuthorization
) -> int:
    """Verify fail-closed accounting invariants for an ExtensionAuthorization.

    Verifies ``auth.consumed_seconds == SUM(debt_lots.amount_seconds)`` and status
    field consistency inside the caller's ``BEGIN IMMEDIATE`` transaction.
    Returns remaining active exposure (0 for terminal states) or raises
    ``InternalError`` without mutating or repairing any rows.
    """
    debt_lots_sum = debt_repository.sum_debt_lots_for_authorization(session, auth.id)
    if auth.consumed_seconds != debt_lots_sum:
        logger.error(
            "Extension authorization reconciliation mismatch for auth=%s: "
            "consumed_seconds=%d != sum(debt_lots)=%d (status=%s).",
            auth.id,
            auth.consumed_seconds,
            debt_lots_sum,
            auth.status,
        )
        raise InternalError(
            "Extension authorization accounting reconciliation failed.",
            details={
                "authorization_id": str(auth.id),
                "consumed_seconds": auth.consumed_seconds,
                "debt_lots_sum": debt_lots_sum,
                "status": auth.status,
            },
        )

    consistent = True
    if auth.approved_seconds <= 0 or auth.consumed_seconds < 0 or auth.released_seconds < 0:
        consistent = False
    elif auth.status not in _VALID_AUTHORIZATION_STATUSES:
        consistent = False
    elif auth.status == "active":
        consistent = (
            auth.consumed_seconds < auth.approved_seconds
            and auth.released_seconds == 0
            and auth.released_at is None
            and auth.resolved_at is None
            and auth.revocation_reason is None
        )
    elif auth.status == "consumed":
        consistent = (
            auth.consumed_seconds == auth.approved_seconds
            and auth.released_seconds == 0
            and auth.released_at is None
            and auth.resolved_at is not None
            and auth.revocation_reason is None
        )
    elif auth.status == "released":
        consistent = (
            auth.consumed_seconds < auth.approved_seconds
            and auth.released_seconds == auth.approved_seconds - auth.consumed_seconds
            and auth.released_at is not None
            and auth.resolved_at is not None
            and auth.revocation_reason is None
        )
    elif auth.status == "revoked":
        consistent = (
            auth.consumed_seconds < auth.approved_seconds
            and auth.released_seconds == auth.approved_seconds - auth.consumed_seconds
            and auth.released_at is not None
            and auth.resolved_at is not None
            and auth.revocation_reason is not None
            and len(auth.revocation_reason.strip()) >= 1
        )

    if not consistent:
        logger.error(
            "Extension authorization state invariant violated for auth=%s (status=%s).",
            auth.id,
            auth.status,
        )
        raise InternalError(
            "Extension authorization state invariant violated.",
            details={
                "authorization_id": str(auth.id),
                "status": auth.status,
                "approved_seconds": auth.approved_seconds,
                "consumed_seconds": auth.consumed_seconds,
                "released_seconds": auth.released_seconds,
            },
        )

    return _remaining_exposure(auth)


def _translate_confirmation_integrity_error(
    exc: IntegrityError,
    *,
    request_id: UUID,
    entertainment_session_id: UUID,
    idempotency_key: str,
) -> TymoraError | None:
    msg = str(exc.orig or exc).lower()
    if "uq_extension_authorizations_idempotency" in msg or "idempotency_key" in msg:
        return ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another extension confirmation.",
            details={"idempotency_key": idempotency_key},
        )
    if "uq_extension_authorizations_request" in msg or "request_id" in msg:
        return ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Extension request has already been confirmed.",
            details={"request_id": str(request_id)},
        )
    if "uq_ext_auth_single_active_per_session" in msg:
        return ConflictError(
            code="EXTENSION_NOT_AVAILABLE",
            message="Entertainment session already has an active extension authorization.",
            details={"entertainment_session_id": str(entertainment_session_id)},
        )
    return None


def _translate_lease_integrity_error(
    exc: IntegrityError,
    *,
    entertainment_session_id: UUID,
    sequence_number: int,
    idempotency_key: str,
) -> TymoraError | None:
    msg = str(exc.orig or exc).lower()
    if "uq_entertainment_lease_res_idempotency" in msg or "reservation_idempotency_key" in msg:
        return ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another lease.",
            details={"idempotency_key": idempotency_key},
        )
    if "uq_entertainment_lease_single_unsettled" in msg:
        return ConflictError(
            code="LEASE_UNRECONCILED",
            message="Entertainment session already has an active or unsettled lease.",
            details={"entertainment_session_id": str(entertainment_session_id)},
        )
    if "uq_entertainment_lease_session_seq" in msg or (
        "entertainment_session_leases.entertainment_session_id" in msg
        and "entertainment_session_leases.sequence_number" in msg
    ):
        return ConflictError(
            code="CONFLICTING_ACTIVE_SESSION",
            message="Duplicate lease sequence number for entertainment session.",
            details={
                "entertainment_session_id": str(entertainment_session_id),
                "sequence_number": sequence_number,
            },
        )
    return None


def _serialize_quote_cache(result: ExtensionQuoteResult) -> str:
    return json.dumps(
        {
            "request_id": str(result.request_id),
            "entertainment_session_id": str(result.entertainment_session_id),
            "policy_id": str(result.policy_id),
            "reward_policy_id": str(result.reward_policy_id),
            "requested_seconds": result.requested_seconds,
            "quoted_outstanding_debt_seconds": result.quoted_outstanding_debt_seconds,
            "quoted_productive_repayment_seconds": result.quoted_productive_repayment_seconds,
            "max_extension_seconds": result.max_extension_seconds,
            "max_outstanding_debt_seconds": result.max_outstanding_debt_seconds,
            "created_at": to_utc_iso(result.created_at),
            "expires_at": to_utc_iso(result.expires_at),
            "idempotency_key": result.idempotency_key,
        },
        separators=(",", ":"),
        ensure_ascii=True,
    )


def _deserialize_quote_cache(raw_body: str, *, replayed: bool) -> ExtensionQuoteResult:
    data = json.loads(raw_body)
    return ExtensionQuoteResult(
        request_id=UUID(data["request_id"]),
        entertainment_session_id=UUID(data["entertainment_session_id"]),
        policy_id=UUID(data["policy_id"]),
        reward_policy_id=UUID(data["reward_policy_id"]),
        requested_seconds=int(data["requested_seconds"]),
        quoted_outstanding_debt_seconds=int(data["quoted_outstanding_debt_seconds"]),
        quoted_productive_repayment_seconds=int(data["quoted_productive_repayment_seconds"]),
        max_extension_seconds=int(data["max_extension_seconds"]),
        max_outstanding_debt_seconds=int(data["max_outstanding_debt_seconds"]),
        created_at=coerce_utc(datetime.fromisoformat(data["created_at"])),
        expires_at=coerce_utc(datetime.fromisoformat(data["expires_at"])),
        idempotency_key=str(data["idempotency_key"]),
        replayed=replayed,
    )


def _validate_extension_eligibility_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID,
    requested_seconds: int,
    ent_policy_max_extension: int,
    ent_policy_max_debt: int,
    resolved_now: datetime,
) -> tuple[int, int]:
    """Validate zero wallet balance/reservations, no unsettled lease/active auth, and debt caps.

    Returns ``(outstanding_debt_seconds, active_exposure_seconds)``.
    """
    unsettled = wallet_repository.get_unsettled_lease_for_session(
        session, entertainment_session_id
    )
    if unsettled is not None:
        raise ConflictError(
            code="LEASE_UNRECONCILED",
            message="Entertainment session has an active or unsettled lease.",
            details={
                "entertainment_session_id": str(entertainment_session_id),
                "existing_lease_id": str(unsettled.id),
                "existing_lease_status": unsettled.status,
            },
        )

    available_balance = wallet_repository.sum_available_balance(
        session, now_utc=resolved_now
    )
    reserved_balance = wallet_repository.sum_total_active_reserved_seconds(session)
    existing_active_auth = debt_repository.get_active_extension_authorization_for_session(
        session, entertainment_session_id
    )
    if available_balance > 0 or reserved_balance > 0 or existing_active_auth is not None:
        raise ConflictError(
            code="EXTENSION_NOT_AVAILABLE",
            message=(
                "Extension is available only when spendable and reserved wallet balances "
                "are zero and no active extension authorization exists."
            ),
            details={
                "available_balance_seconds": available_balance,
                "reserved_balance_seconds": reserved_balance,
                "has_active_authorization": existing_active_auth is not None,
            },
        )

    if requested_seconds > ent_policy_max_extension:
        raise ConflictError(
            code="DEBT_LIMIT_EXCEEDED",
            message=(
                f"Requested extension ({requested_seconds}s) exceeds policy maximum "
                f"({ent_policy_max_extension}s)."
            ),
            details={
                "requested_seconds": requested_seconds,
                "max_extension_seconds": ent_policy_max_extension,
            },
        )

    outstanding_debt = _compute_outstanding_debt_checked(session)
    active_exposure = debt_repository.sum_active_extension_exposure(session)
    projected_debt_and_exposure = (
        outstanding_debt
        + active_exposure
        + requested_seconds
    )
    if projected_debt_and_exposure > ent_policy_max_debt:
        raise ConflictError(
            code="DEBT_LIMIT_EXCEEDED",
            message=(
                f"Projected debt and active exposure ({projected_debt_and_exposure}s) exceed "
                f"policy maximum ({ent_policy_max_debt}s)."
            ),
            details={
                "outstanding_debt_seconds": outstanding_debt,
                "active_extension_exposure_seconds": active_exposure,
                "requested_seconds": requested_seconds,
                "projected_debt_and_exposure_seconds": projected_debt_and_exposure,
                "max_outstanding_debt_seconds": ent_policy_max_debt,
            },
        )

    return outstanding_debt, active_exposure


def create_extension_quote_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID | str,
    requested_seconds: int,
    idempotency_key: str,
) -> ExtensionQuoteResult:
    """Create (or idempotently replay) a non-binding extension quote inside BEGIN IMMEDIATE."""
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    validated_requested = _validate_strict_int(
        requested_seconds, field_name="requested_seconds", minimum=1
    )
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_trusted_utc_now()

    request_hash = idempotency_service.compute_request_hash(
        operation=OP_EXTENSION_REQUEST,
        target_resource_id=validated_session_id,
        payload={
            "entertainment_session_id": str(validated_session_id),
            "requested_seconds": validated_requested,
        },
    )
    cached = idempotency_service.lookup_cached_response(
        session,
        operation=OP_EXTENSION_REQUEST,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        now_utc=resolved_now,
    )
    if cached is not None:
        return _deserialize_quote_cache(cached.body, replayed=True)

    active_ent_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
        session
    )
    active_reward_policy = policy_service.get_active_policy_or_error(session)

    wallet_service.materialize_expired_lots(session, now_utc=resolved_now)

    ent_session = wallet_repository.get_entertainment_session_by_id(
        session, validated_session_id
    )
    if ent_session is None:
        raise NotFoundError(
            code="ENTERTAINMENT_SESSION_NOT_FOUND",
            message=f"Entertainment session {validated_session_id} was not found.",
            details={"entertainment_session_id": str(validated_session_id)},
        )
    if ent_session.status not in ("active", "paused"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot request extension for entertainment session in status {ent_session.status!r}.",
            details={
                "entertainment_session_id": str(validated_session_id),
                "status": ent_session.status,
            },
        )

    outstanding_debt, active_exposure = _validate_extension_eligibility_in_tx(
        session,
        entertainment_session_id=validated_session_id,
        requested_seconds=validated_requested,
        ent_policy_max_extension=active_ent_policy.max_extension_seconds,
        ent_policy_max_debt=active_ent_policy.max_outstanding_debt_seconds,
        resolved_now=resolved_now,
    )

    projected_debt_and_exposure = (
        outstanding_debt
        + active_exposure
        + validated_requested
    )
    resulting_outstanding_debt = (
        outstanding_debt
        + validated_requested
    )
    if projected_debt_and_exposure > active_ent_policy.max_outstanding_debt_seconds:
        raise ConflictError(
            code="DEBT_LIMIT_EXCEEDED",
            message=(
                f"Projected debt and active exposure ({projected_debt_and_exposure}s) exceed "
                f"policy maximum ({active_ent_policy.max_outstanding_debt_seconds}s)."
            ),
        )

    raw_repayment = (
        resulting_outstanding_debt * active_reward_policy.earn_ratio_denominator
        + active_reward_policy.earn_ratio_numerator
        - 1
    ) // active_reward_policy.earn_ratio_numerator
    quoted_repayment = max(active_reward_policy.min_earning_interval_seconds, raw_repayment)
    if quoted_repayment > POSTGRES_INT32_MAX:
        raise ValidationError(
            "Quoted productive repayment seconds exceed signed 32-bit integer bounds.",
            details={"quoted_productive_repayment_seconds": quoted_repayment},
        )

    expires_at = resolved_now + timedelta(seconds=EXTENSION_QUOTE_TTL_SECONDS)
    ext_req = EntertainmentExtensionRequest(
        entertainment_session_id=validated_session_id,
        policy_id=active_ent_policy.id,
        reward_policy_id=active_reward_policy.id,
        requested_seconds=validated_requested,
        quoted_outstanding_debt_seconds=resulting_outstanding_debt,
        quoted_productive_repayment_seconds=quoted_repayment,
        created_at=resolved_now,
        expires_at=expires_at,
    )
    debt_repository.create_extension_request(session, ext_req)

    result = ExtensionQuoteResult(
        request_id=ext_req.id,
        entertainment_session_id=ext_req.entertainment_session_id,
        policy_id=ext_req.policy_id,
        reward_policy_id=ext_req.reward_policy_id,
        requested_seconds=ext_req.requested_seconds,
        quoted_outstanding_debt_seconds=ext_req.quoted_outstanding_debt_seconds,
        quoted_productive_repayment_seconds=ext_req.quoted_productive_repayment_seconds,
        max_extension_seconds=active_ent_policy.max_extension_seconds,
        max_outstanding_debt_seconds=active_ent_policy.max_outstanding_debt_seconds,
        created_at=resolved_now,
        expires_at=expires_at,
        idempotency_key=normalized_key,
        replayed=False,
    )
    idempotency_service.store_cached_response(
        session,
        operation=OP_EXTENSION_REQUEST,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        response_status=201,
        response_body=_serialize_quote_cache(result),
        now_utc=resolved_now,
    )
    return result


def create_extension_quote(
    engine: Engine,
    *,
    entertainment_session_id: UUID | str,
    requested_seconds: int,
    idempotency_key: str,
) -> ExtensionQuoteResult:
    """Atomically create or replay an extension quote inside BEGIN IMMEDIATE."""
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    _validate_strict_int(requested_seconds, field_name="requested_seconds", minimum=1)
    normalized_key = validate_idempotency_key(idempotency_key)
    with immediate_transaction(engine) as session:
        return create_extension_quote_in_tx(
            session,
            entertainment_session_id=validated_session_id,
            requested_seconds=requested_seconds,
            idempotency_key=normalized_key,
        )


def confirm_extension_request_in_tx(
    session: Session,
    *,
    request_id: UUID | str,
    idempotency_key: str,
    payload: Mapping[str, Any] | None = None,
) -> ExtensionAuthorizationResult:
    """Explicitly confirm a quote and create an immutable ExtensionAuthorization."""
    _validate_empty_confirmation_payload(payload)
    validated_request_id = _validate_uuidv4(request_id, field_name="request_id")
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_trusted_utc_now()

    # Permanent durable idempotency check via extension_authorizations (survives 7d cache pruning).
    existing_by_req = debt_repository.get_extension_authorization_by_request_id(
        session, validated_request_id
    )
    existing_by_key = debt_repository.get_extension_authorization_by_idempotency_key(
        session, normalized_key
    )
    if existing_by_req is not None:
        if existing_by_req.idempotency_key != normalized_key:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Extension request has already been confirmed with a different idempotency key.",
                details={"request_id": str(validated_request_id)},
            )
        reconcile_extension_authorization_in_tx(session, existing_by_req)
        return _build_authorization_result(existing_by_req, replayed=True)

    if existing_by_key is not None:
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for a different extension confirmation.",
            details={
                "idempotency_key": normalized_key,
                "request_id": str(validated_request_id),
            },
        )

    ext_req = debt_repository.get_extension_request_by_id(session, validated_request_id)
    if ext_req is None:
        raise NotFoundError(
            code="EXTENSION_REQUEST_NOT_FOUND",
            message=f"Extension request {validated_request_id} was not found.",
            details={"request_id": str(validated_request_id)},
        )

    if resolved_now >= coerce_utc(ext_req.expires_at):
        raise ConflictError(
            code="EXTENSION_QUOTE_EXPIRED",
            message="Extension quote has expired; request a fresh quote.",
            details={
                "request_id": str(ext_req.id),
                "expires_at": to_utc_iso(coerce_utc(ext_req.expires_at)),
            },
        )

    active_ent_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
        session
    )
    active_reward_policy = policy_service.get_active_policy_or_error(session)

    if (
        ext_req.policy_id != active_ent_policy.id
        or ext_req.reward_policy_id != active_reward_policy.id
    ):
        raise ConflictError(
            code="POLICY_CHANGED",
            message="Policy changed after quote creation; request a fresh quote.",
            details={
                "request_id": str(ext_req.id),
                "quoted_policy_id": str(ext_req.policy_id),
                "active_policy_id": str(active_ent_policy.id),
                "quoted_reward_policy_id": str(ext_req.reward_policy_id),
                "active_reward_policy_id": str(active_reward_policy.id),
            },
        )

    wallet_service.materialize_expired_lots(session, now_utc=resolved_now)

    ent_session = wallet_repository.get_entertainment_session_by_id(
        session, ext_req.entertainment_session_id
    )
    if ent_session is None:
        raise InternalError("Extension request references missing entertainment session.")
    if ent_session.status not in ("active", "paused"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot confirm extension for entertainment session in status {ent_session.status!r}.",
            details={
                "entertainment_session_id": str(ent_session.id),
                "status": ent_session.status,
            },
        )

    unresolved_cmd = entertainment_repository.get_unresolved_command_for_session(
        session, ent_session.id
    )
    if unresolved_cmd is not None and unresolved_cmd.command_type == "stop":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Cannot confirm extension while a Stop command is unresolved.",
            details={
                "entertainment_session_id": str(ent_session.id),
                "command_id": str(unresolved_cmd.id),
                "command_status": unresolved_cmd.status,
            },
        )

    _validate_extension_eligibility_in_tx(
        session,
        entertainment_session_id=ent_session.id,
        requested_seconds=ext_req.requested_seconds,
        ent_policy_max_extension=active_ent_policy.max_extension_seconds,
        ent_policy_max_debt=active_ent_policy.max_outstanding_debt_seconds,
        resolved_now=resolved_now,
    )

    auth = ExtensionAuthorization(
        request_id=ext_req.id,
        entertainment_session_id=ent_session.id,
        policy_id=active_ent_policy.id,
        approved_seconds=ext_req.requested_seconds,
        consumed_seconds=0,
        released_seconds=0,
        status="active",
        idempotency_key=normalized_key,
        confirmed_at=resolved_now,
        released_at=None,
        resolved_at=None,
        revocation_reason=None,
        created_at=resolved_now,
    )
    try:
        debt_repository.create_extension_authorization(session, auth)
    except IntegrityError as exc:
        translated = _translate_confirmation_integrity_error(
            exc,
            request_id=ext_req.id,
            entertainment_session_id=ent_session.id,
            idempotency_key=normalized_key,
        )
        if translated is not None:
            raise translated from exc
        raise

    return _build_authorization_result(auth, replayed=False)


def confirm_extension_request(
    engine: Engine,
    *,
    request_id: UUID | str,
    idempotency_key: str,
    payload: Mapping[str, Any] | None = None,
) -> ExtensionAuthorizationResult:
    """Atomically confirm an extension quote inside BEGIN IMMEDIATE."""
    _validate_empty_confirmation_payload(payload)
    validated_request_id = _validate_uuidv4(request_id, field_name="request_id")
    normalized_key = validate_idempotency_key(idempotency_key)
    with immediate_transaction(engine) as session:
        return confirm_extension_request_in_tx(
            session,
            request_id=validated_request_id,
            idempotency_key=normalized_key,
            payload=payload,
        )


def issue_extension_lease_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID | str,
    extension_authorization_id: UUID | str,
    sequence_number: int,
    requested_seconds: int,
    idempotency_key: str,
) -> ExtensionLeaseResult:
    """Strictly service-internal primitive issuing a bounded extension lease.

    Uses ``_resolve_trusted_lease_issuance_time()`` so callers cannot supply
    custom issuance or expiry timestamps. Never creates wallet reservations.
    """
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    validated_auth_id = _validate_uuidv4(
        extension_authorization_id, field_name="extension_authorization_id"
    )
    validated_seq = _validate_strict_int(
        sequence_number, field_name="sequence_number", minimum=1
    )
    validated_requested = _validate_strict_int(
        requested_seconds, field_name="requested_seconds", minimum=1
    )
    normalized_key = validate_idempotency_key(idempotency_key)

    resolved_issued_at = _resolve_trusted_lease_issuance_time()

    ent_session = wallet_repository.get_entertainment_session_by_id(
        session, validated_session_id
    )
    if ent_session is None:
        raise NotFoundError(
            code="ENTERTAINMENT_SESSION_NOT_FOUND",
            message=f"Entertainment session {validated_session_id} was not found.",
            details={"entertainment_session_id": str(validated_session_id)},
        )

    existing_by_key = wallet_repository.get_lease_by_reservation_idempotency_key(
        session, normalized_key
    )
    if existing_by_key is not None:
        same_target = (
            existing_by_key.entitlement_type == "extension"
            and existing_by_key.entertainment_session_id == validated_session_id
            and existing_by_key.extension_authorization_id == validated_auth_id
            and existing_by_key.sequence_number == validated_seq
            and existing_by_key.authorized_seconds == validated_requested
        )
        if not same_target:
            raise ConflictError(
                code="IDEMPOTENCY_KEY_CONFLICT",
                message="Idempotency-Key has already been used for a different lease.",
                details={"idempotency_key": normalized_key},
            )
        auth = debt_repository.get_extension_authorization_by_id(
            session, validated_auth_id
        )
        if auth is None:
            raise InternalError("Extension lease references missing extension authorization.")
        remaining_exposure = reconcile_extension_authorization_in_tx(session, auth)
        return ExtensionLeaseResult(
            lease_id=existing_by_key.id,
            entertainment_session_id=existing_by_key.entertainment_session_id,
            extension_authorization_id=validated_auth_id,
            sequence_number=existing_by_key.sequence_number,
            authorized_seconds=existing_by_key.authorized_seconds,
            issued_at=coerce_utc(existing_by_key.issued_at),
            expires_at=coerce_utc(existing_by_key.expires_at),
            idempotency_key=normalized_key,
            remaining_exposure_seconds=remaining_exposure,
            replayed=True,
        )

    if ent_session.status not in ("active", "paused"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot issue extension lease for session in status {ent_session.status!r}.",
            details={
                "entertainment_session_id": str(validated_session_id),
                "status": ent_session.status,
            },
        )

    unsettled = wallet_repository.get_unsettled_lease_for_session(
        session, validated_session_id
    )
    if unsettled is not None:
        raise ConflictError(
            code="LEASE_UNRECONCILED",
            message="Entertainment session already has an active or unsettled lease.",
            details={
                "entertainment_session_id": str(validated_session_id),
                "existing_lease_id": str(unsettled.id),
                "existing_lease_status": unsettled.status,
            },
        )

    auth = debt_repository.get_extension_authorization_by_id(session, validated_auth_id)
    if auth is None:
        raise NotFoundError(
            code="EXTENSION_AUTHORIZATION_NOT_FOUND",
            message=f"Extension authorization {validated_auth_id} was not found.",
            details={"extension_authorization_id": str(validated_auth_id)},
        )
    if auth.entertainment_session_id != validated_session_id:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Extension authorization belongs to a different entertainment session.",
            details={
                "entertainment_session_id": str(validated_session_id),
                "extension_authorization_id": str(validated_auth_id),
            },
        )

    remaining_exposure = reconcile_extension_authorization_in_tx(session, auth)
    if auth.status != "active" or remaining_exposure <= 0:
        raise ConflictError(
            code="EXTENSION_NOT_AVAILABLE",
            message=f"Cannot issue extension lease for authorization in status {auth.status!r}.",
            details={
                "extension_authorization_id": str(auth.id),
                "status": auth.status,
                "remaining_exposure_seconds": remaining_exposure,
            },
        )

    active_ent_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
        session
    )
    auth_policy = debt_repository.get_entertainment_policy_by_id(session, auth.policy_id)
    if auth_policy is None:
        raise InternalError("Extension authorization references missing policy.")
    effective_max_lease = min(
        active_ent_policy.max_lease_seconds, auth_policy.max_lease_seconds
    )

    if validated_requested > effective_max_lease:
        raise ValidationError(
            f"requested_seconds ({validated_requested}s) exceeds policy max_lease_seconds ({effective_max_lease}s).",
            details={
                "requested_seconds": validated_requested,
                "max_lease_seconds": effective_max_lease,
            },
        )

    if validated_requested > remaining_exposure:
        raise ConflictError(
            code="DEBT_LIMIT_EXCEEDED",
            message=(
                f"Requested lease ({validated_requested}s) exceeds remaining "
                f"authorization exposure ({remaining_exposure}s)."
            ),
            details={
                "requested_seconds": validated_requested,
                "remaining_exposure_seconds": remaining_exposure,
            },
        )

    resolved_expires_at = resolved_issued_at + timedelta(seconds=validated_requested)
    lease = EntertainmentSessionLease(
        entertainment_session_id=validated_session_id,
        extension_authorization_id=auth.id,
        sequence_number=validated_seq,
        entitlement_type="extension",
        authorized_seconds=validated_requested,
        status="active",
        reservation_idempotency_key=normalized_key,
        issued_at=resolved_issued_at,
        expires_at=resolved_expires_at,
        created_at=resolved_issued_at,
        updated_at=resolved_issued_at,
    )
    try:
        wallet_repository.create_lease(session, lease)
    except IntegrityError as exc:
        translated = _translate_lease_integrity_error(
            exc,
            entertainment_session_id=validated_session_id,
            sequence_number=validated_seq,
            idempotency_key=normalized_key,
        )
        if translated is not None:
            raise translated from exc
        raise

    return ExtensionLeaseResult(
        lease_id=lease.id,
        entertainment_session_id=lease.entertainment_session_id,
        extension_authorization_id=auth.id,
        sequence_number=lease.sequence_number,
        authorized_seconds=lease.authorized_seconds,
        issued_at=resolved_issued_at,
        expires_at=resolved_expires_at,
        idempotency_key=normalized_key,
        remaining_exposure_seconds=remaining_exposure,
        replayed=False,
    )


def issue_extension_lease(
    engine: Engine,
    *,
    entertainment_session_id: UUID | str,
    extension_authorization_id: UUID | str,
    sequence_number: int,
    requested_seconds: int,
    idempotency_key: str,
) -> ExtensionLeaseResult:
    """Atomically issue a bounded extension lease inside BEGIN IMMEDIATE."""
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    validated_auth_id = _validate_uuidv4(
        extension_authorization_id, field_name="extension_authorization_id"
    )
    _validate_strict_int(sequence_number, field_name="sequence_number", minimum=1)
    _validate_strict_int(requested_seconds, field_name="requested_seconds", minimum=1)
    normalized_key = validate_idempotency_key(idempotency_key)
    with immediate_transaction(engine) as session:
        return issue_extension_lease_in_tx(
            session,
            entertainment_session_id=validated_session_id,
            extension_authorization_id=validated_auth_id,
            sequence_number=sequence_number,
            requested_seconds=requested_seconds,
            idempotency_key=normalized_key,
        )


def settle_extension_lease_report_in_tx(
    session: Session,
    *,
    lease_id: UUID | str,
    reported_active_seconds: int,
    idempotency_key: str,
) -> ExtensionLeaseSettlementResult:
    """Atomically settle an extension lease report (0s or >0s) inside BEGIN IMMEDIATE.

    Supports permanent replay via ``entertainment_lease_reports`` + ``debt_lots``
    independent of the 7-day idempotency cache, and strictly segregates wallet vs.
    extension leases. On permanent replay, immutable report/debt-lot fields
    (``report_id``, ``debt_lot_id``, ``reported_active_seconds``,
    ``settlement_outcome``) match the original settlement while aggregate
    authorization/ledger fields reflect current state at replay time.
    """
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    validated_reported = _validate_strict_int(
        reported_active_seconds, field_name="reported_active_seconds", minimum=0
    )
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = _resolve_trusted_utc_now()

    existing_by_lease = wallet_repository.get_lease_report_by_lease_id(
        session, validated_lease_id
    )
    existing_by_key = wallet_repository.get_lease_report_by_idempotency_key(
        session, normalized_key
    )
    lease = wallet_repository.get_lease_by_id(session, validated_lease_id)

    if existing_by_lease is not None:
        if lease is None:
            raise InternalError("Lease report exists without parent lease.")
        if lease.entitlement_type != "extension":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=(
                    f"Lease {lease.id} has entitlement_type={lease.entitlement_type!r}; "
                    "cannot settle non-extension lease via extension settlement."
                ),
                details={"lease_id": str(lease.id), "entitlement_type": lease.entitlement_type},
            )
        if existing_by_lease.idempotency_key != normalized_key:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Lease has already been settled with a different idempotency key.",
                details={"lease_id": str(validated_lease_id)},
            )
        if existing_by_lease.reported_active_seconds != validated_reported:
            raise ConflictError(
                code="IDEMPOTENCY_KEY_CONFLICT",
                message=(
                    "Idempotency-Key was already used for this lease with a different "
                    "reported_active_seconds."
                ),
                details={
                    "lease_id": str(validated_lease_id),
                    "idempotency_key": normalized_key,
                },
            )
        if lease.extension_authorization_id is None:
            raise InternalError("Extension lease is missing extension_authorization_id.")
        auth = debt_repository.get_extension_authorization_by_id(
            session, lease.extension_authorization_id
        )
        if auth is None:
            raise InternalError("Extension lease references missing extension authorization.")
        remaining_exposure = reconcile_extension_authorization_in_tx(session, auth)
        debt_lot = debt_repository.get_debt_lot_by_lease_report_id(
            session, existing_by_lease.id
        )
        if existing_by_lease.settlement_outcome == "settled_debt":
            if debt_lot is None or debt_lot.amount_seconds != existing_by_lease.reported_active_seconds:
                raise InternalError("Settled debt report is missing matching debt lot.")
        elif existing_by_lease.settlement_outcome == "settled_zero":
            if debt_lot is not None:
                raise InternalError("Zero-use extension report unexpectedly has a debt lot.")
        else:
            raise InternalError(
                f"Unexpected settlement_outcome {existing_by_lease.settlement_outcome!r} for extension lease."
            )

        return ExtensionLeaseSettlementResult(
            lease_id=lease.id,
            report_id=existing_by_lease.id,
            entertainment_session_id=lease.entertainment_session_id,
            extension_authorization_id=auth.id,
            reported_active_seconds=existing_by_lease.reported_active_seconds,
            settlement_outcome=existing_by_lease.settlement_outcome,  # type: ignore[arg-type]
            debt_lot_id=debt_lot.id if debt_lot is not None else None,
            authorization_status=auth.status,  # type: ignore[arg-type]
            authorization_consumed_seconds=auth.consumed_seconds,
            remaining_exposure_seconds=remaining_exposure,
            outstanding_debt_seconds=_compute_outstanding_debt_checked(session),
            idempotency_key=normalized_key,
            replayed=True,
        )

    if existing_by_key is not None:
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another lease settlement.",
            details={
                "idempotency_key": normalized_key,
                "lease_id": str(validated_lease_id),
            },
        )

    if lease is None:
        raise NotFoundError(
            code="LEASE_NOT_FOUND",
            message=f"Entertainment lease {validated_lease_id} was not found.",
            details={"lease_id": str(validated_lease_id)},
        )

    # Explicit domain segregation: reject wallet or non-extension leases.
    if lease.entitlement_type != "extension":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=(
                f"Lease {lease.id} has entitlement_type={lease.entitlement_type!r}; "
                "cannot settle non-extension lease via extension settlement."
            ),
            details={"lease_id": str(lease.id), "entitlement_type": lease.entitlement_type},
        )

    if lease.extension_authorization_id is None:
        raise InternalError("Extension lease is missing extension_authorization_id.")

    if lease.status not in ("active", "unsettled_missing"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot settle lease in status {lease.status!r}.",
            details={"lease_id": str(lease.id), "status": lease.status},
        )

    auth = debt_repository.get_extension_authorization_by_id(
        session, lease.extension_authorization_id
    )
    if auth is None:
        raise InternalError("Extension lease references missing extension authorization.")

    remaining_before = reconcile_extension_authorization_in_tx(session, auth)
    if auth.status != "active":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot settle extension lease when authorization is in status {auth.status!r}.",
            details={
                "lease_id": str(lease.id),
                "extension_authorization_id": str(auth.id),
                "authorization_status": auth.status,
            },
        )

    if validated_reported > lease.authorized_seconds:
        raise ValidationError(
            "reported_active_seconds cannot exceed lease authorized_seconds.",
            details={
                "reported_active_seconds": validated_reported,
                "authorized_seconds": lease.authorized_seconds,
            },
        )

    if validated_reported > remaining_before:
        raise ConflictError(
            code="DEBT_LIMIT_EXCEEDED",
            message=(
                f"Reported extension seconds ({validated_reported}s) exceed remaining "
                f"authorization exposure ({remaining_before}s)."
            ),
            details={
                "reported_active_seconds": validated_reported,
                "remaining_exposure_seconds": remaining_before,
            },
        )

    lease.status = "settled"
    lease.updated_at = resolved_now
    session.flush()

    if validated_reported == 0:
        report = EntertainmentLeaseReport(
            lease_id=lease.id,
            reported_active_seconds=0,
            idempotency_key=normalized_key,
            settlement_outcome="settled_zero",
            wallet_transaction_id=None,
            reported_at=resolved_now,
            created_at=resolved_now,
        )
        wallet_repository.create_lease_report(session, report)
        debt_lot_id: UUID | None = None
        outcome: Literal["settled_debt", "settled_zero"] = "settled_zero"
    else:
        report = EntertainmentLeaseReport(
            lease_id=lease.id,
            reported_active_seconds=validated_reported,
            idempotency_key=normalized_key,
            settlement_outcome="settled_debt",
            wallet_transaction_id=None,
            reported_at=resolved_now,
            created_at=resolved_now,
        )
        wallet_repository.create_lease_report(session, report)

        debt_lot = DebtLot(
            extension_authorization_id=auth.id,
            lease_report_id=report.id,
            amount_seconds=validated_reported,
            created_at=resolved_now,
        )
        debt_repository.create_debt_lot(session, debt_lot)

        auth.consumed_seconds += validated_reported
        if auth.consumed_seconds == auth.approved_seconds:
            auth.status = "consumed"
            auth.resolved_at = resolved_now
        session.flush()

        debt_lot_id = debt_lot.id
        outcome = "settled_debt"

    remaining_after = reconcile_extension_authorization_in_tx(session, auth)
    outstanding_debt = _compute_outstanding_debt_checked(session)

    return ExtensionLeaseSettlementResult(
        lease_id=lease.id,
        report_id=report.id,
        entertainment_session_id=lease.entertainment_session_id,
        extension_authorization_id=auth.id,
        reported_active_seconds=validated_reported,
        settlement_outcome=outcome,
        debt_lot_id=debt_lot_id,
        authorization_status=auth.status,  # type: ignore[arg-type]
        authorization_consumed_seconds=auth.consumed_seconds,
        remaining_exposure_seconds=remaining_after,
        outstanding_debt_seconds=outstanding_debt,
        idempotency_key=normalized_key,
        replayed=False,
    )


def settle_extension_lease_report(
    engine: Engine,
    *,
    lease_id: UUID | str,
    reported_active_seconds: int,
    idempotency_key: str,
) -> ExtensionLeaseSettlementResult:
    """Atomically settle an extension lease usage report inside BEGIN IMMEDIATE."""
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    _validate_strict_int(
        reported_active_seconds, field_name="reported_active_seconds", minimum=0
    )
    normalized_key = validate_idempotency_key(idempotency_key)
    with immediate_transaction(engine) as session:
        return settle_extension_lease_report_in_tx(
            session,
            lease_id=validated_lease_id,
            reported_active_seconds=reported_active_seconds,
            idempotency_key=normalized_key,
        )


def release_extension_authorization_in_tx(
    session: Session,
    *,
    authorization_id: UUID | str,
) -> ExtensionAuthorizationResult:
    """Release remaining unused authorization exposure without creating debt."""
    validated_auth_id = _validate_uuidv4(
        authorization_id, field_name="authorization_id"
    )
    resolved_now = _resolve_trusted_utc_now()

    auth = debt_repository.get_extension_authorization_by_id(session, validated_auth_id)
    if auth is None:
        raise NotFoundError(
            code="EXTENSION_AUTHORIZATION_NOT_FOUND",
            message=f"Extension authorization {validated_auth_id} was not found.",
            details={"authorization_id": str(validated_auth_id)},
        )

    reconcile_extension_authorization_in_tx(session, auth)

    if auth.status != "active":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot release extension authorization in status {auth.status!r}.",
            details={"authorization_id": str(auth.id), "status": auth.status},
        )

    unsettled = debt_repository.get_unsettled_lease_for_authorization(session, auth.id)
    if unsettled is not None:
        raise ConflictError(
            code="LEASE_UNRECONCILED",
            message="Cannot release extension authorization while an unsettled lease exists.",
            details={
                "authorization_id": str(auth.id),
                "lease_id": str(unsettled.id),
                "lease_status": unsettled.status,
            },
        )

    auth.released_seconds = auth.approved_seconds - auth.consumed_seconds
    auth.status = "released"
    auth.released_at = resolved_now
    auth.resolved_at = resolved_now
    auth.revocation_reason = None
    session.flush()

    reconcile_extension_authorization_in_tx(session, auth)
    return _build_authorization_result(auth, replayed=False)


def release_extension_authorization(
    engine: Engine,
    *,
    authorization_id: UUID | str,
) -> ExtensionAuthorizationResult:
    """Atomically release unused authorization exposure inside BEGIN IMMEDIATE."""
    validated_auth_id = _validate_uuidv4(
        authorization_id, field_name="authorization_id"
    )
    with immediate_transaction(engine) as session:
        return release_extension_authorization_in_tx(
            session, authorization_id=validated_auth_id
        )


def revoke_extension_authorization_in_tx(
    session: Session,
    *,
    authorization_id: UUID | str,
    revocation_reason: str,
) -> ExtensionAuthorizationResult:
    """Revoke remaining unused authorization exposure with a mandatory reason."""
    validated_auth_id = _validate_uuidv4(
        authorization_id, field_name="authorization_id"
    )
    trimmed_reason = _validate_revocation_reason(revocation_reason)
    resolved_now = _resolve_trusted_utc_now()

    auth = debt_repository.get_extension_authorization_by_id(session, validated_auth_id)
    if auth is None:
        raise NotFoundError(
            code="EXTENSION_AUTHORIZATION_NOT_FOUND",
            message=f"Extension authorization {validated_auth_id} was not found.",
            details={"authorization_id": str(validated_auth_id)},
        )

    reconcile_extension_authorization_in_tx(session, auth)

    if auth.status != "active":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot revoke extension authorization in status {auth.status!r}.",
            details={"authorization_id": str(auth.id), "status": auth.status},
        )

    unsettled = debt_repository.get_unsettled_lease_for_authorization(session, auth.id)
    if unsettled is not None:
        raise ConflictError(
            code="LEASE_UNRECONCILED",
            message="Cannot revoke extension authorization while an unsettled lease exists.",
            details={
                "authorization_id": str(auth.id),
                "lease_id": str(unsettled.id),
                "lease_status": unsettled.status,
            },
        )

    auth.released_seconds = auth.approved_seconds - auth.consumed_seconds
    auth.status = "revoked"
    auth.released_at = resolved_now
    auth.resolved_at = resolved_now
    auth.revocation_reason = trimmed_reason
    session.flush()

    reconcile_extension_authorization_in_tx(session, auth)
    return _build_authorization_result(auth, replayed=False)


def revoke_extension_authorization(
    engine: Engine,
    *,
    authorization_id: UUID | str,
    revocation_reason: str,
) -> ExtensionAuthorizationResult:
    """Atomically revoke unused authorization exposure inside BEGIN IMMEDIATE."""
    validated_auth_id = _validate_uuidv4(
        authorization_id, field_name="authorization_id"
    )
    trimmed_reason = _validate_revocation_reason(revocation_reason)
    with immediate_transaction(engine) as session:
        return revoke_extension_authorization_in_tx(
            session,
            authorization_id=validated_auth_id,
            revocation_reason=trimmed_reason,
        )


def calculate_outstanding_debt_seconds(session: Session) -> int:
    """Return total unpaid debt seconds across all non-expiring debt lots."""
    return _compute_outstanding_debt_checked(session)


def calculate_active_extension_exposure_seconds(session: Session) -> int:
    """Return total unconsumed approved seconds across active authorizations."""
    return debt_repository.sum_active_extension_exposure(session)


def list_open_debt_lots_fifo(session: Session) -> list[OpenDebtLotSlice]:
    """Return unpaid debt lots ordered deterministically FIFO (created_at ASC, id ASC)."""
    open_pairs = debt_repository.list_open_debt_lots_fifo(session)
    return [
        OpenDebtLotSlice(
            debt_lot_id=lot.id,
            extension_authorization_id=lot.extension_authorization_id,
            lease_report_id=lot.lease_report_id,
            amount_seconds=lot.amount_seconds,
            repaid_seconds=lot.amount_seconds - remaining,
            remaining_seconds=remaining,
            created_at=coerce_utc(lot.created_at),
        )
        for lot, remaining in open_pairs
    ]


def get_debt_ledger_snapshot(
    session: Session,
    *,
    now_utc: datetime | None = None,
) -> DebtLedgerSnapshot:
    """Return a strictly read-only point-in-time snapshot of debt, exposure, and FIFO lots."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else _resolve_trusted_utc_now()
    active_ent_policy = entertainment_policy_service.get_active_entertainment_policy_or_error(
        session
    )
    outstanding = _compute_outstanding_debt_checked(session)
    active_exposure = debt_repository.sum_active_extension_exposure(session)
    total_debt_and_exposure = outstanding + active_exposure
    remaining_capacity = max(
        0, active_ent_policy.max_outstanding_debt_seconds - total_debt_and_exposure
    )
    open_lots = tuple(list_open_debt_lots_fifo(session))

    return DebtLedgerSnapshot(
        outstanding_debt_seconds=outstanding,
        active_extension_exposure_seconds=active_exposure,
        total_debt_and_exposure_seconds=total_debt_and_exposure,
        max_outstanding_debt_seconds=active_ent_policy.max_outstanding_debt_seconds,
        remaining_debt_capacity_seconds=remaining_capacity,
        open_debt_lots=open_lots,
        as_of=resolved_now,
    )


def plan_fifo_repayment_in_tx(
    session: Session,
    gross_reward_seconds: int,
) -> FifoRepaymentPlan:
    """Plan deterministic FIFO debt repayment without performing any database writes.

    Reads debt using fail-closed repository helpers (``sum_outstanding_debt`` and
    ``list_open_debt_lots_fifo`` ordered by ``created_at ASC, id ASC``), allocating
    up to ``min(gross_reward_seconds, total_outstanding_debt)``.
    """
    validated_gross = _validate_strict_int(
        gross_reward_seconds, field_name="gross_reward_seconds", minimum=0
    )

    total_outstanding = debt_repository.sum_outstanding_debt(session)
    open_lots = debt_repository.list_open_debt_lots_fifo(session)
    sum_open_remaining = sum(remaining for _, remaining in open_lots)
    if sum_open_remaining != total_outstanding:
        logger.error(
            "Debt ledger mismatch during FIFO planning: open_lots_sum=%d != total_outstanding=%d.",
            sum_open_remaining,
            total_outstanding,
        )
        raise InternalError(
            "Debt accounting invariant violated: open debt lots do not reconcile with outstanding debt.",
            details={
                "open_lots_remaining_sum": sum_open_remaining,
                "total_outstanding_debt": total_outstanding,
            },
        )

    if validated_gross == 0 or total_outstanding == 0:
        return FifoRepaymentPlan(
            gross_reward_seconds=validated_gross,
            debt_repaid_seconds=0,
            wallet_requested_seconds=validated_gross,
            starting_outstanding_debt_seconds=total_outstanding,
            remaining_outstanding_debt_seconds=total_outstanding,
            allocations=(),
        )

    target_repay = min(validated_gross, total_outstanding)
    remaining_budget = target_repay
    planned_slices: list[PlannedDebtRepaymentSlice] = []
    total_allocated = 0

    for lot, lot_remaining in open_lots:
        if remaining_budget <= 0:
            break
        take = min(remaining_budget, lot_remaining)
        if take <= 0:
            continue
        planned_slices.append(
            PlannedDebtRepaymentSlice(
                debt_lot_id=lot.id,
                seconds_repaid=take,
                lot_remaining_before=lot_remaining,
                lot_remaining_after=lot_remaining - take,
            )
        )
        total_allocated += take
        remaining_budget -= take

    if total_allocated != target_repay:
        raise InternalError(
            "FIFO debt repayment allocation sum does not match target repayment.",
            details={"target_repay": target_repay, "total_allocated": total_allocated},
        )

    return FifoRepaymentPlan(
        gross_reward_seconds=validated_gross,
        debt_repaid_seconds=total_allocated,
        wallet_requested_seconds=validated_gross - total_allocated,
        starting_outstanding_debt_seconds=total_outstanding,
        remaining_outstanding_debt_seconds=total_outstanding - total_allocated,
        allocations=tuple(planned_slices),
    )


def list_debt_transactions(
    session: Session,
    *,
    transaction_type: Literal["grant", "repay"] | None = None,
    limit: int = 20,
    offset: int = 0,
) -> DebtTransactionsPage:
    """Return strictly read-only paginated debt grant and repayment history (newest first)."""
    if (
        transaction_type is not None
        and transaction_type not in _VALID_DEBT_TRANSACTION_TYPES
    ):
        raise ValidationError(
            f"Invalid transaction_type {transaction_type!r}; expected one of "
            f"{sorted(_VALID_DEBT_TRANSACTION_TYPES)}."
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
        raise ValidationError("limit must be an integer between 1 and 100.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")

    rows = debt_repository.list_debt_transactions(
        session,
        transaction_type=transaction_type,
        limit=limit,
        offset=offset,
    )
    total = debt_repository.count_debt_transactions(
        session,
        transaction_type=transaction_type,
    )
    items = tuple(
        DebtTransactionItem(
            id=row.id,
            transaction_type=row.transaction_type,  # type: ignore[arg-type]
            amount_seconds=row.amount_seconds,
            debt_lot_id=row.debt_lot_id,
            extension_authorization_id=row.extension_authorization_id,
            lease_report_id=row.lease_report_id,
            repayment_allocation_id=row.repayment_allocation_id,
            settlement_id=row.settlement_id,
            focus_session_id=row.focus_session_id,
            created_at=row.created_at,
        )
        for row in rows
    )
    return DebtTransactionsPage(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
