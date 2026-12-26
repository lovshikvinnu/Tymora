"""Backend-synchronized enforcement preferences service (Stage 3.4 PR D).

Invariants:
- Preferences are UX configuration only. They never extend a signed lease,
  mint credit, authorize extensions/debt, modify server policy caps, or
  disable enforcement/locking/security behavior.
- PUT updates use BEGIN IMMEDIATE with strict idempotency replay and conflict
  detection; identical effective preferences are a no-op with revision unchanged.
- Owner and agent GET reads are strictly read-only and never expose secrets.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import logging
from typing import Any, Literal

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import InternalError, ValidationError
from app.core.time import coerce_utc, ensure_utc, to_utc_iso, utc_now
from app.database.session import immediate_transaction
from app.models.enforcement import EnforcementPreferences
from app.repositories import enforcement_preferences_repository
from app.services import idempotency_service

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA_VERSION = 1
_VALID_EXHAUSTION_MODES = frozenset(
    {
        "close_and_lock",
        "close_without_persistent_lock",
        "keep_open_during_grace",
    }
)
_NOTIFICATION_FIELDS = (
    "low_balance",
    "exhaustion",
    "save_work",
    "extension_debt",
    "agent_health",
    "connectivity",
    "temporary_exclusion",
)
_OPERATION_UPDATE = "enforcement_preferences_update"


@dataclass(frozen=True, slots=True)
class NotificationPreferencesView:
    low_balance: bool
    exhaustion: bool
    save_work: bool
    extension_debt: bool
    agent_health: bool
    connectivity: bool
    temporary_exclusion: bool

    def to_dict(self) -> dict[str, bool]:
        return {
            "low_balance": self.low_balance,
            "exhaustion": self.exhaustion,
            "save_work": self.save_work,
            "extension_debt": self.extension_debt,
            "agent_health": self.agent_health,
            "connectivity": self.connectivity,
            "temporary_exclusion": self.temporary_exclusion,
        }


@dataclass(frozen=True, slots=True)
class EnforcementPreferencesView:
    schema_version: int
    revision: int
    exhaustion_mode: Literal[
        "close_and_lock",
        "close_without_persistent_lock",
        "keep_open_during_grace",
    ]
    save_warning_seconds: int
    close_wait_seconds: int
    notifications: NotificationPreferencesView
    default_extension_seconds: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class EnforcementPreferencesUpdateView(EnforcementPreferencesView):
    replayed: bool


def _validate_strict_int_range(value: object, *, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (minimum <= value <= maximum):
        raise ValidationError(
            f"{field_name} must be an integer between {minimum} and {maximum}."
        )
    return value


def _validate_notifications_dict(notifications: dict[str, bool]) -> NotificationPreferencesView:
    if not isinstance(notifications, dict):
        raise ValidationError("notifications must be an object containing boolean flags.")
    expected_keys = set(_NOTIFICATION_FIELDS)
    actual_keys = set(notifications.keys())
    if actual_keys != expected_keys:
        raise ValidationError(
            f"notifications must contain exactly {sorted(expected_keys)}."
        )
    validated: dict[str, bool] = {}
    for key in _NOTIFICATION_FIELDS:
        val = notifications[key]
        if not isinstance(val, bool):
            raise ValidationError(f"notifications.{key} must be a boolean.")
        validated[key] = val
    return NotificationPreferencesView(**validated)


def _row_to_view(row: EnforcementPreferences) -> EnforcementPreferencesView:
    return EnforcementPreferencesView(
        schema_version=row.schema_version,
        revision=row.revision,
        exhaustion_mode=row.exhaustion_mode,  # type: ignore[arg-type]
        save_warning_seconds=row.save_warning_seconds,
        close_wait_seconds=row.close_wait_seconds,
        notifications=NotificationPreferencesView(
            low_balance=bool(row.notify_low_balance),
            exhaustion=bool(row.notify_exhaustion),
            save_work=bool(row.notify_save_work),
            extension_debt=bool(row.notify_extension_debt),
            agent_health=bool(row.notify_agent_health),
            connectivity=bool(row.notify_connectivity),
            temporary_exclusion=bool(row.notify_temporary_exclusion),
        ),
        default_extension_seconds=row.default_extension_seconds,
        updated_at=coerce_utc(row.updated_at),
    )


def _view_to_json_dict(view: EnforcementPreferencesView) -> dict[str, Any]:
    return {
        "schema_version": view.schema_version,
        "revision": view.revision,
        "exhaustion_mode": view.exhaustion_mode,
        "save_warning_seconds": view.save_warning_seconds,
        "close_wait_seconds": view.close_wait_seconds,
        "notifications": view.notifications.to_dict(),
        "default_extension_seconds": view.default_extension_seconds,
        "updated_at": to_utc_iso(view.updated_at),
    }


def _cached_dict_to_update_view(data: dict[str, Any]) -> EnforcementPreferencesUpdateView:
    notif = data["notifications"]
    return EnforcementPreferencesUpdateView(
        schema_version=data["schema_version"],
        revision=data["revision"],
        exhaustion_mode=data["exhaustion_mode"],
        save_warning_seconds=data["save_warning_seconds"],
        close_wait_seconds=data["close_wait_seconds"],
        notifications=NotificationPreferencesView(
            low_balance=bool(notif["low_balance"]),
            exhaustion=bool(notif["exhaustion"]),
            save_work=bool(notif["save_work"]),
            extension_debt=bool(notif["extension_debt"]),
            agent_health=bool(notif["agent_health"]),
            connectivity=bool(notif["connectivity"]),
            temporary_exclusion=bool(notif["temporary_exclusion"]),
        ),
        default_extension_seconds=data["default_extension_seconds"],
        updated_at=datetime.fromisoformat(data["updated_at"].replace("Z", "+00:00")),
        replayed=True,
    )


def get_preferences(
    session_factory: sessionmaker[Session],
) -> EnforcementPreferencesView:
    """Strictly read-only fetch of the singleton enforcement preferences snapshot."""
    with session_factory() as session:
        row = enforcement_preferences_repository.get_preferences(session)
        if row is None:
            raise InternalError(
                code="ENFORCEMENT_PREFERENCES_MISSING",
                message="Enforcement preferences singleton record is missing.",
            )
        return _row_to_view(row)


def update_preferences(
    engine: Engine,
    *,
    schema_version: int,
    exhaustion_mode: str,
    save_warning_seconds: int,
    close_wait_seconds: int,
    notifications: dict[str, bool],
    default_extension_seconds: int,
    idempotency_key: str,
    now_utc: datetime | None = None,
) -> EnforcementPreferencesUpdateView:
    """Atomically update singleton enforcement preferences under BEGIN IMMEDIATE.

    Increments revision ONLY when at least one effective preference value changes.
    """
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != SUPPORTED_SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported schema_version; expected {SUPPORTED_SCHEMA_VERSION}."
        )
    if exhaustion_mode not in _VALID_EXHAUSTION_MODES:
        raise ValidationError(
            f"exhaustion_mode must be one of {sorted(_VALID_EXHAUSTION_MODES)}."
        )
    validated_save_warning = _validate_strict_int_range(
        save_warning_seconds, field_name="save_warning_seconds", minimum=0, maximum=120
    )
    validated_close_wait = _validate_strict_int_range(
        close_wait_seconds, field_name="close_wait_seconds", minimum=0, maximum=120
    )
    validated_notifications = _validate_notifications_dict(notifications)
    validated_default_extension = _validate_strict_int_range(
        default_extension_seconds,
        field_name="default_extension_seconds",
        minimum=1,
        maximum=900,
    )
    normalized_key = idempotency_service.validate_idempotency_key(idempotency_key)
    resolved_now = ensure_utc(now_utc) if now_utc is not None else utc_now()

    request_hash = idempotency_service.compute_request_hash(
        operation=_OPERATION_UPDATE,
        target_resource_id=str(enforcement_preferences_repository.SINGLETON_PREFERENCES_ID),
        payload={
            "schema_version": schema_version,
            "exhaustion_mode": exhaustion_mode,
            "save_warning_seconds": validated_save_warning,
            "close_wait_seconds": validated_close_wait,
            "notifications": validated_notifications.to_dict(),
            "default_extension_seconds": validated_default_extension,
        },
    )

    with immediate_transaction(engine) as session:
        cached = idempotency_service.lookup_cached_response(
            session,
            operation=_OPERATION_UPDATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            now_utc=resolved_now,
        )
        if cached is not None:
            return _cached_dict_to_update_view(json.loads(cached.body))

        row = enforcement_preferences_repository.get_preferences(session)
        if row is None:
            raise InternalError(
                code="ENFORCEMENT_PREFERENCES_MISSING",
                message="Enforcement preferences singleton record is missing.",
            )

        changed = (
            row.exhaustion_mode != exhaustion_mode
            or row.save_warning_seconds != validated_save_warning
            or row.close_wait_seconds != validated_close_wait
            or bool(row.notify_low_balance) != validated_notifications.low_balance
            or bool(row.notify_exhaustion) != validated_notifications.exhaustion
            or bool(row.notify_save_work) != validated_notifications.save_work
            or bool(row.notify_extension_debt) != validated_notifications.extension_debt
            or bool(row.notify_agent_health) != validated_notifications.agent_health
            or bool(row.notify_connectivity) != validated_notifications.connectivity
            or bool(row.notify_temporary_exclusion) != validated_notifications.temporary_exclusion
            or row.default_extension_seconds != validated_default_extension
        )

        if changed:
            row.exhaustion_mode = exhaustion_mode
            row.save_warning_seconds = validated_save_warning
            row.close_wait_seconds = validated_close_wait
            row.notify_low_balance = validated_notifications.low_balance
            row.notify_exhaustion = validated_notifications.exhaustion
            row.notify_save_work = validated_notifications.save_work
            row.notify_extension_debt = validated_notifications.extension_debt
            row.notify_agent_health = validated_notifications.agent_health
            row.notify_connectivity = validated_notifications.connectivity
            row.notify_temporary_exclusion = validated_notifications.temporary_exclusion
            row.default_extension_seconds = validated_default_extension
            row.revision = row.revision + 1
            row.updated_at = resolved_now
            session.flush()

        view = _row_to_view(row)
        idempotency_service.store_cached_response(
            session,
            operation=_OPERATION_UPDATE,
            idempotency_key=normalized_key,
            request_hash=request_hash,
            response_status=200,
            response_body=json.dumps(_view_to_json_dict(view)),
            now_utc=resolved_now,
        )

    logger.info(
        "Processed enforcement preferences update changed=%s revision=%d",
        changed,
        view.revision,
    )
    return EnforcementPreferencesUpdateView(
        schema_version=view.schema_version,
        revision=view.revision,
        exhaustion_mode=view.exhaustion_mode,
        save_warning_seconds=view.save_warning_seconds,
        close_wait_seconds=view.close_wait_seconds,
        notifications=view.notifications,
        default_extension_seconds=view.default_extension_seconds,
        updated_at=view.updated_at,
        replayed=False,
    )
