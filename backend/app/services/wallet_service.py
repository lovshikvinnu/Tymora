"""Wallet ledger, credit earning, expiry materialization, and read-only query services."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
from app.models.wallet import CreditLot, WalletAllocation, WalletTransaction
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


@dataclass(frozen=True, slots=True)
class ExpiryMaterializationResult:
    """Summary of overdue credit lots materialized inside a write transaction."""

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


def materialize_expired_lots(
    session: Session,
    now_utc: datetime | None = None,
) -> ExpiryMaterializationResult:
    """Materialize overdue active credit lots inside the caller's BEGIN IMMEDIATE transaction."""
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()
    overdue_lots = wallet_repository.list_overdue_active_lots(session, now_utc=resolved_now)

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
    try:
        validated_focus_session_id = parse_uuidv4(
            focus_session_id, field_name="focus_session_id"
        )
        validated_policy_id = parse_uuidv4(policy_id, field_name="policy_id")
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return validated_focus_session_id, validated_policy_id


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

    materialize_expired_lots(session, now_utc=resolved_now)

    available_balance = wallet_repository.sum_available_balance(session, now_utc=resolved_now)
    headroom = max(0, policy.max_balance_seconds - available_balance)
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


def get_wallet_summary(
    session: Session,
    *,
    now_utc: datetime | None = None,
) -> WalletSummaryResponse:
    """Return strictly read-only live wallet balance, cap, and unexpired active lots."""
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
    available_balance = sum(lot.remaining_seconds for lot in lots)

    return WalletSummaryResponse(
        available_balance_seconds=available_balance,
        max_balance_seconds=active_policy.max_balance_seconds,
        active_lots=[CreditLotResponse.model_validate(lot) for lot in lots],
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
