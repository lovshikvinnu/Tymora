"""Pydantic v2 schemas for Stage 3.3 PR E (T5) agent state and sequential lease APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator


class _StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# GET /api/v1/agent/state
# ---------------------------------------------------------------------------

class AgentDeviceState(BaseModel):
    """Non-secret device identity and target version/hash exposed to the device itself."""

    device_id: UUID
    display_name: str
    status: Literal["active", "revoked"]
    target_version: int
    target_hash: str
    last_seen_at: datetime | None


class AgentSessionState(BaseModel):
    id: UUID
    device_id: UUID
    status: Literal["active", "paused", "completed"]
    started_at: datetime
    paused_at: datetime | None
    total_active_seconds: int
    credits_deducted_seconds: int | None


class AgentLeaseState(BaseModel):
    lease_id: UUID
    entertainment_session_id: UUID
    device_id: UUID | None
    sequence_number: int
    entitlement_type: Literal["wallet", "extension"]
    authorized_seconds: int
    status: Literal["active", "unsettled_missing", "settled", "cancelled"]
    issued_at: datetime
    expires_at: datetime
    target_snapshot_id: UUID | None
    target_snapshot_hash: str | None
    signing_key_id: str | None
    contract_version: int | None
    extension_authorization_id: UUID | None


class AgentActiveCommandSummary(BaseModel):
    """Read-only unresolved command summary (command delivery routes live in PR F)."""

    command_id: UUID
    command_type: Literal["pause", "stop"]
    status: Literal["pending", "acknowledged", "recovery_required"]
    lease_id: UUID | None
    sequence_number: int


class AgentTargetItem(BaseModel):
    target_id: UUID
    target_key: str
    display_name: str
    enabled: bool
    force_terminate: bool
    effectively_excluded: bool = False


class AgentTargetExclusionState(BaseModel):
    """Read-only temporary exclusion visibility exposed to the authenticated device.

    ``expires_at`` is the earliest server UTC time the exclusion becomes eligible for
    restoration. Effective restoration occurs at the next safe boundary; therefore
    ``expiry_elapsed=true`` does NOT mean the target is already restored when
    ``effectively_excluded=true``.
    """

    exclusion_id: UUID
    target_id: UUID
    target_key: str
    target_display_name: str
    status: Literal["pending_activation", "active", "pending_restoration"]
    duration_seconds: int
    requested_at: datetime
    effective_at: datetime | None
    expires_at: datetime | None = Field(
        default=None,
        description=(
            "Earliest server UTC timestamp at which the exclusion becomes eligible "
            "for restoration; effective restoration may occur later at the next safe boundary."
        ),
    )
    restoration_requested_at: datetime | None
    restoration_reason: Literal["early_restore", "expired"] | None
    remaining_seconds: int | None
    effectively_excluded: bool = Field(
        description="True while the target remains omitted from the current effective snapshot."
    )
    expiry_elapsed: bool = Field(
        description=(
            "True when server UTC >= expires_at while still non-terminal; "
            "does NOT mean the target is already restored."
        )
    )


class AgentTargetsState(BaseModel):
    target_version: int
    target_hash: str
    snapshot_id: UUID | None
    canonical_json: str
    effective_target_keys: list[str]
    items: list[AgentTargetItem]


class SignedKeyRevocationListEnvelope(BaseModel):
    revocation_list: dict[str, Any]
    root_signature: str


class SignedCertificateEnvelope(BaseModel):
    certificate: dict[str, Any]
    root_signature: str


class AgentEntitlementState(BaseModel):
    available_wallet_seconds: int
    reserved_wallet_seconds: int
    has_active_extension_authorization: bool
    extension_remaining_exposure_seconds: int
    max_lease_seconds: int


class AgentStateResponse(BaseModel):
    """Strictly non-secret reconciliation snapshot returned by GET /api/v1/agent/state."""

    device: AgentDeviceState
    session: AgentSessionState | None
    current_lease: AgentLeaseState | None
    active_command_summary: AgentActiveCommandSummary | None
    targets: AgentTargetsState
    target_exclusions: list[AgentTargetExclusionState]
    key_revocation_list: SignedKeyRevocationListEnvelope
    entitlement: AgentEntitlementState
    server_time: datetime


# ---------------------------------------------------------------------------
# Signed lease contract & settlement summaries
# ---------------------------------------------------------------------------

class SignedLeaseContract(BaseModel):
    """Ed25519-signed RFC 8785 JCS lease contract with embedded root-signed certificate."""

    payload: dict[str, Any]
    signature: str
    signing_certificate: SignedCertificateEnvelope


class IssuedLeaseResponse(BaseModel):
    lease_id: UUID
    entertainment_session_id: UUID
    device_id: UUID
    sequence_number: int
    entitlement_type: Literal["wallet", "extension"]
    authorized_seconds: int
    issued_at: datetime
    expires_at: datetime
    target_snapshot_id: UUID | None
    target_version: int
    target_snapshot_hash: str
    signing_key_id: str
    contract_version: int
    extension_authorization_id: UUID | None
    available_balance_seconds: int
    reserved_balance_seconds: int
    extension_remaining_exposure_seconds: int
    contract: SignedLeaseContract


class LeaseSettlementResponse(BaseModel):
    lease_id: UUID
    report_id: UUID
    entertainment_session_id: UUID
    entitlement_type: Literal["wallet", "extension"]
    reported_active_seconds: int
    released_seconds: int
    settlement_outcome: Literal["settled_spend", "settled_zero", "settled_debt"]
    wallet_transaction_id: UUID | None
    debt_lot_id: UUID | None
    authorization_status: Literal["active", "consumed", "released", "revoked"] | None
    authorization_consumed_seconds: int | None
    remaining_exposure_seconds: int | None
    outstanding_debt_seconds: int | None
    available_balance_seconds: int
    reserved_balance_seconds: int
    session_total_active_seconds: int
    session_credits_deducted_seconds: int | None
    replayed: bool


# ---------------------------------------------------------------------------
# POST /api/v1/agent/leases/renew
# ---------------------------------------------------------------------------

class PriorLeaseReportInput(_StrictRequestModel):
    lease_id: UUID
    sequence_number: StrictInt = Field(ge=1)
    entitlement_type: Literal["wallet", "extension"]
    reported_active_seconds: StrictInt = Field(ge=0)
    idempotency_key: str | None = Field(default=None, max_length=64)

    @field_validator("sequence_number", "reported_active_seconds", mode="before")
    @classmethod
    def _reject_booleans(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean values are not allowed for integer fields.")
        return value


class LeaseRenewRequest(_StrictRequestModel):
    """Optional prior-lease report for sequential renewal; omitted on initial issuance."""

    prior_report: PriorLeaseReportInput | None = None


class LeaseRenewResponse(BaseModel):
    """HTTP 200 response for initial issuance, sequential renewal, and D2 cutoff."""

    prior_settlement: LeaseSettlementResponse | None
    next_lease: IssuedLeaseResponse | None
    cutoff_required: bool
    denial_reason: Literal["INSUFFICIENT_CREDITS", "EXTENSION_NOT_AVAILABLE"] | None


# ---------------------------------------------------------------------------
# POST /api/v1/agent/leases/{lease_id}/report
# ---------------------------------------------------------------------------

class StandaloneLeaseReportRequest(_StrictRequestModel):
    """Ordinary natural-expiry lease report only (command-bound final reports live in PR F)."""

    entertainment_session_id: UUID
    sequence_number: StrictInt = Field(ge=1)
    entitlement_type: Literal["wallet", "extension"]
    reported_active_seconds: StrictInt = Field(ge=0)

    @field_validator("sequence_number", "reported_active_seconds", mode="before")
    @classmethod
    def _reject_booleans(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean values are not allowed for integer fields.")
        return value
