"""Wallet ledger, credit earning, reservation-aware FIFO spending, and expiry services."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.constants import POSTGRES_INT32_MAX
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    InternalError,
    NotFoundError,
    TymoraError,
    ValidationError,
)
from app.core.ids import parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.entertainment import EntertainmentLeaseReport, EntertainmentSessionLease
from app.models.wallet import (
    CreditLot,
    CreditLotReservation,
    WalletAllocation,
    WalletTransaction,
)
from app.repositories import policy_repository, wallet_repository
from app.schemas.wallet import (
    CreditLotResponse,
    WalletSummaryResponse,
    WalletTransactionResponse,
    WalletTransactionsPageResponse,
)
from app.services.idempotency_service import validate_idempotency_key

logger = logging.getLogger(__name__)

_VALID_TRANSACTION_TYPES = frozenset({"earn", "spend", "expire"})
DEFAULT_MAX_LEASE_SECONDS = 30


@dataclass(frozen=True, slots=True)
class ExpiryMaterializationResult:
    """Summary of overdue unreserved credit lots materialized inside a write transaction."""

    expired_lot_count: int
    expired_seconds: int
    expire_transaction_ids: tuple[UUID, ...]
    materialized_at: datetime


@dataclass(frozen=True, slots=True)
class EarnCreditsResult:
    """Auditable outcome of a wallet credit-earning operation.

    For permanent ledger-only replays (when the 7-day response cache is unavailable),
    ``requested_reward_seconds`` and ``forfeited_seconds`` are ``None`` because the
    permanent ledger stores only ``credited_seconds`` and never invents historical
    request inputs.
    """

    focus_session_id: UUID
    policy_id: UUID
    requested_reward_seconds: int | None
    credited_seconds: int
    forfeited_seconds: int | None
    transaction_id: UUID | None
    credit_lot_id: UUID | None
    idempotency_key: str
    available_balance_seconds: int
    expires_at: datetime | None
    created_at: datetime | None
    replayed: bool


@dataclass(frozen=True, slots=True)
class ReservedLotSlice:
    """FIFO reservation slice linking a lease reservation to a credit lot."""

    reservation_id: UUID
    credit_lot_id: UUID
    reserved_seconds: int
    lot_expires_at: datetime


@dataclass(frozen=True, slots=True)
class LeaseReservationResult:
    """Outcome of issuing a wallet-entitlement lease with FIFO lot reservations."""

    lease_id: UUID
    entertainment_session_id: UUID
    sequence_number: int
    authorized_seconds: int
    issued_at: datetime
    expires_at: datetime
    idempotency_key: str
    reservations: tuple[ReservedLotSlice, ...]
    available_balance_seconds: int
    reserved_balance_seconds: int
    replayed: bool


@dataclass(frozen=True, slots=True)
class LeaseSettlementResult:
    """Outcome of settling a wallet-entitlement lease report (including 0s reports)."""

    lease_id: UUID
    report_id: UUID
    entertainment_session_id: UUID
    reported_active_seconds: int
    released_seconds: int
    settlement_outcome: Literal["settled_spend", "settled_zero"]
    transaction_id: UUID | None
    idempotency_key: str
    available_balance_seconds: int
    reserved_balance_seconds: int
    replayed: bool


@dataclass(frozen=True, slots=True)
class WalletReconciliationSnapshot:
    """Mutually exclusive accounting partition for read-only diagnostics."""

    ledger_balance_seconds: int
    spendable_unexpired_seconds: int
    active_reserved_seconds: int
    overdue_unreserved_seconds: int
    total_lot_remaining_seconds: int
    as_of: datetime


def _validate_strict_int(
    value: int, *, field_name: str, minimum: int, maximum: int = POSTGRES_INT32_MAX
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise ValidationError(
            f"{field_name} must be an integer between {minimum} and {maximum} (booleans are not allowed)."
        )
    return value


def _validate_uuidv4(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return parse_uuidv4(value, field_name=field_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _translate_earn_integrity_error(
    exc: IntegrityError,
    *,
    focus_session_id: UUID,
    idempotency_key: str,
) -> TymoraError | None:
    """Translate only recognized duplicate earning constraint violations into 409 conflicts."""
    msg = str(exc.orig or exc).lower()
    if (
        "unique constraint failed: wallet_transactions.transaction_type, wallet_transactions.idempotency_key"
        in msg
        or "uq_wallet_tx_idempotency" in msg
    ):
        return ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another focus session earning.",
            details={"idempotency_key": idempotency_key, "focus_session_id": str(focus_session_id)},
        )
    if (
        "unique constraint failed: wallet_transactions.focus_session_id" in msg
        or "uq_wallet_tx_focus_session" in msg
    ):
        return ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Focus session already has an earning transaction.",
            details={"focus_session_id": str(focus_session_id)},
        )
    return None


def _translate_lease_reservation_integrity_error(
    exc: IntegrityError,
    *,
    entertainment_session_id: UUID,
    sequence_number: int,
    idempotency_key: str,
) -> TymoraError | None:
    """Translate recognized lease/reservation unique constraint errors into 409 conflicts."""
    msg = str(exc.orig or exc).lower()
    if "uq_entertainment_lease_res_idempotency" in msg or "reservation_idempotency_key" in msg:
        return ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another lease reservation.",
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


def materialize_expired_lots(
    session: Session,
    now_utc: datetime | None = None,
) -> ExpiryMaterializationResult:
    """Materialize overdue unreserved credit lots inside the caller's BEGIN IMMEDIATE transaction.

    Overdue lots that still hold an active lease reservation are intentionally skipped
    so reserved credit is neither expired prematurely nor released prior to settlement.
    """
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    overdue_lots = wallet_repository.list_overdue_unreserved_active_lots(
        session, now_utc=resolved_now
    )

    expired_lot_count = 0
    expired_seconds = 0
    expire_tx_ids: list[UUID] = []

    for lot in overdue_lots:
        lot_expires_at = coerce_utc(lot.expires_at)
        remaining = lot.remaining_seconds
        if remaining > 0:
            expire_tx = WalletTransaction(
                focus_session_id=None,
                entertainment_session_id=None,
                entertainment_lease_id=None,
                policy_id=None,
                transaction_type="expire",
                amount_seconds=-remaining,
                description=f"Expired {remaining}s from credit lot {lot.id}",
                idempotency_key=None,
                created_at=lot_expires_at,
            )
            wallet_repository.create_transaction(session, expire_tx)

            allocation = WalletAllocation(
                transaction_id=expire_tx.id,
                credit_lot_id=lot.id,
                seconds_deducted=remaining,
                created_at=resolved_now,
            )
            wallet_repository.create_allocation(session, allocation)

            expired_seconds += remaining
            expire_tx_ids.append(expire_tx.id)

        wallet_repository.mark_lot_expired(session, lot, updated_at=resolved_now)
        expired_lot_count += 1

    return ExpiryMaterializationResult(
        expired_lot_count=expired_lot_count,
        expired_seconds=expired_seconds,
        expire_transaction_ids=tuple(expire_tx_ids),
        materialized_at=resolved_now,
    )


def _validate_earning_ids(
    focus_session_id: UUID | str,
    policy_id: UUID | str,
) -> tuple[UUID, UUID]:
    """Validate and normalize focus_session_id and policy_id as UUIDv4 values."""
    return (
        _validate_uuidv4(focus_session_id, field_name="focus_session_id"),
        _validate_uuidv4(policy_id, field_name="policy_id"),
    )


def earn_credits_in_tx(
    session: Session,
    focus_session_id: UUID | str,
    policy_id: UUID | str,
    requested_reward_seconds: int,
    idempotency_key: str,
    description: str | None = None,
    now_utc: datetime | None = None,
) -> EarnCreditsResult:
    """Grant credits atomically for a focus session inside the caller's write transaction."""
    validated_focus_session_id, validated_policy_id = _validate_earning_ids(
        focus_session_id, policy_id
    )

    if (
        isinstance(requested_reward_seconds, bool)
        or not isinstance(requested_reward_seconds, int)
        or requested_reward_seconds < 0
    ):
        raise ValidationError(
            "requested_reward_seconds must be a non-negative integer (booleans are not allowed)."
        )

    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    focus_session = wallet_repository.get_focus_session_by_id(
        session, validated_focus_session_id
    )
    if focus_session is None:
        raise NotFoundError(
            code="SESSION_NOT_FOUND",
            message=f"Focus session {validated_focus_session_id} was not found.",
            details={"focus_session_id": str(validated_focus_session_id)},
        )

    policy = policy_repository.get_policy_by_id(session, validated_policy_id)
    if policy is None:
        raise NotFoundError(
            code="POLICY_NOT_FOUND",
            message=f"Reward policy {validated_policy_id} was not found.",
            details={"policy_id": str(validated_policy_id)},
        )

    if focus_session.policy_id != policy.id:
        raise BadRequestError(
            code="INVALID_REQUEST",
            message="Policy ID does not match the focus session's assigned reward policy.",
            details={
                "focus_session_id": str(validated_focus_session_id),
                "expected_policy_id": str(focus_session.policy_id),
                "policy_id": str(policy.id),
            },
        )

    existing_by_session = wallet_repository.get_transaction_by_focus_session(
        session, validated_focus_session_id
    )
    existing_by_key = wallet_repository.get_transaction_by_type_and_idempotency_key(
        session,
        transaction_type="earn",
        idempotency_key=normalized_key,
    )

    if existing_by_session is not None:
        if existing_by_session.idempotency_key != normalized_key:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Focus session already has an earning transaction with a different idempotency key.",
                details={
                    "focus_session_id": str(validated_focus_session_id),
                    "existing_transaction_id": str(existing_by_session.id),
                },
            )
        existing_lot = wallet_repository.get_credit_lot_by_earn_transaction(
            session, existing_by_session.id
        )
        if existing_lot is None:
            logger.error(
                "Wallet ledger integrity error: earn transaction %s has no credit_lot.",
                existing_by_session.id,
            )
            raise InternalError("Earning transaction is missing its associated credit lot.")
        credited = existing_by_session.amount_seconds
        available_balance = wallet_repository.sum_available_balance(session, now_utc=resolved_now)
        return EarnCreditsResult(
            focus_session_id=validated_focus_session_id,
            policy_id=policy.id,
            requested_reward_seconds=None,
            credited_seconds=credited,
            forfeited_seconds=None,
            transaction_id=existing_by_session.id,
            credit_lot_id=existing_lot.id,
            idempotency_key=normalized_key,
            available_balance_seconds=available_balance,
            expires_at=coerce_utc(existing_lot.expires_at),
            created_at=coerce_utc(existing_by_session.created_at),
            replayed=True,
        )

    if existing_by_key is not None:
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another focus session earning.",
            details={
                "idempotency_key": normalized_key,
                "focus_session_id": str(validated_focus_session_id),
            },
        )

    # Atomically materialize unreserved overdue lots first using the same resolved_now,
    # then clamp against complete remaining ledger balance (S + A + O_unreserved) so
    # unresolved overdue reservations and unmaterialized remainders never inflate cap headroom.
    materialize_expired_lots(session, now_utc=resolved_now)

    cap_occupied_seconds = wallet_repository.sum_all_lot_remaining_seconds(session)
    available_balance = wallet_repository.sum_available_balance(session, now_utc=resolved_now)
    headroom = max(0, policy.max_balance_seconds - cap_occupied_seconds)
    credited_seconds = min(requested_reward_seconds, headroom)
    forfeited_seconds = requested_reward_seconds - credited_seconds

    if credited_seconds == 0:
        return EarnCreditsResult(
            focus_session_id=validated_focus_session_id,
            policy_id=policy.id,
            requested_reward_seconds=requested_reward_seconds,
            credited_seconds=0,
            forfeited_seconds=forfeited_seconds,
            transaction_id=None,
            credit_lot_id=None,
            idempotency_key=normalized_key,
            available_balance_seconds=available_balance,
            expires_at=None,
            created_at=None,
            replayed=False,
        )

    earn_tx = WalletTransaction(
        focus_session_id=validated_focus_session_id,
        entertainment_session_id=None,
        entertainment_lease_id=None,
        policy_id=policy.id,
        transaction_type="earn",
        amount_seconds=credited_seconds,
        description=description,
        idempotency_key=normalized_key,
        created_at=resolved_now,
    )
    try:
        wallet_repository.create_transaction(session, earn_tx)
    except IntegrityError as exc:
        translated = _translate_earn_integrity_error(
            exc,
            focus_session_id=validated_focus_session_id,
            idempotency_key=normalized_key,
        )
        if translated is not None:
            raise translated from exc
        raise

    expires_at = resolved_now + timedelta(seconds=policy.credit_expiry_seconds)
    credit_lot = CreditLot(
        earn_transaction_id=earn_tx.id,
        initial_seconds=credited_seconds,
        remaining_seconds=credited_seconds,
        expires_at=expires_at,
        status="active",
        created_at=resolved_now,
        updated_at=resolved_now,
    )
    wallet_repository.create_credit_lot(session, credit_lot)

    return EarnCreditsResult(
        focus_session_id=validated_focus_session_id,
        policy_id=policy.id,
        requested_reward_seconds=requested_reward_seconds,
        credited_seconds=credited_seconds,
        forfeited_seconds=forfeited_seconds,
        transaction_id=earn_tx.id,
        credit_lot_id=credit_lot.id,
        idempotency_key=normalized_key,
        available_balance_seconds=available_balance + credited_seconds,
        expires_at=expires_at,
        created_at=resolved_now,
        replayed=False,
    )


def earn_credits(
    engine: Engine,
    focus_session_id: UUID | str,
    policy_id: UUID | str,
    requested_reward_seconds: int,
    idempotency_key: str,
    description: str | None = None,
    now_utc: datetime | None = None,
) -> EarnCreditsResult:
    """Grant credits atomically inside an engine-managed BEGIN IMMEDIATE transaction."""
    validated_focus_session_id, validated_policy_id = _validate_earning_ids(
        focus_session_id, policy_id
    )
    with immediate_transaction(engine) as session:
        return earn_credits_in_tx(
            session,
            focus_session_id=validated_focus_session_id,
            policy_id=validated_policy_id,
            requested_reward_seconds=requested_reward_seconds,
            idempotency_key=idempotency_key,
            description=description,
            now_utc=now_utc,
        )


def _build_reservation_slices(
    session: Session, reservations: list[CreditLotReservation]
) -> tuple[ReservedLotSlice, ...]:
    slices: list[ReservedLotSlice] = []
    for res in reservations:
        lot = session.get(CreditLot, res.credit_lot_id)
        if lot is None:
            raise InternalError("Reservation references missing credit lot.")
        slices.append(
            ReservedLotSlice(
                reservation_id=res.id,
                credit_lot_id=res.credit_lot_id,
                reserved_seconds=res.reserved_seconds,
                lot_expires_at=coerce_utc(lot.expires_at),
            )
        )
    return tuple(slices)


def _resolve_trusted_lease_issuance_time() -> datetime:
    """Resolve the authoritative server UTC timestamp for issuing a credit lease.

    Production callers cannot pass an issuance timestamp. Tests override module-level
    ``wallet_service.utc_now`` (for example via ``monkeypatch.setattr``) to inject a
    deterministic clock through this internal seam.
    """
    return ensure_utc(utc_now())


def _reserve_credits_for_lease_at_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID | str,
    sequence_number: int,
    requested_seconds: int,
    idempotency_key: str,
    max_lease_seconds: int,
    resolved_issued_at: datetime,
) -> LeaseReservationResult:
    """Private helper performing FIFO reservation at one already-resolved trusted timestamp."""
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    validated_seq = _validate_strict_int(
        sequence_number, field_name="sequence_number", minimum=1
    )
    validated_max_lease = _validate_strict_int(
        max_lease_seconds, field_name="max_lease_seconds", minimum=1
    )
    validated_requested = _validate_strict_int(
        requested_seconds,
        field_name="requested_seconds",
        minimum=1,
        maximum=validated_max_lease,
    )
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_expires_at = resolved_issued_at + timedelta(seconds=validated_requested)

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
            existing_by_key.entertainment_session_id == validated_session_id
            and existing_by_key.sequence_number == validated_seq
            and existing_by_key.authorized_seconds == validated_requested
        )
        if not same_target:
            raise ConflictError(
                code="IDEMPOTENCY_KEY_CONFLICT",
                message="Idempotency-Key has already been used for a different lease reservation.",
                details={"idempotency_key": normalized_key},
            )
        existing_res = wallet_repository.list_reservations_for_lease(
            session, existing_by_key.id
        )
        return LeaseReservationResult(
            lease_id=existing_by_key.id,
            entertainment_session_id=existing_by_key.entertainment_session_id,
            sequence_number=existing_by_key.sequence_number,
            authorized_seconds=existing_by_key.authorized_seconds,
            issued_at=coerce_utc(existing_by_key.issued_at),
            expires_at=coerce_utc(existing_by_key.expires_at),
            idempotency_key=normalized_key,
            reservations=_build_reservation_slices(session, existing_res),
            available_balance_seconds=wallet_repository.sum_available_balance(
                session, now_utc=resolved_issued_at
            ),
            reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
                session
            ),
            replayed=True,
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

    materialize_expired_lots(session, now_utc=resolved_issued_at)

    eligible_lots = wallet_repository.list_available_active_lots(
        session, now_utc=resolved_issued_at
    )
    reserved_map = wallet_repository.sum_active_reserved_by_lot(
        session, lot_ids=[lot.id for lot in eligible_lots]
    )

    allocations: list[tuple[CreditLot, int]] = []
    remaining_needed = validated_requested
    total_spendable = 0
    for lot in eligible_lots:
        spendable = lot.remaining_seconds - reserved_map.get(lot.id, 0)
        if spendable <= 0:
            continue
        total_spendable += spendable
        if remaining_needed > 0:
            take = min(remaining_needed, spendable)
            allocations.append((lot, take))
            remaining_needed -= take

    if remaining_needed > 0:
        raise ConflictError(
            code="INSUFFICIENT_CREDITS",
            message=(
                f"Spendable unexpired wallet balance ({total_spendable}s) is less than "
                f"requested {validated_requested}s."
            ),
            details={
                "available_seconds": total_spendable,
                "requested_seconds": validated_requested,
            },
        )

    earliest_lot_expiry = min(coerce_utc(lot.expires_at) for lot, _ in allocations)
    if resolved_expires_at > earliest_lot_expiry:
        seconds_until_expiry = max(
            0, int((earliest_lot_expiry - resolved_issued_at).total_seconds())
        )
        raise ConflictError(
            code="INSUFFICIENT_CREDITS",
            message=(
                "Requested lease duration crosses earliest reserved credit-lot expiry "
                "boundary; request a shorter lease duration."
            ),
            details={
                "requested_seconds": validated_requested,
                "lease_expires_at": resolved_expires_at.isoformat(),
                "earliest_lot_expires_at": earliest_lot_expiry.isoformat(),
                "max_seconds_before_expiry": seconds_until_expiry,
            },
        )

    lease = EntertainmentSessionLease(
        entertainment_session_id=validated_session_id,
        sequence_number=validated_seq,
        entitlement_type="wallet",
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
        translated = _translate_lease_reservation_integrity_error(
            exc,
            entertainment_session_id=validated_session_id,
            sequence_number=validated_seq,
            idempotency_key=normalized_key,
        )
        if translated is not None:
            raise translated from exc
        raise

    created_reservations: list[CreditLotReservation] = []
    for lot, take in allocations:
        res = CreditLotReservation(
            lease_id=lease.id,
            credit_lot_id=lot.id,
            reserved_seconds=take,
            consumed_seconds=0,
            released_seconds=0,
            status="active",
            created_at=resolved_issued_at,
            resolved_at=None,
        )
        wallet_repository.create_reservation(session, res)
        created_reservations.append(res)

    if sum(r.reserved_seconds for r in created_reservations) != lease.authorized_seconds:
        raise InternalError("Reservation total does not match lease authorized_seconds.")

    return LeaseReservationResult(
        lease_id=lease.id,
        entertainment_session_id=lease.entertainment_session_id,
        sequence_number=lease.sequence_number,
        authorized_seconds=lease.authorized_seconds,
        issued_at=resolved_issued_at,
        expires_at=resolved_expires_at,
        idempotency_key=normalized_key,
        reservations=_build_reservation_slices(session, created_reservations),
        available_balance_seconds=wallet_repository.sum_available_balance(
            session, now_utc=resolved_issued_at
        ),
        reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
            session
        ),
        replayed=False,
    )


def reserve_credits_for_lease_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID | str,
    sequence_number: int,
    requested_seconds: int,
    idempotency_key: str,
    max_lease_seconds: int = DEFAULT_MAX_LEASE_SECONDS,
) -> LeaseReservationResult:
    """Atomically reserve FIFO unexpired spendable credits for a new wallet lease.

    Uses the server-trusted issuance clock resolved via
    ``_resolve_trusted_lease_issuance_time()`` consistently for overdue expiry
    materialization, eligible lot selection, earliest-lot-expiry boundary rejection,
    lease ``issued_at`` / ``expires_at`` derivation, and reservation creation.
    Callers cannot supply a custom issuance or expiry timestamp.
    """
    resolved_issued_at = _resolve_trusted_lease_issuance_time()
    return _reserve_credits_for_lease_at_in_tx(
        session,
        entertainment_session_id=entertainment_session_id,
        sequence_number=sequence_number,
        requested_seconds=requested_seconds,
        idempotency_key=idempotency_key,
        max_lease_seconds=max_lease_seconds,
        resolved_issued_at=resolved_issued_at,
    )


def reserve_bounded_credits_for_lease_in_tx(
    session: Session,
    *,
    entertainment_session_id: UUID | str,
    sequence_number: int,
    idempotency_key: str,
    max_lease_seconds: int = DEFAULT_MAX_LEASE_SECONDS,
) -> LeaseReservationResult:
    """Reserve up to ``max_lease_seconds`` FIFO credits using ONE trusted issuance timestamp.

    Resolves ``_resolve_trusted_lease_issuance_time()`` exactly once inside the
    caller's ``BEGIN IMMEDIATE`` transaction and uses that single timestamp for:
    overdue lot materialization, eligible lot selection, earliest-lot-expiry
    boundary clamping, strict expiry-boundary validation, reservation creation,
    lease ``issued_at`` / ``expires_at``, and returned balance calculations.

    Callers cannot supply a custom issuance or expiry timestamp.
    """
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    validated_seq = _validate_strict_int(
        sequence_number, field_name="sequence_number", minimum=1
    )
    validated_max_lease = _validate_strict_int(
        max_lease_seconds, field_name="max_lease_seconds", minimum=1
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

    materialize_expired_lots(session, now_utc=resolved_issued_at)

    eligible_lots = wallet_repository.list_available_active_lots(
        session, now_utc=resolved_issued_at
    )
    reserved_map = wallet_repository.sum_active_reserved_by_lot(
        session, lot_ids=[lot.id for lot in eligible_lots]
    )

    total_spendable = 0
    needed = validated_max_lease
    used_expiries: list[datetime] = []
    for lot in eligible_lots:
        spendable = lot.remaining_seconds - reserved_map.get(lot.id, 0)
        if spendable <= 0:
            continue
        total_spendable += spendable
        if needed > 0:
            used_expiries.append(coerce_utc(lot.expires_at))
            needed -= min(needed, spendable)

    if total_spendable <= 0:
        raise ConflictError(
            code="INSUFFICIENT_CREDITS",
            message="Spendable unexpired wallet balance (0s) is insufficient to issue a lease.",
            details={"available_seconds": 0},
        )

    earliest_lot_expiry = min(used_expiries)
    seconds_until_expiry = max(
        0, int((earliest_lot_expiry - resolved_issued_at).total_seconds())
    )
    if seconds_until_expiry < 1:
        raise ConflictError(
            code="INSUFFICIENT_CREDITS",
            message=(
                "Earliest spendable credit lot expires before a 1-second lease can complete; "
                "cannot issue a wallet lease across its expiry boundary."
            ),
            details={
                "available_seconds": total_spendable,
                "earliest_lot_expires_at": earliest_lot_expiry.isoformat(),
                "max_seconds_before_expiry": 0,
            },
        )

    bounded_seconds = min(validated_max_lease, total_spendable, seconds_until_expiry)
    return _reserve_credits_for_lease_at_in_tx(
        session,
        entertainment_session_id=validated_session_id,
        sequence_number=validated_seq,
        requested_seconds=bounded_seconds,
        idempotency_key=normalized_key,
        max_lease_seconds=validated_max_lease,
        resolved_issued_at=resolved_issued_at,
    )


def reserve_credits_for_lease(
    engine: Engine,
    *,
    entertainment_session_id: UUID | str,
    sequence_number: int,
    requested_seconds: int,
    idempotency_key: str,
    max_lease_seconds: int = DEFAULT_MAX_LEASE_SECONDS,
) -> LeaseReservationResult:
    """Atomically reserve credits for a new lease inside BEGIN IMMEDIATE.

    Issuance and expiry timestamps are resolved exclusively from the trusted
    server UTC clock inside the write transaction.
    """
    validated_session_id = _validate_uuidv4(
        entertainment_session_id, field_name="entertainment_session_id"
    )
    with immediate_transaction(engine) as session:
        return reserve_credits_for_lease_in_tx(
            session,
            entertainment_session_id=validated_session_id,
            sequence_number=sequence_number,
            requested_seconds=requested_seconds,
            idempotency_key=idempotency_key,
            max_lease_seconds=max_lease_seconds,
        )


def _allocate_and_consume_reserved_lots(
    session: Session,
    *,
    spend_tx: WalletTransaction,
    active_reservations: list[CreditLotReservation],
    spend_seconds: int,
    resolved_now: datetime,
) -> int:
    """Consume reserved credit FIFO, write WalletAllocations, and resolve reservations.

    Returns total unused seconds released across the lease's reservations.
    """
    remaining_to_consume = spend_seconds
    total_released = 0

    for res in active_reservations:
        lot = session.get(CreditLot, res.credit_lot_id)
        if lot is None:
            raise InternalError("Reservation references missing credit lot.")
        if lot.remaining_seconds < res.reserved_seconds:
            raise InternalError("Credit lot remaining_seconds is below active reservation.")

        consumed = min(remaining_to_consume, res.reserved_seconds)
        released = res.reserved_seconds - consumed
        remaining_to_consume -= consumed
        total_released += released

        if consumed > 0:
            lot.remaining_seconds -= consumed
            if lot.remaining_seconds == 0:
                wallet_repository.mark_lot_depleted(session, lot, updated_at=resolved_now)
            else:
                lot.updated_at = resolved_now
                session.flush()

            wallet_repository.create_allocation(
                session,
                WalletAllocation(
                    transaction_id=spend_tx.id,
                    credit_lot_id=lot.id,
                    seconds_deducted=consumed,
                    created_at=resolved_now,
                ),
            )

        if consumed == res.reserved_seconds:
            res_status = "consumed"
        elif consumed > 0:
            res_status = "partially_consumed"
        else:
            res_status = "released"

        wallet_repository.resolve_reservation(
            session,
            res,
            consumed_seconds=consumed,
            released_seconds=released,
            status=res_status,
            resolved_at=resolved_now,
        )

    if remaining_to_consume != 0:
        raise InternalError("Active lease reservations could not cover spend_seconds.")

    return total_released


def settle_lease_reservation_in_tx(
    session: Session,
    *,
    lease_id: UUID | str,
    reported_active_seconds: int,
    idempotency_key: str,
    description: str | None = None,
    now_utc: datetime | None = None,
) -> LeaseSettlementResult:
    """Atomically settle an active or unsettled_missing lease report (including 0s)."""
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    validated_reported = _validate_strict_int(
        reported_active_seconds, field_name="reported_active_seconds", minimum=0
    )
    normalized_key = validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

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
        if existing_by_lease.idempotency_key != normalized_key:
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message="Lease has already been settled with a different idempotency key.",
                details={"lease_id": str(validated_lease_id)},
            )
        if existing_by_lease.reported_active_seconds != validated_reported:
            raise ConflictError(
                code="IDEMPOTENCY_KEY_CONFLICT",
                message="Idempotency-Key was already used for this lease with a different reported_active_seconds.",
                details={
                    "lease_id": str(validated_lease_id),
                    "idempotency_key": normalized_key,
                },
            )
        all_res = wallet_repository.list_reservations_for_lease(session, lease.id)
        released_sum = sum(r.released_seconds for r in all_res)
        return LeaseSettlementResult(
            lease_id=lease.id,
            report_id=existing_by_lease.id,
            entertainment_session_id=lease.entertainment_session_id,
            reported_active_seconds=existing_by_lease.reported_active_seconds,
            released_seconds=released_sum,
            settlement_outcome=existing_by_lease.settlement_outcome,  # type: ignore[arg-type]
            transaction_id=existing_by_lease.wallet_transaction_id,
            idempotency_key=normalized_key,
            available_balance_seconds=wallet_repository.sum_available_balance(
                session, now_utc=resolved_now
            ),
            reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
                session
            ),
            replayed=True,
        )

    if existing_by_key is not None:
        raise ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used for another lease settlement.",
            details={"idempotency_key": normalized_key, "lease_id": str(validated_lease_id)},
        )

    if lease is None:
        raise NotFoundError(
            code="LEASE_NOT_FOUND",
            message=f"Entertainment lease {validated_lease_id} was not found.",
            details={"lease_id": str(validated_lease_id)},
        )

    if lease.status not in ("active", "unsettled_missing"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot settle lease in status {lease.status!r}.",
            details={"lease_id": str(lease.id), "status": lease.status},
        )

    active_reservations = wallet_repository.list_reservations_for_lease(
        session, lease.id, active_only=True
    )
    total_reserved = sum(r.reserved_seconds for r in active_reservations)
    if total_reserved != lease.authorized_seconds:
        raise InternalError(
            "Active reservations do not match lease authorized_seconds."
        )

    if validated_reported > lease.authorized_seconds or validated_reported > total_reserved:
        raise ValidationError(
            "reported_active_seconds cannot exceed lease authorized_seconds or reserved seconds.",
            details={
                "reported_active_seconds": validated_reported,
                "authorized_seconds": lease.authorized_seconds,
                "reserved_seconds": total_reserved,
            },
        )

    if validated_reported == 0:
        for res in active_reservations:
            wallet_repository.resolve_reservation(
                session,
                res,
                consumed_seconds=0,
                released_seconds=res.reserved_seconds,
                status="released",
                resolved_at=resolved_now,
            )
        released_seconds = total_reserved
        spend_tx_id: UUID | None = None
        outcome: Literal["settled_spend", "settled_zero"] = "settled_zero"
    else:
        spend_tx = WalletTransaction(
            focus_session_id=None,
            entertainment_session_id=lease.entertainment_session_id,
            entertainment_lease_id=lease.id,
            policy_id=None,
            transaction_type="spend",
            amount_seconds=-validated_reported,
            description=description or f"Settled {validated_reported}s for lease {lease.id}",
            idempotency_key=normalized_key,
            created_at=resolved_now,
        )
        wallet_repository.create_transaction(session, spend_tx)
        released_seconds = _allocate_and_consume_reserved_lots(
            session,
            spend_tx=spend_tx,
            active_reservations=active_reservations,
            spend_seconds=validated_reported,
            resolved_now=resolved_now,
        )
        spend_tx_id = spend_tx.id
        outcome = "settled_spend"

    lease.status = "settled"
    lease.updated_at = resolved_now
    session.flush()

    report = EntertainmentLeaseReport(
        lease_id=lease.id,
        reported_active_seconds=validated_reported,
        idempotency_key=normalized_key,
        settlement_outcome=outcome,
        wallet_transaction_id=spend_tx_id,
        reported_at=resolved_now,
        created_at=resolved_now,
    )
    wallet_repository.create_lease_report(session, report)

    # Materialize any overdue unreserved lots (including overdue lots whose reservation just resolved).
    materialize_expired_lots(session, now_utc=resolved_now)

    return LeaseSettlementResult(
        lease_id=lease.id,
        report_id=report.id,
        entertainment_session_id=lease.entertainment_session_id,
        reported_active_seconds=validated_reported,
        released_seconds=released_seconds,
        settlement_outcome=outcome,
        transaction_id=spend_tx_id,
        idempotency_key=normalized_key,
        available_balance_seconds=wallet_repository.sum_available_balance(
            session, now_utc=resolved_now
        ),
        reserved_balance_seconds=wallet_repository.sum_total_active_reserved_seconds(
            session
        ),
        replayed=False,
    )


def settle_lease_reservation(
    engine: Engine,
    *,
    lease_id: UUID | str,
    reported_active_seconds: int,
    idempotency_key: str,
    description: str | None = None,
    now_utc: datetime | None = None,
) -> LeaseSettlementResult:
    """Atomically settle a lease usage report inside BEGIN IMMEDIATE."""
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    with immediate_transaction(engine) as session:
        return settle_lease_reservation_in_tx(
            session,
            lease_id=validated_lease_id,
            reported_active_seconds=reported_active_seconds,
            idempotency_key=idempotency_key,
            description=description,
            now_utc=now_utc,
        )


def mark_lease_unsettled_missing_in_tx(
    session: Session,
    *,
    lease_id: UUID | str,
    now_utc: datetime | None = None,
) -> EntertainmentSessionLease:
    """Transition an active lease to unsettled_missing without releasing reservations."""
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    lease = wallet_repository.get_lease_by_id(session, validated_lease_id)
    if lease is None:
        raise NotFoundError(
            code="LEASE_NOT_FOUND",
            message=f"Entertainment lease {validated_lease_id} was not found.",
            details={"lease_id": str(validated_lease_id)},
        )
    if lease.status == "unsettled_missing":
        return lease
    if lease.status != "active":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot mark lease in status {lease.status!r} as unsettled_missing.",
            details={"lease_id": str(lease.id), "status": lease.status},
        )
    lease.status = "unsettled_missing"
    lease.updated_at = resolved_now
    session.flush()
    return lease


def mark_lease_unsettled_missing(
    engine: Engine,
    *,
    lease_id: UUID | str,
    now_utc: datetime | None = None,
) -> EntertainmentSessionLease:
    """Atomically mark an active lease as unsettled_missing inside BEGIN IMMEDIATE."""
    validated_lease_id = _validate_uuidv4(lease_id, field_name="lease_id")
    with immediate_transaction(engine) as session:
        return mark_lease_unsettled_missing_in_tx(
            session,
            lease_id=validated_lease_id,
            now_utc=now_utc,
        )


def reconcile_wallet_state(
    session: Session,
    *,
    now_utc: datetime | None = None,
) -> WalletReconciliationSnapshot:
    """Compute mutually exclusive accounting categories and verify ledger reconciliation."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    ledger = wallet_repository.sum_ledger_balance(session)
    spendable = wallet_repository.sum_available_balance(session, now_utc=resolved_now)
    reserved = wallet_repository.sum_total_active_reserved_seconds(session)
    overdue_unreserved = wallet_repository.sum_overdue_unreserved_seconds(
        session, now_utc=resolved_now
    )
    total_remaining = wallet_repository.sum_all_lot_remaining_seconds(session)

    if spendable + reserved + overdue_unreserved != total_remaining or total_remaining != ledger:
        raise InternalError(
            "Wallet accounting reconciliation invariant violated.",
            details={
                "ledger": ledger,
                "spendable_unexpired": spendable,
                "active_reserved": reserved,
                "overdue_unreserved": overdue_unreserved,
                "total_lot_remaining": total_remaining,
            },
        )

    return WalletReconciliationSnapshot(
        ledger_balance_seconds=ledger,
        spendable_unexpired_seconds=spendable,
        active_reserved_seconds=reserved,
        overdue_unreserved_seconds=overdue_unreserved,
        total_lot_remaining_seconds=total_remaining,
        as_of=resolved_now,
    )


def get_wallet_summary(
    session: Session,
    *,
    now_utc: datetime | None = None,
) -> WalletSummaryResponse:
    """Return strictly read-only spendable balance, reserved balance, cap, and active lots."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    active_policies = policy_repository.list_active_policies(session)
    if len(active_policies) == 0:
        logger.error("Wallet summary integrity error: no active reward policy exists.")
        raise InternalError("Active reward policy is missing.")
    if len(active_policies) > 1:
        logger.error(
            "Wallet summary integrity error: found %d active reward policies.",
            len(active_policies),
        )
        raise InternalError("Multiple active reward policies exist.")

    active_policy = active_policies[0]
    lots = wallet_repository.list_available_active_lots(session, now_utc=resolved_now)
    reserved_map = wallet_repository.sum_active_reserved_by_lot(
        session, lot_ids=[lot.id for lot in lots]
    )
    lot_responses: list[CreditLotResponse] = []
    available_balance = 0
    for lot in lots:
        reserved = reserved_map.get(lot.id, 0)
        spendable = lot.remaining_seconds - reserved
        available_balance += spendable
        lot_responses.append(
            CreditLotResponse(
                id=lot.id,
                earn_transaction_id=lot.earn_transaction_id,
                initial_seconds=lot.initial_seconds,
                remaining_seconds=lot.remaining_seconds,
                reserved_seconds=reserved,
                spendable_seconds=spendable,
                expires_at=coerce_utc(lot.expires_at),
                created_at=coerce_utc(lot.created_at),
            )
        )

    reserved_balance = wallet_repository.sum_total_active_reserved_seconds(session)

    return WalletSummaryResponse(
        available_balance_seconds=available_balance,
        reserved_balance_seconds=reserved_balance,
        max_balance_seconds=active_policy.max_balance_seconds,
        active_lots=lot_responses,
        as_of=resolved_now,
    )


def list_wallet_transactions(
    session: Session,
    *,
    transaction_type: Literal["earn", "spend", "expire"] | None = None,
    limit: int = 20,
    offset: int = 0,
) -> WalletTransactionsPageResponse:
    """Return strictly read-only paginated ledger history without idempotency keys."""
    if transaction_type is not None and transaction_type not in _VALID_TRANSACTION_TYPES:
        raise ValidationError(
            f"Invalid transaction_type {transaction_type!r}; expected one of {sorted(_VALID_TRANSACTION_TYPES)}."
        )
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
        raise ValidationError("limit must be an integer between 1 and 100.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")

    rows = wallet_repository.list_transactions(
        session,
        transaction_type=transaction_type,
        limit=limit,
        offset=offset,
    )
    total = wallet_repository.count_transactions(session, transaction_type=transaction_type)

    return WalletTransactionsPageResponse(
        items=[WalletTransactionResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
