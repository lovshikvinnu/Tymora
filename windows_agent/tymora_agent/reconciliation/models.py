"""Strict typed models and schema parser for ``GET /api/v1/agent/state`` (Slice K)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Literal
from uuid import UUID

from tymora_agent.security.ed25519_verify import (
    VerifiedKeyRevocationList,
    VerifiedLeaseContract,
)

ReconciliationStatus = Literal["reconciled", "recovering", "needs_attention"]

_LOWER_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")

_TOP_KEYS = frozenset(
    {
        "device",
        "session",
        "current_lease",
        "active_command_summary",
        "targets",
        "target_exclusions",
        "key_revocation_list",
        "entitlement",
        "server_time",
    }
)
_DEVICE_KEYS = frozenset(
    {"device_id", "display_name", "status", "target_version", "target_hash", "last_seen_at"}
)
_SESSION_KEYS = frozenset(
    {
        "id",
        "device_id",
        "status",
        "started_at",
        "paused_at",
        "total_active_seconds",
        "credits_deducted_seconds",
    }
)
_LEASE_KEYS = frozenset(
    {
        "lease_id",
        "entertainment_session_id",
        "device_id",
        "sequence_number",
        "entitlement_type",
        "authorized_seconds",
        "status",
        "issued_at",
        "expires_at",
        "target_snapshot_id",
        "target_snapshot_hash",
        "signing_key_id",
        "contract_version",
        "extension_authorization_id",
    }
)
_COMMAND_KEYS = frozenset(
    {"command_id", "command_type", "status", "lease_id", "sequence_number"}
)
_TARGETS_KEYS = frozenset(
    {
        "target_version",
        "target_hash",
        "snapshot_id",
        "canonical_json",
        "effective_target_keys",
        "items",
    }
)
_TARGET_ITEM_KEYS = frozenset(
    {
        "target_id",
        "target_key",
        "display_name",
        "enabled",
        "force_terminate",
        "effectively_excluded",
    }
)
_TARGET_EXCLUSION_KEYS = frozenset(
    {
        "exclusion_id",
        "target_id",
        "target_key",
        "target_display_name",
        "status",
        "duration_seconds",
        "requested_at",
        "effective_at",
        "expires_at",
        "restoration_requested_at",
        "restoration_reason",
        "remaining_seconds",
        "effectively_excluded",
        "expiry_elapsed",
    }
)
_ENTITLEMENT_KEYS = frozenset(
    {
        "available_wallet_seconds",
        "reserved_wallet_seconds",
        "has_active_extension_authorization",
        "extension_remaining_exposure_seconds",
        "max_lease_seconds",
    }
)
_KRL_ENVELOPE_KEYS = frozenset({"revocation_list", "root_signature"})


class StateValidationError(ValueError):
    """Raised when ``GET /api/v1/agent/state`` fails strict schema or consistency validation."""


def _require_mapping(value: Any, keys: frozenset[str], label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value.keys()) != keys:
        raise StateValidationError(f"{label} keys do not match AgentStateResponse contract.")
    return value


def _req_uuidv4(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise StateValidationError(f"{label} must be a UUIDv4 string.")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise StateValidationError(f"{label} is not a valid UUID.") from exc
    if parsed.version != 4 or str(parsed) != value:
        raise StateValidationError(f"{label} must be a canonical lowercase UUIDv4 string.")
    return value


def _opt_uuidv4(value: Any, label: str) -> str | None:
    return None if value is None else _req_uuidv4(value, label)


def _req_str(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise StateValidationError(f"{label} must be a string.")
    if not allow_empty and not value.strip():
        raise StateValidationError(f"{label} must be a non-empty string.")
    return value


def _req_sha256(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _LOWER_HEX_64_RE.fullmatch(value):
        raise StateValidationError(f"{label} must be a lowercase 64-char hex SHA-256.")
    return value


def _opt_sha256(value: Any, label: str) -> str | None:
    return None if value is None else _req_sha256(value, label)


def _req_int(value: Any, label: str, *, min_value: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < min_value:
        raise StateValidationError(f"{label} must be an integer >= {min_value}.")
    return value


def _opt_int(value: Any, label: str, *, min_value: int = 0) -> int | None:
    return None if value is None else _req_int(value, label, min_value=min_value)


def _req_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise StateValidationError(f"{label} must be a strict boolean.")
    return value


def _req_utc_datetime(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise StateValidationError(f"{label} must be a UTC ISO-8601 timestamp string.")
    normalized = value
    if value.endswith("Z"):
        normalized = value[:-1] + "+00:00"
    elif not value.endswith("+00:00"):
        raise StateValidationError(f"{label} must explicitly use UTC ('Z' or '+00:00').")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise StateValidationError(f"{label} is not a valid ISO-8601 timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise StateValidationError(f"{label} must be timezone-aware UTC.")
    return parsed.astimezone(timezone.utc)


def _opt_utc_datetime(value: Any, label: str) -> datetime | None:
    return None if value is None else _req_utc_datetime(value, label)


@dataclass(frozen=True, slots=True)
class AgentDeviceSnapshot:
    device_id: str
    display_name: str
    status: str
    target_version: int
    target_hash: str
    last_seen_at: datetime | None


@dataclass(frozen=True, slots=True)
class AgentSessionSnapshot:
    id: str
    device_id: str
    status: str
    started_at: datetime
    paused_at: datetime | None
    total_active_seconds: int
    credits_deducted_seconds: int | None


@dataclass(frozen=True, slots=True)
class AgentLeaseSnapshot:
    lease_id: str
    entertainment_session_id: str
    device_id: str | None
    sequence_number: int
    entitlement_type: str
    authorized_seconds: int
    status: str
    issued_at: datetime
    expires_at: datetime
    target_snapshot_id: str | None
    target_snapshot_hash: str | None
    signing_key_id: str | None
    contract_version: int | None
    extension_authorization_id: str | None


@dataclass(frozen=True, slots=True)
class AgentActiveCommandSnapshot:
    command_id: str
    command_type: str
    status: str
    lease_id: str | None
    sequence_number: int


@dataclass(frozen=True, slots=True)
class AgentTargetItemSnapshot:
    target_id: str
    target_key: str
    display_name: str
    enabled: bool
    force_terminate: bool
    effectively_excluded: bool


@dataclass(frozen=True, slots=True)
class AgentTargetExclusionSnapshot:
    exclusion_id: str
    target_id: str
    target_key: str
    target_display_name: str
    status: str
    duration_seconds: int
    requested_at: datetime
    effective_at: datetime | None
    expires_at: datetime | None
    restoration_requested_at: datetime | None
    restoration_reason: str | None
    remaining_seconds: int | None
    effectively_excluded: bool
    expiry_elapsed: bool


@dataclass(frozen=True, slots=True)
class AgentTargetsSnapshot:
    target_version: int
    target_hash: str
    snapshot_id: str | None
    canonical_json: str
    effective_target_keys: tuple[str, ...]
    items: tuple[AgentTargetItemSnapshot, ...]


@dataclass(frozen=True, slots=True)
class AgentEntitlementSnapshot:
    available_wallet_seconds: int
    reserved_wallet_seconds: int
    has_active_extension_authorization: bool
    extension_remaining_exposure_seconds: int
    max_lease_seconds: int


@dataclass(frozen=True, slots=True)
class AgentStateSnapshot:
    device: AgentDeviceSnapshot
    session: AgentSessionSnapshot | None
    current_lease: AgentLeaseSnapshot | None
    active_command_summary: AgentActiveCommandSnapshot | None
    targets: AgentTargetsSnapshot
    target_exclusions: tuple[AgentTargetExclusionSnapshot, ...]
    key_revocation_list_envelope: dict[str, Any]
    entitlement: AgentEntitlementSnapshot
    server_time: datetime


@dataclass(frozen=True, slots=True)
class ReconciliationOutcome:
    """Result of one fail-closed backend state reconciliation cycle."""

    status: ReconciliationStatus
    reason_code: str
    detail: str
    health_state: Literal["healthy", "recovering", "needs_attention"]
    state: AgentStateSnapshot | None = None
    verified_krl: VerifiedKeyRevocationList | None = None
    verified_lease: VerifiedLeaseContract | None = None
    pending_outbox_lease_ids: tuple[str, ...] = ()
    unverified_active_lease: bool = False


def parse_agent_state(data: Mapping[str, Any]) -> AgentStateSnapshot:
    """Strictly parse and validate an ``AgentStateResponse`` JSON mapping."""
    top = _require_mapping(data, _TOP_KEYS, "agent_state")

    d_raw = _require_mapping(top["device"], _DEVICE_KEYS, "device")
    d_status = _req_str(d_raw["status"], "device.status")
    if d_status not in ("active", "revoked"):
        raise StateValidationError("device.status must be 'active' or 'revoked'.")
    device = AgentDeviceSnapshot(
        device_id=_req_uuidv4(d_raw["device_id"], "device.device_id"),
        display_name=_req_str(d_raw["display_name"], "device.display_name"),
        status=d_status,
        target_version=_req_int(d_raw["target_version"], "device.target_version", min_value=0),
        target_hash=_req_sha256(d_raw["target_hash"], "device.target_hash"),
        last_seen_at=_opt_utc_datetime(d_raw["last_seen_at"], "device.last_seen_at"),
    )

    session: AgentSessionSnapshot | None = None
    if top["session"] is not None:
        s_raw = _require_mapping(top["session"], _SESSION_KEYS, "session")
        s_status = _req_str(s_raw["status"], "session.status")
        if s_status not in ("active", "paused", "completed"):
            raise StateValidationError("session.status is invalid.")
        session = AgentSessionSnapshot(
            id=_req_uuidv4(s_raw["id"], "session.id"),
            device_id=_req_uuidv4(s_raw["device_id"], "session.device_id"),
            status=s_status,
            started_at=_req_utc_datetime(s_raw["started_at"], "session.started_at"),
            paused_at=_opt_utc_datetime(s_raw["paused_at"], "session.paused_at"),
            total_active_seconds=_req_int(
                s_raw["total_active_seconds"], "session.total_active_seconds", min_value=0
            ),
            credits_deducted_seconds=_opt_int(
                s_raw["credits_deducted_seconds"], "session.credits_deducted_seconds", min_value=0
            ),
        )

    current_lease: AgentLeaseSnapshot | None = None
    if top["current_lease"] is not None:
        l_raw = _require_mapping(top["current_lease"], _LEASE_KEYS, "current_lease")
        l_ent = _req_str(l_raw["entitlement_type"], "current_lease.entitlement_type")
        if l_ent not in ("wallet", "extension"):
            raise StateValidationError("current_lease.entitlement_type is invalid.")
        l_status = _req_str(l_raw["status"], "current_lease.status")
        if l_status not in ("active", "unsettled_missing", "settled", "cancelled"):
            raise StateValidationError("current_lease.status is invalid.")
        issued_at = _req_utc_datetime(l_raw["issued_at"], "current_lease.issued_at")
        expires_at = _req_utc_datetime(l_raw["expires_at"], "current_lease.expires_at")
        if issued_at >= expires_at:
            raise StateValidationError("current_lease.issued_at must be strictly before expires_at.")
        current_lease = AgentLeaseSnapshot(
            lease_id=_req_uuidv4(l_raw["lease_id"], "current_lease.lease_id"),
            entertainment_session_id=_req_uuidv4(
                l_raw["entertainment_session_id"], "current_lease.entertainment_session_id"
            ),
            device_id=_opt_uuidv4(l_raw["device_id"], "current_lease.device_id"),
            sequence_number=_req_int(
                l_raw["sequence_number"], "current_lease.sequence_number", min_value=1
            ),
            entitlement_type=l_ent,
            authorized_seconds=_req_int(
                l_raw["authorized_seconds"], "current_lease.authorized_seconds", min_value=1
            ),
            status=l_status,
            issued_at=issued_at,
            expires_at=expires_at,
            target_snapshot_id=_opt_uuidv4(
                l_raw["target_snapshot_id"], "current_lease.target_snapshot_id"
            ),
            target_snapshot_hash=_opt_sha256(
                l_raw["target_snapshot_hash"], "current_lease.target_snapshot_hash"
            ),
            signing_key_id=(
                None
                if l_raw["signing_key_id"] is None
                else _req_str(l_raw["signing_key_id"], "current_lease.signing_key_id")
            ),
            contract_version=_opt_int(
                l_raw["contract_version"], "current_lease.contract_version", min_value=1
            ),
            extension_authorization_id=_opt_uuidv4(
                l_raw["extension_authorization_id"], "current_lease.extension_authorization_id"
            ),
        )

    active_cmd: AgentActiveCommandSnapshot | None = None
    if top["active_command_summary"] is not None:
        c_raw = _require_mapping(
            top["active_command_summary"], _COMMAND_KEYS, "active_command_summary"
        )
        c_type = _req_str(c_raw["command_type"], "active_command_summary.command_type")
        if c_type not in ("pause", "stop"):
            raise StateValidationError("active_command_summary.command_type is invalid.")
        c_status = _req_str(c_raw["status"], "active_command_summary.status")
        if c_status not in ("pending", "acknowledged", "recovery_required"):
            raise StateValidationError("active_command_summary.status is invalid.")
        active_cmd = AgentActiveCommandSnapshot(
            command_id=_req_uuidv4(c_raw["command_id"], "active_command_summary.command_id"),
            command_type=c_type,
            status=c_status,
            lease_id=_opt_uuidv4(c_raw["lease_id"], "active_command_summary.lease_id"),
            sequence_number=_req_int(
                c_raw["sequence_number"], "active_command_summary.sequence_number", min_value=1
            ),
        )

    t_raw = _require_mapping(top["targets"], _TARGETS_KEYS, "targets")
    eff_keys_raw = t_raw["effective_target_keys"]
    if not isinstance(eff_keys_raw, list) or not all(
        isinstance(k, str) and bool(k.strip()) for k in eff_keys_raw
    ):
        raise StateValidationError("targets.effective_target_keys must be a list of non-empty strings.")
    items_raw = t_raw["items"]
    if not isinstance(items_raw, list):
        raise StateValidationError("targets.items must be a list.")
    items: list[AgentTargetItemSnapshot] = []
    for idx, entry in enumerate(items_raw):
        ir = _require_mapping(entry, _TARGET_ITEM_KEYS, f"targets.items[{idx}]")
        items.append(
            AgentTargetItemSnapshot(
                target_id=_req_uuidv4(ir["target_id"], f"targets.items[{idx}].target_id"),
                target_key=_req_str(ir["target_key"], f"targets.items[{idx}].target_key"),
                display_name=_req_str(ir["display_name"], f"targets.items[{idx}].display_name"),
                enabled=_req_bool(ir["enabled"], f"targets.items[{idx}].enabled"),
                force_terminate=_req_bool(
                    ir["force_terminate"], f"targets.items[{idx}].force_terminate"
                ),
                effectively_excluded=_req_bool(
                    ir["effectively_excluded"], f"targets.items[{idx}].effectively_excluded"
                ),
            )
        )
    targets = AgentTargetsSnapshot(
        target_version=_req_int(t_raw["target_version"], "targets.target_version", min_value=0),
        target_hash=_req_sha256(t_raw["target_hash"], "targets.target_hash"),
        snapshot_id=_opt_uuidv4(t_raw["snapshot_id"], "targets.snapshot_id"),
        canonical_json=_req_str(t_raw["canonical_json"], "targets.canonical_json"),
        effective_target_keys=tuple(eff_keys_raw),
        items=tuple(items),
    )

    excl_raw = top["target_exclusions"]
    if not isinstance(excl_raw, list):
        raise StateValidationError("target_exclusions must be a list.")
    exclusions: list[AgentTargetExclusionSnapshot] = []
    for idx, entry in enumerate(excl_raw):
        er = _require_mapping(entry, _TARGET_EXCLUSION_KEYS, f"target_exclusions[{idx}]")
        ex_status = _req_str(er["status"], f"target_exclusions[{idx}].status")
        if ex_status not in ("pending_activation", "active", "pending_restoration"):
            raise StateValidationError(f"target_exclusions[{idx}].status is invalid.")
        reason_raw = er["restoration_reason"]
        if reason_raw is not None and reason_raw not in ("early_restore", "expired"):
            raise StateValidationError(f"target_exclusions[{idx}].restoration_reason is invalid.")
        exclusions.append(
            AgentTargetExclusionSnapshot(
                exclusion_id=_req_uuidv4(
                    er["exclusion_id"], f"target_exclusions[{idx}].exclusion_id"
                ),
                target_id=_req_uuidv4(er["target_id"], f"target_exclusions[{idx}].target_id"),
                target_key=_req_str(er["target_key"], f"target_exclusions[{idx}].target_key"),
                target_display_name=_req_str(
                    er["target_display_name"], f"target_exclusions[{idx}].target_display_name"
                ),
                status=ex_status,
                duration_seconds=_req_int(
                    er["duration_seconds"], f"target_exclusions[{idx}].duration_seconds", min_value=1
                ),
                requested_at=_req_utc_datetime(
                    er["requested_at"], f"target_exclusions[{idx}].requested_at"
                ),
                effective_at=_opt_utc_datetime(
                    er["effective_at"], f"target_exclusions[{idx}].effective_at"
                ),
                expires_at=_opt_utc_datetime(
                    er["expires_at"], f"target_exclusions[{idx}].expires_at"
                ),
                restoration_requested_at=_opt_utc_datetime(
                    er["restoration_requested_at"],
                    f"target_exclusions[{idx}].restoration_requested_at",
                ),
                restoration_reason=reason_raw,
                remaining_seconds=_opt_int(
                    er["remaining_seconds"],
                    f"target_exclusions[{idx}].remaining_seconds",
                    min_value=0,
                ),
                effectively_excluded=_req_bool(
                    er["effectively_excluded"], f"target_exclusions[{idx}].effectively_excluded"
                ),
                expiry_elapsed=_req_bool(
                    er["expiry_elapsed"], f"target_exclusions[{idx}].expiry_elapsed"
                ),
            )
        )

    krl_raw = _require_mapping(
        top["key_revocation_list"], _KRL_ENVELOPE_KEYS, "key_revocation_list"
    )
    if not isinstance(krl_raw["revocation_list"], Mapping) or not isinstance(
        krl_raw["root_signature"], str
    ):
        raise StateValidationError("key_revocation_list envelope fields are invalid.")
    krl_env = {
        "revocation_list": dict(krl_raw["revocation_list"]),
        "root_signature": krl_raw["root_signature"],
    }

    e_raw = _require_mapping(top["entitlement"], _ENTITLEMENT_KEYS, "entitlement")
    entitlement = AgentEntitlementSnapshot(
        available_wallet_seconds=_req_int(
            e_raw["available_wallet_seconds"], "entitlement.available_wallet_seconds", min_value=0
        ),
        reserved_wallet_seconds=_req_int(
            e_raw["reserved_wallet_seconds"], "entitlement.reserved_wallet_seconds", min_value=0
        ),
        has_active_extension_authorization=_req_bool(
            e_raw["has_active_extension_authorization"],
            "entitlement.has_active_extension_authorization",
        ),
        extension_remaining_exposure_seconds=_req_int(
            e_raw["extension_remaining_exposure_seconds"],
            "entitlement.extension_remaining_exposure_seconds",
            min_value=0,
        ),
        max_lease_seconds=_req_int(
            e_raw["max_lease_seconds"], "entitlement.max_lease_seconds", min_value=1
        ),
    )

    server_time = _req_utc_datetime(top["server_time"], "server_time")

    return AgentStateSnapshot(
        device=device,
        session=session,
        current_lease=current_lease,
        active_command_summary=active_cmd,
        targets=targets,
        target_exclusions=tuple(exclusions),
        key_revocation_list_envelope=krl_env,
        entitlement=entitlement,
        server_time=server_time,
    )
