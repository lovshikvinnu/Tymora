"""Graceful exhaustion UX and best-effort cutoff controller (Slice O)."""

from tymora_agent.enforcement.cutoff import (
    CutoffStepOutcome,
    EnforcementState,
    ExhaustionController,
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
)

__all__ = [
    "CutoffStepOutcome",
    "EnforcementPreferencesSnapshot",
    "EnforcementState",
    "ExhaustionController",
    "ExhaustionMode",
    "NotificationPreferencesSnapshot",
    "PreferenceValidationError",
    "Win32WindowActionAdapter",
    "WindowActionAdapter",
    "parse_enforcement_preferences",
]
