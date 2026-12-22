"""Pydantic schemas for manual focus sessions, segments, and recovery reviews."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from app.core.constants import POSTGRES_INT32_MAX
from app.schemas.common import UtcDateTime

FOCUS_TITLE_MAX_LENGTH = 120
FOCUS_CATEGORY_MAX_LENGTH = 50
FOCUS_NOTES_MAX_LENGTH = 2000
FOCUS_REVIEW_NOTE_MAX_LENGTH = 1000

FocusStatus = Literal["active", "paused", "needs_review", "completed", "cancelled"]
FocusMode = Literal["manual_online", "manual_offline"]
FocusReviewAction = Literal["adjust_and_complete", "discard_session"]


class FocusSessionStartRequest(BaseModel):
    """Payload for starting a new manual focus session."""

    model_config = ConfigDict(extra="forbid")

    title: StrictStr
    category: StrictStr
    notes: StrictStr | None = None
    session_mode: FocusMode = "manual_online"

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("title must not be empty or whitespace-only.")
        if len(stripped) > FOCUS_TITLE_MAX_LENGTH:
            raise ValueError(f"title must be at most {FOCUS_TITLE_MAX_LENGTH} characters.")
        return stripped

    @field_validator("category")
    @classmethod
    def _validate_category(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("category must not be empty or whitespace-only.")
        if len(stripped) > FOCUS_CATEGORY_MAX_LENGTH:
            raise ValueError(f"category must be at most {FOCUS_CATEGORY_MAX_LENGTH} characters.")
        return stripped

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if len(stripped) > FOCUS_NOTES_MAX_LENGTH:
            raise ValueError(f"notes must be at most {FOCUS_NOTES_MAX_LENGTH} characters.")
        return stripped


class FocusSessionReviewRequest(BaseModel):
    """Payload for reviewing and resolving a needs_review focus session."""

    model_config = ConfigDict(extra="forbid")

    action: FocusReviewAction
    approved_active_seconds: StrictInt | None = Field(
        default=None,
        ge=0,
        le=POSTGRES_INT32_MAX,
    )
    review_note: StrictStr

    @field_validator("review_note")
    @classmethod
    def _validate_review_note(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("review_note must not be empty or whitespace-only.")
        if len(stripped) > FOCUS_REVIEW_NOTE_MAX_LENGTH:
            raise ValueError(
                f"review_note must be at most {FOCUS_REVIEW_NOTE_MAX_LENGTH} characters."
            )
        return stripped

    @model_validator(mode="after")
    def _validate_action_fields(self) -> "FocusSessionReviewRequest":
        if self.action == "adjust_and_complete" and self.approved_active_seconds is None:
            raise ValueError("approved_active_seconds is required for adjust_and_complete.")
        if self.action == "discard_session" and self.approved_active_seconds is not None:
            raise ValueError("approved_active_seconds must not be provided for discard_session.")
        return self


class FocusSessionSegmentResponse(BaseModel):
    """Public representation of a continuous active work segment."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    focus_session_id: UUID
    segment_index: int
    started_at: UtcDateTime
    ended_at: UtcDateTime | None
    duration_seconds: int | None
    created_at: UtcDateTime


class FocusSessionReviewAuditResponse(BaseModel):
    """Public representation of an immutable recovery review audit entry."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    focus_session_id: UUID
    action: FocusReviewAction
    previous_status: str
    raw_elapsed_seconds: int
    approved_active_seconds: int
    review_note: str
    reviewed_at: UtcDateTime
    created_at: UtcDateTime


class FocusSessionPolicyAuditResponse(BaseModel):
    """Public representation of an immutable policy reassignment audit entry."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    focus_session_id: UUID
    sequence_number: int
    previous_policy_id: UUID
    new_policy_id: UUID
    reason: str
    reassigned_at: UtcDateTime
    created_at: UtcDateTime


class FocusSessionResponse(BaseModel):
    """Summary representation of a manual focus session."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    policy_id: UUID
    title: str
    category: str
    notes: str | None
    session_mode: FocusMode
    is_self_reported: bool
    verification_status: Literal["self_reported"]
    status: FocusStatus
    started_at: UtcDateTime
    paused_at: UtcDateTime | None
    ended_at: UtcDateTime | None
    total_active_seconds: int
    reward_seconds_granted: int | None
    interruption_reason: str | None
    reviewed_at: UtcDateTime | None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class FocusSessionDetailResponse(FocusSessionResponse):
    """Full focus session representation including segments and audit histories."""

    segments: list[FocusSessionSegmentResponse]
    review_audits: list[FocusSessionReviewAuditResponse]
    policy_audits: list[FocusSessionPolicyAuditResponse]


class CurrentFocusSessionResponse(BaseModel):
    """Envelope returned by GET /api/v1/sessions/current."""

    session: FocusSessionDetailResponse | None
    as_of: UtcDateTime


class FocusSessionListResponse(BaseModel):
    """Paginated list of focus sessions ordered newest first."""

    items: list[FocusSessionResponse]
    total: int
    limit: int
    offset: int


class FocusSessionRewardOutcomeResponse(BaseModel):
    """Reward calculation, FIFO debt repayment, and wallet credit summary on completion."""

    total_active_seconds: int
    raw_reward_seconds: int
    threshold_met: bool
    debt_repaid_seconds: int
    requested_reward_seconds: int
    credited_seconds: int
    forfeited_seconds: int
    remaining_outstanding_debt_seconds: int
    transaction_id: UUID | None
    credit_lot_id: UUID | None
    available_balance_seconds: int
    expires_at: UtcDateTime | None


class FocusSessionCompleteResponse(BaseModel):
    """Response payload for POST /api/v1/sessions/{session_id}/complete."""

    focus_session: FocusSessionDetailResponse
    reward: FocusSessionRewardOutcomeResponse


class FocusSessionReviewResponse(BaseModel):
    """Response payload for POST /api/v1/sessions/{session_id}/review."""

    focus_session: FocusSessionDetailResponse
    review_audit: FocusSessionReviewAuditResponse
    reward: FocusSessionRewardOutcomeResponse | None
