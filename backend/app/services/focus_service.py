"""Focus session lifecycle, startup recovery, 4h guard, and reward integration."""

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Generic, Literal, TypeVar
from uuid import UUID

from pydantic import ValidationError as PydanticValidationError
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
    to_json_safe_error_data,
)
from app.core.ids import parse_uuidv4
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.debt import DebtRepaymentAllocation, FocusRewardSettlement
from app.models.focus import FocusSession, FocusSessionReviewAudit, FocusSessionSegment
from app.repositories import debt_repository, focus_repository, policy_repository
from app.schemas.focus import (
    CurrentFocusSessionResponse,
    FocusMode,
    FocusReviewAction,
    FocusSessionCompleteResponse,
    FocusSessionDetailResponse,
    FocusSessionListResponse,
    FocusSessionResponse,
    FocusSessionReviewAuditResponse,
    FocusSessionReviewRequest,
    FocusSessionReviewResponse,
    FocusSessionRewardOutcomeResponse,
    FocusSessionStartRequest,
)
from app.services import (
    debt_service,
    idempotency_service,
    policy_service,
    reward_service,
    wallet_service,
)
from app.services.reward_service import RewardPolicyRules

logger = logging.getLogger(__name__)

FOCUS_SEGMENT_MAX_CONTINUOUS_SECONDS = 14_400

INTERRUPTION_REASON_RESTART = "server_restart_open_segment"
INTERRUPTION_REASON_EXCEEDED_4H = "segment_exceeded_4h"

OP_FOCUS_START = "focus_session_start"
OP_FOCUS_COMPLETE = "focus_session_complete"
OP_FOCUS_REVIEW = "focus_session_review"

_VALID_FOCUS_STATUSES = frozenset({"active", "paused", "needs_review", "completed", "cancelled"})

T = TypeVar("T")


class FocusRecoveryIntegrityError(RuntimeError):
    """Raised when focus session/segment state at startup violates recovery invariants."""


@dataclass(frozen=True, slots=True)
class _TxOutcome(Generic[T]):
    """Allows a write transaction to commit state transitions before raising a 409 conflict."""

    value: T | None = None
    conflict_error: ConflictError | None = None


def _resolve_now(now_utc: datetime | None) -> datetime:
    return ensure_utc(now_utc) if now_utc is not None else utc_now()


def _validate_session_id(session_id: UUID | str) -> UUID:
    try:
        return parse_uuidv4(session_id, field_name="session_id")
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _validate_required_idempotency_key(idempotency_key: str | None) -> str:
    if idempotency_key is None or (isinstance(idempotency_key, str) and not idempotency_key.strip()):
        raise BadRequestError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="Idempotency-Key header is required for this operation.",
        )
    return idempotency_service.validate_idempotency_key(idempotency_key)


def _validate_optional_idempotency_key(idempotency_key: str | None) -> str | None:
    if idempotency_key is None:
        return None
    return idempotency_service.validate_idempotency_key(idempotency_key)


def _validate_start_request(
    *,
    title: str,
    category: str,
    notes: str | None,
    session_mode: FocusMode,
) -> FocusSessionStartRequest:
    try:
        return FocusSessionStartRequest.model_validate(
            {
                "title": title,
                "category": category,
                "notes": notes,
                "session_mode": session_mode,
            }
        )
    except PydanticValidationError as exc:
        raise ValidationError(
            "Invalid focus session start parameters.",
            details={"errors": to_json_safe_error_data(exc.errors())},
        ) from exc


def _validate_review_request(
    *,
    action: FocusReviewAction,
    review_note: str,
    approved_active_seconds: int | None,
) -> FocusSessionReviewRequest:
    try:
        return FocusSessionReviewRequest.model_validate(
            {
                "action": action,
                "approved_active_seconds": approved_active_seconds,
                "review_note": review_note,
            }
        )
    except PydanticValidationError as exc:
        raise ValidationError(
            "Invalid focus session review parameters.",
            details={"errors": to_json_safe_error_data(exc.errors())},
        ) from exc


def _compute_elapsed_seconds(
    started_at: datetime,
    ended_at: datetime,
    *,
    clamp_negative: bool = False,
) -> int:
    delta = ended_at - coerce_utc(started_at)
    elapsed = (delta.days * 86_400) + delta.seconds
    if elapsed < 0:
        if clamp_negative:
            return 0
        raise ValidationError("Operation timestamp cannot precede active segment started_at.")
    return elapsed


def _load_session_or_404(session: Session, focus_session_id: UUID) -> FocusSession:
    row = focus_repository.get_session_by_id(session, focus_session_id)
    if row is None:
        raise NotFoundError(
            code="SESSION_NOT_FOUND",
            message=f"Focus session {focus_session_id} was not found.",
            details={"focus_session_id": str(focus_session_id)},
        )
    return row


def _build_detail_response(
    session: Session, focus_session_id: UUID
) -> FocusSessionDetailResponse:
    detail_row = focus_repository.get_session_detail_by_id(session, focus_session_id)
    if detail_row is None:
        raise InternalError("Focus session disappeared inside transaction.")
    return FocusSessionDetailResponse.model_validate(detail_row)


def _assert_no_active_entertainment(session: Session) -> None:
    active_ent = focus_repository.get_active_entertainment_session(session)
    if active_ent is not None:
        raise ConflictError(
            code="CONFLICTING_ACTIVE_SESSION",
            message=(
                "Cannot start or resume a focus session while an entertainment "
                "session is active."
            ),
            details={"conflicting_entertainment_session_id": str(active_ent.id)},
        )


def _require_single_open_segment(
    session: Session, focus_session: FocusSession
) -> FocusSessionSegment:
    open_segments = focus_repository.list_open_segments(session, focus_session.id)
    if len(open_segments) != 1:
        logger.error(
            "Focus session integrity error: active session %s has %d open segments.",
            focus_session.id,
            len(open_segments),
        )
        raise InternalError("Active focus session segment state is corrupted.")
    return open_segments[0]


def _assert_zero_open_segments(session: Session, focus_session: FocusSession) -> None:
    open_segments = focus_repository.list_open_segments(session, focus_session.id)
    if open_segments:
        logger.error(
            "Focus session integrity error: %s session %s unexpectedly has %d open segment(s).",
            focus_session.status,
            focus_session.id,
            len(open_segments),
        )
        raise InternalError(
            f"Non-active focus session ({focus_session.status}) unexpectedly has an open segment."
        )


def _close_active_segment_with_guards(
    session: Session,
    focus_session: FocusSession,
    *,
    resolved_now: datetime,
) -> ConflictError | None:
    """Close open segment on an active session, applying 4h guard and int32 overflow bounds.

    Returns a ConflictError(409 SESSION_NEEDS_REVIEW) after mutating the session to
    needs_review when the open segment exceeds 14,400s so callers commit before raising.
    Raises ValidationError(422) inside the transaction on valid-segment int32 overflow.
    """
    segment = _require_single_open_segment(session, focus_session)
    measured_elapsed = _compute_elapsed_seconds(segment.started_at, resolved_now)

    if measured_elapsed > FOCUS_SEGMENT_MAX_CONTINUOUS_SECONDS:
        persisted_seg_duration = min(measured_elapsed, POSTGRES_INT32_MAX)
        bounded_total = min(
            POSTGRES_INT32_MAX,
            focus_session.total_active_seconds + measured_elapsed,
        )
        segment.ended_at = resolved_now
        segment.duration_seconds = persisted_seg_duration
        focus_session.total_active_seconds = bounded_total
        focus_session.status = "needs_review"
        focus_session.interruption_reason = INTERRUPTION_REASON_EXCEEDED_4H
        focus_session.paused_at = None
        focus_session.updated_at = resolved_now
        session.flush()
        return ConflictError(
            code="SESSION_NEEDS_REVIEW",
            message=(
                "Active focus segment exceeded 4 hours (14,400s) and has been "
                "moved to needs_review for manual recovery."
            ),
            details={
                "focus_session_id": str(focus_session.id),
                "interruption_reason": INTERRUPTION_REASON_EXCEEDED_4H,
                "raw_elapsed_seconds": bounded_total,
            },
        )

    new_total = focus_session.total_active_seconds + measured_elapsed
    if new_total > POSTGRES_INT32_MAX:
        raise ValidationError(
            f"Accumulated session duration exceeds maximum persisted limit of {POSTGRES_INT32_MAX} seconds.",
            details={
                "focus_session_id": str(focus_session.id),
                "max_duration_seconds": POSTGRES_INT32_MAX,
            },
        )

    segment.ended_at = resolved_now
    segment.duration_seconds = measured_elapsed
    focus_session.total_active_seconds = new_total
    focus_session.paused_at = None
    focus_session.updated_at = resolved_now
    session.flush()
    return None


def _settle_completion_reward_in_tx(
    session: Session,
    focus_session: FocusSession,
    *,
    active_seconds: int,
    idempotency_key: str,
    description: str,
    resolved_now: datetime,
) -> FocusSessionRewardOutcomeResponse:
    """Atomically settle gross focus reward: overflow guard -> FIFO debt -> wallet -> completion."""
    # Step 1: Durable settlement guard (fail closed if already settled).
    existing_settlement = debt_repository.get_settlement_by_focus_session(
        session, focus_session.id
    )
    if existing_settlement is not None:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message="Focus session reward has already been settled.",
            details={
                "focus_session_id": str(focus_session.id),
                "settlement_id": str(existing_settlement.id),
            },
        )

    # Step 2: Calculate gross reward and reject signed 32-bit overflow before any writes.
    assigned_policy = policy_repository.get_policy_by_id(session, focus_session.policy_id)
    if assigned_policy is None:
        logger.error(
            "Focus session integrity error: policy %s for session %s does not exist.",
            focus_session.policy_id,
            focus_session.id,
        )
        raise InternalError("Assigned reward policy for focus session is missing.")

    rules = RewardPolicyRules(
        earn_ratio_numerator=assigned_policy.earn_ratio_numerator,
        earn_ratio_denominator=assigned_policy.earn_ratio_denominator,
        min_earning_interval_seconds=assigned_policy.min_earning_interval_seconds,
    )
    reward_calc = reward_service.calculate_reward(active_seconds, rules)
    if reward_calc.raw_reward_seconds > POSTGRES_INT32_MAX:
        raise ValidationError(
            f"Calculated gross reward ({reward_calc.raw_reward_seconds}s) exceeds maximum "
            f"persisted limit of {POSTGRES_INT32_MAX} seconds.",
            details={
                "focus_session_id": str(focus_session.id),
                "raw_reward_seconds": reward_calc.raw_reward_seconds,
                "max_reward_seconds": POSTGRES_INT32_MAX,
            },
        )

    # Step 3: Plan FIFO debt repayment (read-only, fail closed on ledger corruption).
    repayment_plan = debt_service.plan_fifo_repayment_in_tx(
        session, reward_calc.raw_reward_seconds
    )

    # Step 4: Earn only the post-debt remainder into the wallet (preserving cap & expiry).
    earn_result = wallet_service.earn_credits_in_tx(
        session,
        focus_session_id=focus_session.id,
        policy_id=assigned_policy.id,
        requested_reward_seconds=repayment_plan.wallet_requested_seconds,
        idempotency_key=idempotency_key,
        description=description,
        now_utc=resolved_now,
    )
    if earn_result.replayed:
        raise InternalError(
            "Wallet earning reported replay for an unsettled focus session.",
            details={"focus_session_id": str(focus_session.id)},
        )

    cap_forfeited = (
        earn_result.forfeited_seconds
        if earn_result.forfeited_seconds is not None
        else repayment_plan.wallet_requested_seconds - earn_result.credited_seconds
    )

    # Step 5: Persist durable FocusRewardSettlement and non-zero DebtRepaymentAllocations.
    settlement = FocusRewardSettlement(
        focus_session_id=focus_session.id,
        gross_reward_seconds=repayment_plan.gross_reward_seconds,
        debt_repaid_seconds=repayment_plan.debt_repaid_seconds,
        wallet_requested_seconds=repayment_plan.wallet_requested_seconds,
        wallet_granted_seconds=earn_result.credited_seconds,
        cap_forfeited_seconds=cap_forfeited,
        created_at=resolved_now,
    )
    debt_repository.create_focus_reward_settlement(session, settlement)

    for slice_item in repayment_plan.allocations:
        if slice_item.seconds_repaid <= 0:
            continue
        debt_repository.create_debt_repayment_allocation(
            session,
            DebtRepaymentAllocation(
                settlement_id=settlement.id,
                debt_lot_id=slice_item.debt_lot_id,
                seconds_repaid=slice_item.seconds_repaid,
                created_at=resolved_now,
            ),
        )

    post_repayment_debt = debt_repository.sum_outstanding_debt(session)
    if post_repayment_debt != repayment_plan.remaining_outstanding_debt_seconds:
        raise InternalError(
            "Post-settlement outstanding debt does not match FIFO repayment plan.",
            details={
                "focus_session_id": str(focus_session.id),
                "expected_remaining_debt": repayment_plan.remaining_outstanding_debt_seconds,
                "actual_remaining_debt": post_repayment_debt,
            },
        )

    # Step 6: Finalize completed focus session (reward_seconds_granted == actual wallet credit).
    focus_session.status = "completed"
    focus_session.paused_at = None
    focus_session.ended_at = resolved_now
    focus_session.reward_seconds_granted = earn_result.credited_seconds
    focus_session.updated_at = resolved_now
    session.flush()

    return FocusSessionRewardOutcomeResponse(
        total_active_seconds=reward_calc.total_active_seconds,
        raw_reward_seconds=reward_calc.raw_reward_seconds,
        threshold_met=reward_calc.threshold_met,
        debt_repaid_seconds=repayment_plan.debt_repaid_seconds,
        requested_reward_seconds=repayment_plan.wallet_requested_seconds,
        credited_seconds=earn_result.credited_seconds,
        forfeited_seconds=cap_forfeited,
        remaining_outstanding_debt_seconds=post_repayment_debt,
        transaction_id=earn_result.transaction_id,
        credit_lot_id=earn_result.credit_lot_id,
        available_balance_seconds=earn_result.available_balance_seconds,
        expires_at=earn_result.expires_at,
    )


def _translate_start_integrity_error(
    exc: IntegrityError, *, idempotency_key: str | None
) -> TymoraError | None:
    msg = str(exc.orig or exc).lower()
    if "uq_focus_sessions_single_open" in msg:
        return ConflictError(
            code="ACTIVE_SESSION_EXISTS",
            message="A non-terminal focus session already exists.",
        )
    if (
        "uq_idempotency_op_key" in msg
        or "unique constraint failed: idempotency_records.operation, idempotency_records.idempotency_key"
        in msg
    ):
        return ConflictError(
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency-Key has already been used with a different request payload.",
            details={"operation": OP_FOCUS_START, "idempotency_key": idempotency_key},
        )
    return None


def recover_interrupted_focus_sessions(
    engine: Engine,
    *,
    now_utc: datetime | None = None,
) -> int:
    """Validate startup segment invariants and move open-segment active sessions to needs_review.

    Returns the number of interrupted active sessions moved to needs_review.
    Raises FocusRecoveryIntegrityError if corrupted non-active open segments or
    segmentless active sessions exist on startup.
    """
    resolved_now = _resolve_now(now_utc)
    recovered_count = 0

    with immediate_transaction(engine) as session:
        invalid_pairs = focus_repository.list_open_segments_for_non_active_sessions(session)
        if invalid_pairs:
            bad_seg, bad_session = invalid_pairs[0]
            logger.error(
                "Startup recovery integrity failure: %s focus session %s has open segment %s.",
                bad_session.status,
                bad_session.id,
                bad_seg.id,
            )
            raise FocusRecoveryIntegrityError(
                f"Corrupted focus session state on startup: {bad_session.status} session "
                f"{bad_session.id} has an open segment {bad_seg.id}."
            )

        open_sessions = focus_repository.list_open_sessions(session)
        if len(open_sessions) > 1:
            logger.error(
                "Startup recovery integrity failure: found %d non-terminal focus sessions.",
                len(open_sessions),
            )
            raise FocusRecoveryIntegrityError(
                f"Corrupted focus session state on startup: found {len(open_sessions)} non-terminal sessions."
            )

        active_sessions = focus_repository.list_active_sessions(session)
        for focus_session in active_sessions:
            open_segments = focus_repository.list_open_segments(session, focus_session.id)
            if len(open_segments) != 1:
                logger.error(
                    "Startup recovery integrity failure: active session %s has %d open segments.",
                    focus_session.id,
                    len(open_segments),
                )
                raise FocusRecoveryIntegrityError(
                    f"Corrupted focus session state on startup: active session {focus_session.id} "
                    f"has {len(open_segments)} open segments (expected 1)."
                )

            open_seg = open_segments[0]
            measured_elapsed = _compute_elapsed_seconds(
                open_seg.started_at, resolved_now, clamp_negative=True
            )
            persisted_seg_duration = min(measured_elapsed, POSTGRES_INT32_MAX)
            bounded_total = min(
                POSTGRES_INT32_MAX,
                focus_session.total_active_seconds + measured_elapsed,
            )

            open_seg.ended_at = resolved_now
            open_seg.duration_seconds = persisted_seg_duration
            focus_session.total_active_seconds = bounded_total
            focus_session.status = "needs_review"
            focus_session.interruption_reason = INTERRUPTION_REASON_RESTART
            focus_session.paused_at = None
            focus_session.updated_at = resolved_now
            session.flush()

            logger.warning(
                "Startup recovery moved active focus session %s to needs_review (raw_elapsed_seconds=%d).",
                focus_session.id,
                bounded_total,
            )
            recovered_count += 1

    return recovered_count


def start_focus_session(
    engine: Engine,
    *,
    title: str,
    category: str,
    notes: str | None = None,
    session_mode: FocusMode = "manual_online",
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> FocusSessionDetailResponse:
    """Start a new manual focus session inside BEGIN IMMEDIATE, enforcing ADR-010 and Q5/Q6."""
    validated = _validate_start_request(
        title=title,
        category=category,
        notes=notes,
        session_mode=session_mode,
    )
    normalized_key = _validate_optional_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)

    request_hash: str | None = None
    if normalized_key is not None:
        request_hash = idempotency_service.compute_request_hash(
            operation=OP_FOCUS_START,
            target_resource_id=None,
            payload={
                "title": validated.title,
                "category": validated.category,
                "notes": validated.notes,
                "session_mode": validated.session_mode,
            },
        )

    with immediate_transaction(engine) as session:
        if normalized_key is not None and request_hash is not None:
            cached = idempotency_service.lookup_cached_response(
                session,
                operation=OP_FOCUS_START,
                idempotency_key=normalized_key,
                request_hash=request_hash,
                now_utc=resolved_now,
                prune_expired=True,
            )
            if cached is not None:
                return FocusSessionDetailResponse.model_validate_json(cached.body)

        open_sessions = focus_repository.list_open_sessions(session)
        if open_sessions:
            existing = open_sessions[0]
            raise ConflictError(
                code="ACTIVE_SESSION_EXISTS",
                message=(
                    f"Cannot start focus session while session {existing.id} is "
                    f"in {existing.status} state."
                ),
                details={
                    "existing_focus_session_id": str(existing.id),
                    "existing_status": existing.status,
                },
            )

        _assert_no_active_entertainment(session)

        active_policy = policy_service.get_active_policy_or_error(session)

        new_session = FocusSession(
            policy_id=active_policy.id,
            title=validated.title,
            category=validated.category,
            notes=validated.notes,
            session_mode=validated.session_mode,
            is_self_reported=True,
            verification_status="self_reported",
            status="active",
            started_at=resolved_now,
            paused_at=None,
            ended_at=None,
            total_active_seconds=0,
            reward_seconds_granted=None,
            interruption_reason=None,
            reviewed_at=None,
            created_at=resolved_now,
            updated_at=resolved_now,
        )
        try:
            focus_repository.create_session(session, new_session)
            segment = FocusSessionSegment(
                focus_session_id=new_session.id,
                segment_index=1,
                started_at=resolved_now,
                ended_at=None,
                duration_seconds=None,
                created_at=resolved_now,
            )
            focus_repository.create_segment(session, segment)

            response = _build_detail_response(session, new_session.id)
            if normalized_key is not None and request_hash is not None:
                idempotency_service.store_cached_response(
                    session,
                    operation=OP_FOCUS_START,
                    idempotency_key=normalized_key,
                    request_hash=request_hash,
                    response_status=201,
                    response_body=response.model_dump_json(),
                    now_utc=resolved_now,
                )
        except IntegrityError as exc:
            translated = _translate_start_integrity_error(exc, idempotency_key=normalized_key)
            if translated is not None:
                raise translated from exc
            raise

        return response


def pause_focus_session(
    engine: Engine,
    focus_session_id: UUID | str,
    *,
    now_utc: datetime | None = None,
) -> FocusSessionDetailResponse:
    """Pause an active focus session, applying 4h guard with Commit-Before-409 semantics."""
    validated_id = _validate_session_id(focus_session_id)
    resolved_now = _resolve_now(now_utc)

    with immediate_transaction(engine) as session:
        outcome = _pause_in_tx(session, validated_id, resolved_now=resolved_now)

    if outcome.conflict_error is not None:
        raise outcome.conflict_error
    assert outcome.value is not None
    return outcome.value


def _pause_in_tx(
    session: Session, focus_session_id: UUID, *, resolved_now: datetime
) -> _TxOutcome[FocusSessionDetailResponse]:
    focus_session = _load_session_or_404(session, focus_session_id)
    if focus_session.status == "needs_review":
        return _TxOutcome(
            conflict_error=ConflictError(
                code="SESSION_NEEDS_REVIEW",
                message="Focus session is awaiting recovery review and cannot be paused.",
                details={"focus_session_id": str(focus_session.id)},
            )
        )
    if focus_session.status != "active":
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot pause focus session from {focus_session.status} state.",
            details={
                "focus_session_id": str(focus_session.id),
                "current_status": focus_session.status,
            },
        )

    conflict = _close_active_segment_with_guards(
        session, focus_session, resolved_now=resolved_now
    )
    if conflict is not None:
        return _TxOutcome(conflict_error=conflict)

    focus_session.status = "paused"
    focus_session.paused_at = resolved_now
    focus_session.updated_at = resolved_now
    session.flush()
    return _TxOutcome(value=_build_detail_response(session, focus_session.id))


def resume_focus_session(
    engine: Engine,
    focus_session_id: UUID | str,
    *,
    now_utc: datetime | None = None,
) -> FocusSessionDetailResponse:
    """Resume a paused focus session inside BEGIN IMMEDIATE while enforcing ADR-010."""
    validated_id = _validate_session_id(focus_session_id)
    resolved_now = _resolve_now(now_utc)

    with immediate_transaction(engine) as session:
        focus_session = _load_session_or_404(session, validated_id)
        if focus_session.status == "needs_review":
            raise ConflictError(
                code="SESSION_NEEDS_REVIEW",
                message="Focus session is awaiting recovery review and cannot be resumed.",
                details={"focus_session_id": str(focus_session.id)},
            )
        if focus_session.status != "paused":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot resume focus session from {focus_session.status} state.",
                details={
                    "focus_session_id": str(focus_session.id),
                    "current_status": focus_session.status,
                },
            )

        _assert_zero_open_segments(session, focus_session)
        _assert_no_active_entertainment(session)

        next_index = focus_repository.get_max_segment_index(session, focus_session.id) + 1
        new_segment = FocusSessionSegment(
            focus_session_id=focus_session.id,
            segment_index=next_index,
            started_at=resolved_now,
            ended_at=None,
            duration_seconds=None,
            created_at=resolved_now,
        )
        focus_repository.create_segment(session, new_segment)

        focus_session.status = "active"
        focus_session.paused_at = None
        focus_session.updated_at = resolved_now
        session.flush()
        return _build_detail_response(session, focus_session.id)


def complete_focus_session(
    engine: Engine,
    focus_session_id: UUID | str,
    *,
    idempotency_key: str | None,
    now_utc: datetime | None = None,
) -> FocusSessionCompleteResponse:
    """Atomically complete an active or paused focus session and grant rewards."""
    validated_id = _validate_session_id(focus_session_id)
    normalized_key = _validate_required_idempotency_key(idempotency_key)
    resolved_now = _resolve_now(now_utc)
    request_hash = idempotency_service.compute_request_hash(
        operation=OP_FOCUS_COMPLETE,
        target_resource_id=validated_id,
        payload={},
    )

    with immediate_transaction(engine) as session:
        outcome = _complete_in_tx(
            session,
            validated_id,
            normalized_key=normalized_key,
            request_hash=request_hash,
            resolved_now=resolved_now,
        )

    if outcome.conflict_error is not None:
        raise outcome.conflict_error
    assert outcome.value is not None
    return outcome.value


def _complete_in_tx(
    session: Session,
    focus_session_id: UUID,
    *,
    normalized_key: str,
    request_hash: str,
    resolved_now: datetime,
) -> _TxOutcome[FocusSessionCompleteResponse]:
    cached = idempotency_service.lookup_cached_response(
        session,
        operation=OP_FOCUS_COMPLETE,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        now_utc=resolved_now,
        prune_expired=True,
    )
    if cached is not None:
        return _TxOutcome(value=FocusSessionCompleteResponse.model_validate_json(cached.body))

    focus_session = _load_session_or_404(session, focus_session_id)
    if focus_session.status == "needs_review":
        return _TxOutcome(
            conflict_error=ConflictError(
                code="SESSION_NEEDS_REVIEW",
                message="Focus session requires recovery review before completion.",
                details={"focus_session_id": str(focus_session.id)},
            )
        )
    if focus_session.status not in ("active", "paused"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot complete focus session from {focus_session.status} state.",
            details={
                "focus_session_id": str(focus_session.id),
                "current_status": focus_session.status,
            },
        )

    if focus_session.status == "active":
        conflict = _close_active_segment_with_guards(
            session, focus_session, resolved_now=resolved_now
        )
        if conflict is not None:
            return _TxOutcome(conflict_error=conflict)
    else:
        _assert_zero_open_segments(session, focus_session)

    reward_outcome = _settle_completion_reward_in_tx(
        session,
        focus_session,
        active_seconds=focus_session.total_active_seconds,
        idempotency_key=normalized_key,
        description=f"Earned credits for focus session '{focus_session.title}'",
        resolved_now=resolved_now,
    )
    detail = _build_detail_response(session, focus_session.id)
    response = FocusSessionCompleteResponse(focus_session=detail, reward=reward_outcome)

    idempotency_service.store_cached_response(
        session,
        operation=OP_FOCUS_COMPLETE,
        idempotency_key=normalized_key,
        request_hash=request_hash,
        response_status=200,
        response_body=response.model_dump_json(),
        now_utc=resolved_now,
    )
    return _TxOutcome(value=response)


def cancel_focus_session(
    engine: Engine,
    focus_session_id: UUID | str,
    *,
    now_utc: datetime | None = None,
) -> FocusSessionDetailResponse:
    """Cancel an active or paused focus session without granting credits (Q2/Q3-B)."""
    validated_id = _validate_session_id(focus_session_id)
    resolved_now = _resolve_now(now_utc)

    with immediate_transaction(engine) as session:
        outcome = _cancel_in_tx(session, validated_id, resolved_now=resolved_now)

    if outcome.conflict_error is not None:
        raise outcome.conflict_error
    assert outcome.value is not None
    return outcome.value


def _cancel_in_tx(
    session: Session, focus_session_id: UUID, *, resolved_now: datetime
) -> _TxOutcome[FocusSessionDetailResponse]:
    focus_session = _load_session_or_404(session, focus_session_id)
    if focus_session.status == "needs_review":
        return _TxOutcome(
            conflict_error=ConflictError(
                code="SESSION_NEEDS_REVIEW",
                message=(
                    "Focus session in needs_review cannot be cancelled directly; "
                    "use recovery review with discard_session."
                ),
                details={"focus_session_id": str(focus_session.id)},
            )
        )
    if focus_session.status not in ("active", "paused"):
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot cancel focus session from {focus_session.status} state.",
            details={
                "focus_session_id": str(focus_session.id),
                "current_status": focus_session.status,
            },
        )

    if focus_session.status == "active":
        conflict = _close_active_segment_with_guards(
            session, focus_session, resolved_now=resolved_now
        )
        if conflict is not None:
            return _TxOutcome(conflict_error=conflict)
    else:
        _assert_zero_open_segments(session, focus_session)

    focus_session.status = "cancelled"
    focus_session.paused_at = None
    focus_session.ended_at = resolved_now
    focus_session.reward_seconds_granted = 0
    focus_session.updated_at = resolved_now
    session.flush()
    return _TxOutcome(value=_build_detail_response(session, focus_session.id))


def review_focus_session(
    engine: Engine,
    focus_session_id: UUID | str,
    *,
    action: FocusReviewAction,
    review_note: str,
    approved_active_seconds: int | None = None,
    idempotency_key: str | None,
    now_utc: datetime | None = None,
) -> FocusSessionReviewResponse:
    """Resolve an interrupted needs_review focus session with mandatory audit trail."""
    validated_id = _validate_session_id(focus_session_id)
    normalized_key = _validate_required_idempotency_key(idempotency_key)
    validated = _validate_review_request(
        action=action,
        review_note=review_note,
        approved_active_seconds=approved_active_seconds,
    )
    resolved_now = _resolve_now(now_utc)
    request_hash = idempotency_service.compute_request_hash(
        operation=OP_FOCUS_REVIEW,
        target_resource_id=validated_id,
        payload={
            "action": validated.action,
            "approved_active_seconds": validated.approved_active_seconds,
            "review_note": validated.review_note,
        },
    )

    with immediate_transaction(engine) as session:
        cached = idempotency_service.lookup_cached_response(
            session,
            operation=OP_FOCUS_REVIEW,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
            prune_expired=True,
        )
        if cached is not None:
            return FocusSessionReviewResponse.model_validate_json(cached.body)

        focus_session = _load_session_or_404(session, validated_id)
        if focus_session.status != "needs_review":
            raise ConflictError(
                code="INVALID_STATE_TRANSITION",
                message=f"Cannot review focus session in {focus_session.status} state.",
                details={
                    "focus_session_id": str(focus_session.id),
                    "current_status": focus_session.status,
                },
            )

        _assert_zero_open_segments(session, focus_session)
        raw_elapsed_seconds = focus_session.total_active_seconds

        if validated.action == "adjust_and_complete":
            assert validated.approved_active_seconds is not None
            if validated.approved_active_seconds > raw_elapsed_seconds:
                raise ValidationError(
                    "approved_active_seconds cannot exceed bounded raw_elapsed_seconds.",
                    details={
                        "approved_active_seconds": validated.approved_active_seconds,
                        "raw_elapsed_seconds": raw_elapsed_seconds,
                    },
                )
            approved_seconds = validated.approved_active_seconds
        else:
            approved_seconds = 0

        audit = FocusSessionReviewAudit(
            focus_session_id=focus_session.id,
            action=validated.action,
            previous_status="needs_review",
            raw_elapsed_seconds=raw_elapsed_seconds,
            approved_active_seconds=approved_seconds,
            review_note=validated.review_note,
            reviewed_at=resolved_now,
            created_at=resolved_now,
        )
        focus_repository.create_review_audit(session, audit)

        focus_session.total_active_seconds = approved_seconds
        focus_session.reviewed_at = resolved_now

        reward_outcome: FocusSessionRewardOutcomeResponse | None = None
        if validated.action == "adjust_and_complete":
            reward_outcome = _settle_completion_reward_in_tx(
                session,
                focus_session,
                active_seconds=approved_seconds,
                idempotency_key=normalized_key,
                description=f"Earned credits after recovery review for focus session '{focus_session.title}'",
                resolved_now=resolved_now,
            )
        else:
            focus_session.status = "cancelled"
            focus_session.paused_at = None
            focus_session.ended_at = resolved_now
            focus_session.reward_seconds_granted = 0
            focus_session.updated_at = resolved_now
            session.flush()

        detail = _build_detail_response(session, focus_session.id)
        audit_response = FocusSessionReviewAuditResponse.model_validate(audit)
        response = FocusSessionReviewResponse(
            focus_session=detail,
            review_audit=audit_response,
            reward=reward_outcome,
        )

        idempotency_service.store_cached_response(
            session,
            operation=OP_FOCUS_REVIEW,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=response.model_dump_json(),
            now_utc=resolved_now,
        )
        return response


def get_current_focus_session(
    session: Session,
    *,
    now_utc: datetime | None = None,
) -> CurrentFocusSessionResponse:
    """Strictly read-only retrieval of the single non-terminal focus session (Q4-A)."""
    resolved_now = _resolve_now(now_utc)
    open_sessions = focus_repository.list_open_sessions(session)
    if len(open_sessions) > 1:
        logger.error(
            "Focus session integrity error: found %d non-terminal focus sessions.",
            len(open_sessions),
        )
        raise InternalError("Multiple non-terminal focus sessions exist.")
    if not open_sessions:
        return CurrentFocusSessionResponse(session=None, as_of=resolved_now)
    detail = _build_detail_response(session, open_sessions[0].id)
    return CurrentFocusSessionResponse(session=detail, as_of=resolved_now)


def get_focus_session_detail(
    session: Session,
    focus_session_id: UUID | str,
) -> FocusSessionDetailResponse:
    """Strictly read-only detail lookup for a single focus session."""
    validated_id = _validate_session_id(focus_session_id)
    row = focus_repository.get_session_detail_by_id(session, validated_id)
    if row is None:
        raise NotFoundError(
            code="SESSION_NOT_FOUND",
            message=f"Focus session {validated_id} was not found.",
            details={"focus_session_id": str(validated_id)},
        )
    return FocusSessionDetailResponse.model_validate(row)


def list_focus_sessions(
    session: Session,
    *,
    status: Literal["active", "paused", "needs_review", "completed", "cancelled"] | None = None,
    category: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> FocusSessionListResponse:
    """Strictly read-only paginated listing of focus sessions ordered newest first."""
    if status is not None and status not in _VALID_FOCUS_STATUSES:
        raise ValidationError(
            f"Invalid focus status {status!r}; expected one of {sorted(_VALID_FOCUS_STATUSES)}."
        )
    normalized_category: str | None = None
    if category is not None:
        if not isinstance(category, str):
            raise ValidationError("category filter must be a string.")
        stripped = category.strip()
        if stripped:
            normalized_category = stripped

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
        raise ValidationError("limit must be an integer between 1 and 100.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValidationError("offset must be a non-negative integer.")

    rows = focus_repository.list_sessions(
        session,
        status=status,
        category=normalized_category,
        limit=limit,
        offset=offset,
    )
    total = focus_repository.count_sessions(
        session,
        status=status,
        category=normalized_category,
    )
    return FocusSessionListResponse(
        items=[FocusSessionResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
