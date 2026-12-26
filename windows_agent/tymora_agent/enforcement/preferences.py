"""Strict parser for backend-synchronized UX enforcement preferences (Slice O).

Matches Stage 3.4 PR D ``EnforcementPreferencesResponse``. Preferences control UX only —
none can extend a lease, create wallet credit, authorize debt, or disable enforcement.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

ExhaustionMode = Literal[
    "close_and_lock",
    "close_without_persistent_lock",
    "keep_open_during_grace",
]

_ALLOWED_MODES = frozenset(
    {"close_and_lock", "close_without_persistent_lock", "keep_open_during_grace"}
)
_PREF_KEYS = frozenset(
    {
        "schema_version",
        "revision",
        "exhaustion_mode",
        "save_warning_seconds",
        "close_wait_seconds",
        "notifications",
        "default_extension_seconds",
        "updated_at",
    }
)
_NOTIF_KEYS = frozenset(
    {
        "low_balance",
        "exhaustion",
        "save_work",
        "extension_debt",
        "agent_health",
        "connectivity",
        "temporary_exclusion",
    }
)


class PreferenceValidationError(ValueError):
    """Raised when an enforcement preference snapshot fails strict schema checks."""


@dataclass(frozen=True, slots=True)
class NotificationPreferencesSnapshot:
    low_balance: bool = True
    exhaustion: bool = True
    save_work: bool = True
    extension_debt: bool = True
    agent_health: bool = True
    connectivity: bool = True
    temporary_exclusion: bool = True


@dataclass(frozen=True, slots=True)
class EnforcementPreferencesSnapshot:
    schema_version: int = 1
    revision: int = 1
    exhaustion_mode: ExhaustionMode = "close_and_lock"
    save_warning_seconds: int = 30
    close_wait_seconds: int = 30
    notifications: NotificationPreferencesSnapshot = NotificationPreferencesSnapshot()
    default_extension_seconds: int = 300
    updated_at: str | None = None


def parse_enforcement_preferences(data: Mapping[str, Any]) -> EnforcementPreferencesSnapshot:
    """Strictly parse ``GET /api/v1/agent/enforcement-preferences`` response."""
    if not isinstance(data, Mapping) or set(data.keys()) != _PREF_KEYS:
        raise PreferenceValidationError("Enforcement preferences keys do not match contract.")
    schema_ver = data["schema_version"]
    if isinstance(schema_ver, bool) or not isinstance(schema_ver, int) or schema_ver != 1:
        raise PreferenceValidationError("Unsupported enforcement preferences schema_version.")
    revision = data["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise PreferenceValidationError("Enforcement preferences revision must be an int >= 1.")
    mode = data["exhaustion_mode"]
    if mode not in _ALLOWED_MODES:
        raise PreferenceValidationError(f"Unsupported exhaustion_mode {mode!r}.")
    save_warn = data["save_warning_seconds"]
    if isinstance(save_warn, bool) or not isinstance(save_warn, int) or not (0 <= save_warn <= 120):
        raise PreferenceValidationError("save_warning_seconds must be an int in 0..120.")
    close_wait = data["close_wait_seconds"]
    if isinstance(close_wait, bool) or not isinstance(close_wait, int) or not (0 <= close_wait <= 120):
        raise PreferenceValidationError("close_wait_seconds must be an int in 0..120.")
    def_ext = data["default_extension_seconds"]
    if isinstance(def_ext, bool) or not isinstance(def_ext, int) or not (1 <= def_ext <= 900):
        raise PreferenceValidationError("default_extension_seconds must be an int in 1..900.")
    updated_at = data["updated_at"]
    if not isinstance(updated_at, str) or not updated_at:
        raise PreferenceValidationError("updated_at must be a non-empty timestamp string.")

    raw_notif = data["notifications"]
    if not isinstance(raw_notif, Mapping) or set(raw_notif.keys()) != _NOTIF_KEYS:
        raise PreferenceValidationError("notifications keys do not match contract.")
    for k, v in raw_notif.items():
        if not isinstance(v, bool):
            raise PreferenceValidationError(f"notifications.{k} must be a strict boolean.")

    return EnforcementPreferencesSnapshot(
        schema_version=schema_ver,
        revision=revision,
        exhaustion_mode=mode,
        save_warning_seconds=save_warn,
        close_wait_seconds=close_wait,
        notifications=NotificationPreferencesSnapshot(
            low_balance=raw_notif["low_balance"],
            exhaustion=raw_notif["exhaustion"],
            save_work=raw_notif["save_work"],
            extension_debt=raw_notif["extension_debt"],
            agent_health=raw_notif["agent_health"],
            connectivity=raw_notif["connectivity"],
            temporary_exclusion=raw_notif["temporary_exclusion"],
        ),
        default_extension_seconds=def_ext,
        updated_at=updated_at,
    )
