"""Graceful exhaustion UX and best-effort cutoff controller (Slice O)."""

from tymora_agent.enforcement.cutoff import (
    DEFAULT_MAX_RECONCILIATION_AGE_SECONDS,
    CutoffStepOutcome,
    EnforcementState,
    ExhaustionController,
    LeaseAuthorizationError,
    LockScope,
)
from tymora_agent.enforcement.preferences import (
    EnforcementPreferencesSnapshot,
    ExhaustionMode,
    NotificationPreferencesSnapshot,
    PreferenceValidationError,
    parse_enforcement_preferences,
)
from tymora_agent.enforcement.window_actions import (
    Win32WindowActionAdapter,
    WindowActionAdapter,
    detect_save_prompt_in_windows,
)

__all__ = [
    "CutoffStepOutcome",
    "DEFAULT_MAX_RECONCILIATION_AGE_SECONDS",
    "EnforcementPreferencesSnapshot",
    "EnforcementState",
    "ExhaustionController",
    "ExhaustionMode",
    "LeaseAuthorizationError",
    "LockScope",
    "NotificationPreferencesSnapshot",
    "PreferenceValidationError",
    "Win32WindowActionAdapter",
    "WindowActionAdapter",
    "detect_save_prompt_in_windows",
    "parse_enforcement_preferences",
]
