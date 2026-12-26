"""Stage 3.3 PR D (T4) enforcement target management and canonical snapshot service.

Invariants:
- Targets represent validated executable identities only (never command lines or shell args).
- Canonical target snapshot hashes serialize the sorted enabled target set with strict
  RFC 8785 JCS (UTF-16 code-unit order on target_key) and SHA-256.
- Unchanged-current-hash PUT is a strict zero-write no-op (version unchanged, no snapshot row).
- Changed PUT increments enforcement_devices.target_version, updates target_hash, and appends
  an immutable enforcement_target_snapshots row inside BEGIN IMMEDIATE.
- Reverting to an older hash at a new version is permitted and creates a NEW version and snapshot row.
- Stage 3.3 contract note: PUT /api/v1/devices/{device_id}/targets applies target
  configuration updates immediately even when an entertainment session has an unsettled
  lease or unresolved command, without mutating any already-issued signed lease or
  historical snapshot (each signed lease embeds its own immutable target_snapshot_id and
  target_snapshot_hash). Temporary app exclusions (Stage 3.4 PR E) are separately
  safe-boundary gated per Stage 3.4 architecture §8.2; when PUT removes or disables a
  target with a non-terminal exclusion, that exclusion is cancelled with an audit row
  so no orphaned exclusion can reference a removed/disabled target.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import hashlib
import re
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.ids import new_uuid, parse_uuidv4
from app.core.jcs import canonicalize_jcs
from app.core.time import coerce_utc, ensure_utc, utc_now
from app.database.session import immediate_transaction
from app.models.enforcement import EnforcementDevice, EnforcementTarget, EnforcementTargetSnapshot
from app.repositories import enforcement_repository

_TARGET_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


@dataclass(frozen=True, slots=True)
class TargetInputSpec:
    target_key: str
    display_name: str
    enabled: bool
    force_terminate: bool


@dataclass(frozen=True, slots=True)
class TargetRecordView:
    id: UUID
    device_id: UUID
    target_key: str
    display_name: str
    enabled: bool
    force_terminate: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DeviceTargetsView:
    device_id: UUID
    target_version: int
    target_hash: str
    targets: list[TargetRecordView]
    changed: bool | None = None


def _parse_device_id(device_id: UUID | str) -> UUID:
    try:
        return parse_uuidv4(device_id, field_name="device_id")
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _validate_target_inputs(targets: Sequence[TargetInputSpec]) -> list[TargetInputSpec]:
    validated: list[TargetInputSpec] = []
    seen_keys: set[str] = set()
    for item in targets:
        if not isinstance(item.target_key, str) or not item.target_key or item.target_key != item.target_key.strip():
            raise ValidationError("target_key must be non-empty without surrounding whitespace.")
        if ".." in item.target_key or not _TARGET_KEY_RE.fullmatch(item.target_key):
            raise ValidationError(
                f"Invalid executable identity target_key: {item.target_key!r}."
            )
        norm_key = item.target_key.lower()
        if norm_key in seen_keys:
            raise ValidationError(
                f"Duplicate target_key {item.target_key!r} (case-insensitive) in request."
            )
        seen_keys.add(norm_key)

        if not isinstance(item.display_name, str):
            raise ValidationError("display_name must be a string.")
        trimmed_name = item.display_name.strip()
        if not (1 <= len(trimmed_name) <= 120):
            raise ValidationError("display_name must be 1 to 120 characters after trimming.")
        if not isinstance(item.enabled, bool) or not isinstance(item.force_terminate, bool):
            raise ValidationError("enabled and force_terminate must be booleans.")

        validated.append(
            TargetInputSpec(
                target_key=item.target_key,
                display_name=trimmed_name,
                enabled=item.enabled,
                force_terminate=item.force_terminate,
            )
        )
    return validated


def compute_canonical_target_snapshot(targets: Sequence[TargetInputSpec]) -> tuple[bytes, str]:
    """Build deterministic RFC 8785 JCS bytes and lowercase SHA-256 hex for enabled targets."""
    enabled_sorted = sorted(
        (t for t in targets if t.enabled),
        key=lambda t: t.target_key.encode("utf-16-be"),
    )
    canonical_list = [
        {
            "display_name": t.display_name,
            "force_terminate": t.force_terminate,
            "target_key": t.target_key,
        }
        for t in enabled_sorted
    ]
    canonical_bytes = canonicalize_jcs(canonical_list)
    digest = hashlib.sha256(canonical_bytes).hexdigest()
    return canonical_bytes, digest


def compute_effective_target_snapshot(
    rows: Sequence[EnforcementTarget],
    excluded_target_ids: set[UUID],
) -> tuple[bytes, str]:
    """Compute canonical JCS snapshot bytes and SHA-256 over enabled, non-excluded targets."""
    effective_specs = [
        TargetInputSpec(
            target_key=row.target_key,
            display_name=row.display_name,
            enabled=bool(row.enabled) and row.id not in excluded_target_ids,
            force_terminate=bool(row.force_terminate),
        )
        for row in rows
    ]
    return compute_canonical_target_snapshot(effective_specs)


def sync_effective_target_snapshot_in_tx(
    session: Session,
    *,
    device: EnforcementDevice,
    excluded_target_ids: set[UUID],
    now_utc: datetime,
) -> bool:
    """Append a new immutable target snapshot iff the effective canonical hash changed.

    Returns True if target_version/target_hash advanced and a snapshot row was inserted.
    """
    rows = enforcement_repository.list_targets_for_device(session, device.id)
    canonical_bytes, new_hash = compute_effective_target_snapshot(rows, excluded_target_ids)
    if new_hash == device.target_hash:
        return False

    new_version = device.target_version + 1
    device.target_version = new_version
    device.target_hash = new_hash
    session.flush()

    enforcement_repository.create_target_snapshot(
        session,
        EnforcementTargetSnapshot(
            id=new_uuid(),
            device_id=device.id,
            version=new_version,
            hash=new_hash,
            canonical_json=canonical_bytes.decode("utf-8"),
            created_at=now_utc,
        ),
    )
    return True


def _to_target_view(row: EnforcementTarget) -> TargetRecordView:
    return TargetRecordView(
        id=row.id,
        device_id=row.device_id,
        target_key=row.target_key,
        display_name=row.display_name,
        enabled=bool(row.enabled),
        force_terminate=bool(row.force_terminate),
        created_at=coerce_utc(row.created_at),
        updated_at=coerce_utc(row.updated_at),
    )


def get_device_targets(
    session_factory: sessionmaker[Session],
    *,
    device_id: UUID | str,
) -> DeviceTargetsView:
    """Strictly read-only fetch of a device's targets, version, and current target_hash."""
    parsed_id = _parse_device_id(device_id)
    with session_factory() as session:
        device = enforcement_repository.get_device_by_id(session, parsed_id)
        if device is None:
            raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
        rows = enforcement_repository.list_targets_for_device(session, parsed_id)
        return DeviceTargetsView(
            device_id=device.id,
            target_version=device.target_version,
            target_hash=device.target_hash,
            targets=[_to_target_view(r) for r in rows],
            changed=None,
        )


def replace_device_targets(
    engine: Engine,
    *,
    device_id: UUID | str,
    targets: Sequence[TargetInputSpec],
    now_utc: datetime | None = None,
) -> DeviceTargetsView:
    """Atomically replace a device's target set and version/snapshot when canonical hash changes."""
    from app.services import target_exclusion_service

    parsed_id = _parse_device_id(device_id)
    validated = _validate_target_inputs(targets)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    with immediate_transaction(engine) as session:
        device = enforcement_repository.get_device_by_id(session, parsed_id)
        if device is None:
            raise NotFoundError(code="DEVICE_NOT_FOUND", message="Device was not found.")
        if device.status != "active":
            raise ConflictError(
                code="DEVICE_REVOKED",
                message="Targets cannot be modified for a revoked device.",
            )

        existing_rows = enforcement_repository.list_targets_for_device(session, parsed_id)
        existing_signature = {
            row.target_key: (row.display_name, bool(row.enabled), bool(row.force_terminate))
            for row in existing_rows
        }
        desired_signature = {
            item.target_key: (item.display_name, item.enabled, item.force_terminate)
            for item in validated
        }
        config_changed = desired_signature != existing_signature

        # Identify removed/disabled targets so non-terminal exclusions are cancelled atomically.
        existing_by_key = {row.target_key: row for row in existing_rows}
        desired_by_key = {item.target_key: item for item in validated}
        removed_target_ids = [
            row.id for row in existing_rows if row.target_key not in desired_by_key
        ]
        disabled_target_ids = [
            row.id
            for row in existing_rows
            if row.target_key in desired_by_key
            and bool(row.enabled)
            and not desired_by_key[row.target_key].enabled
        ]

        # Sync mutable enforcement_targets config (historical snapshots remain immutable forever).
        if config_changed:
            for row in existing_rows:
                if row.target_key not in desired_by_key:
                    enforcement_repository.delete_target(session, row)

            for item in validated:
                current = existing_by_key.get(item.target_key)
                if current is None:
                    enforcement_repository.create_target(
                        session,
                        EnforcementTarget(
                            id=new_uuid(),
                            device_id=device.id,
                            target_key=item.target_key,
                            display_name=item.display_name,
                            enabled=item.enabled,
                            force_terminate=item.force_terminate,
                            created_at=resolved_now,
                            updated_at=resolved_now,
                        ),
                    )
                else:
                    if (
                        current.display_name != item.display_name
                        or bool(current.enabled) != item.enabled
                        or bool(current.force_terminate) != item.force_terminate
                    ):
                        current.display_name = item.display_name
                        current.enabled = item.enabled
                        current.force_terminate = item.force_terminate
                        current.updated_at = resolved_now

            session.flush()

            target_exclusion_service.cancel_exclusions_for_targets_in_tx(
                session,
                device_id=device.id,
                removed_target_ids=removed_target_ids,
                disabled_target_ids=disabled_target_ids,
                now_utc=resolved_now,
            )

        excluded_ids = target_exclusion_service.get_effectively_excluded_target_ids_in_tx(
            session, device.id
        )
        snapshot_changed = sync_effective_target_snapshot_in_tx(
            session,
            device=device,
            excluded_target_ids=excluded_ids,
            now_utc=resolved_now,
        )

        final_rows = enforcement_repository.list_targets_for_device(session, parsed_id)
        if not config_changed and not snapshot_changed:
            return DeviceTargetsView(
                device_id=device.id,
                target_version=device.target_version,
                target_hash=device.target_hash,
                targets=[_to_target_view(r) for r in final_rows],
                changed=False,
            )

        return DeviceTargetsView(
            device_id=device.id,
            target_version=device.target_version,
            target_hash=device.target_hash,
            targets=[_to_target_view(r) for r in final_rows],
            changed=True,
        )
