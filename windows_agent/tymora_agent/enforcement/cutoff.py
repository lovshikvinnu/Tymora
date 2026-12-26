"""Graceful exhaustion UX and best-effort cutoff controller (Slice O).

State machine:
    authorized -> save_warning (default 30s) -> graceful_close_requested (default 30s)
               -> blocked | needs_attention

Non-negotiable safety invariants:
- The 30 + 30s grace is a UX shutdown window, NOT extra lease time, credit, or overdraft.
- Never fabricates usage or creates debt because an app refuses to close.
- Never force-kills by default; explicit per-app opt-in NEVER overrides an active save prompt.
- All three exhaustion modes are UX preferences only — none grants free entertainment time.
- Only a newly verified backend-issued signed lease may transition back to ``authorized``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from tymora_agent.enforcement.preferences import EnforcementPreferencesSnapshot
from tymora_agent.enforcement.window_actions import Win32WindowActionAdapter, WindowActionAdapter
from tymora_agent.security.ed25519_verify import VerifiedLeaseContract

EnforcementState = Literal[
    "authorized",
    "save_warning",
    "graceful_close_requested",
    "blocked",
    "needs_attention",
]


@dataclass(frozen=True, slots=True)
class CutoffStepOutcome:
    state: EnforcementState
    reason_code: str
    relaunch_blocked: bool
    health_state: Literal["healthy", "recovering", "needs_attention"]
    save_warning_active: bool
    graceful_close_sent_pids: tuple[int, ...]
    force_terminated_pids: tuple[int, ...]
    save_prompt_protected_pids: tuple[int, ...]
    remaining_grace_seconds: float
    # Explicitly always zero — shutdown UX grace never authorizes extra usage or debt!
    authorized_grace_usage_seconds: int = 0


class ExhaustionController:
    """Drives best-effort save-warning, graceful close, and relaunch-blocking state."""

    def __init__(
        self,
        *,
        preferences: EnforcementPreferencesSnapshot | None = None,
        window_actions: WindowActionAdapter | None = None,
        force_terminate_opt_in: Mapping[str, bool] | None = None,
    ) -> None:
        self._prefs = preferences if preferences is not None else EnforcementPreferencesSnapshot()
        self._actions: WindowActionAdapter = (
            window_actions if window_actions is not None else Win32WindowActionAdapter()
        )
        # Force termination is strictly OFF by default per app (ADR-013 / ADR-019).
        self._force_opt_in: dict[str, bool] = {
            k: bool(v) for k, v in (force_terminate_opt_in or {}).items()
        }
        self._state: EnforcementState = "authorized"
        self._phase_started_monotonic: float | None = None
        self._close_requested_for_pids: set[int] = set()
        self._last_reason = "OK"

    @property
    def state(self) -> EnforcementState:
        return self._state

    @property
    def preferences(self) -> EnforcementPreferencesSnapshot:
        return self._prefs

    def update_preferences(self, preferences: EnforcementPreferencesSnapshot) -> None:
        self._prefs = preferences

    def apply_verified_lease(self, lease: VerifiedLeaseContract) -> None:
        """Return to ``authorized`` ONLY when presented with a verified backend-issued lease."""
        if lease.authorized_seconds < 1:
            raise ValueError("Verified lease must have positive authorized_seconds.")
        self._state = "authorized"
        self._phase_started_monotonic = None
        self._close_requested_for_pids.clear()
        self._last_reason = "NEW_VERIFIED_LEASE"

    def trigger_exhaustion(self, *, now_monotonic: float, reason_code: str = "LEASE_EXPIRED") -> None:
        """Enter the configured exhaustion UX sequence at cutoff (no extra allowance)."""
        if self._state != "authorized":
            return
        self._last_reason = reason_code
        self._phase_started_monotonic = float(now_monotonic)
        self._close_requested_for_pids.clear()
        if self._prefs.save_warning_seconds > 0:
            self._state = "save_warning"
        else:
            self._state = "graceful_close_requested"

    def _is_relaunch_blocked(self) -> bool:
        # All three UX modes block relaunch once unauthorized; none grants free time.
        # keep_open_during_grace only defers close request during the save-warning window.
        return self._state in ("graceful_close_requested", "blocked", "needs_attention")

    def step(
        self,
        *,
        now_monotonic: float,
        active_pids_by_app: Mapping[str, tuple[int, ...]],
    ) -> CutoffStepOutcome:
        """Advance the exhaustion state machine by one deterministic tick."""
        now_m = float(now_monotonic)
        all_pids: list[tuple[str, int]] = [
            (app_id, pid) for app_id, pids in active_pids_by_app.items() for pid in pids
        ]

        if self._state == "authorized":
            return CutoffStepOutcome(
                state="authorized",
                reason_code="OK",
                relaunch_blocked=False,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_pids=(),
                force_terminated_pids=(),
                save_prompt_protected_pids=(),
                remaining_grace_seconds=0.0,
            )

        if self._phase_started_monotonic is None:
            self._phase_started_monotonic = now_m

        elapsed = max(0.0, now_m - self._phase_started_monotonic)

        # Phase 1: Save-work warning (default 30s). Zero forced kills, zero close requests yet.
        if self._state == "save_warning":
            remaining = max(0.0, float(self._prefs.save_warning_seconds) - elapsed)
            if remaining > 0.0:
                return CutoffStepOutcome(
                    state="save_warning",
                    reason_code=self._last_reason,
                    relaunch_blocked=False if self._prefs.exhaustion_mode == "keep_open_during_grace" else True,
                    health_state="recovering",
                    save_warning_active=True,
                    graceful_close_sent_pids=(),
                    force_terminated_pids=(),
                    save_prompt_protected_pids=(),
                    remaining_grace_seconds=remaining,
                )
            self._state = "graceful_close_requested"
            self._phase_started_monotonic = now_m
            elapsed = 0.0

        # Phase 2: Graceful close window (default 30s). Request WM_CLOSE once per PID.
        if self._state == "graceful_close_requested":
            sent: list[int] = []
            protected: list[int] = []
            for _app_id, pid in all_pids:
                if self._actions.has_active_save_prompt(pid):
                    protected.append(pid)
                    continue
                if pid not in self._close_requested_for_pids:
                    if self._actions.request_graceful_close(pid):
                        self._close_requested_for_pids.add(pid)
                        sent.append(pid)

            if not all_pids:
                # All configured target apps closed cleanly!
                self._state = "blocked"
                return CutoffStepOutcome(
                    state="blocked",
                    reason_code="CLOSED_CLEANLY",
                    relaunch_blocked=True,
                    health_state="recovering",
                    save_warning_active=False,
                    graceful_close_sent_pids=tuple(sent),
                    force_terminated_pids=(),
                    save_prompt_protected_pids=tuple(protected),
                    remaining_grace_seconds=0.0,
                )

            remaining = max(0.0, float(self._prefs.close_wait_seconds) - elapsed)
            if remaining > 0.0:
                return CutoffStepOutcome(
                    state="graceful_close_requested",
                    reason_code="GRACEFUL_CLOSE_PENDING",
                    relaunch_blocked=self._is_relaunch_blocked(),
                    health_state="recovering",
                    save_warning_active=False,
                    graceful_close_sent_pids=tuple(sent),
                    force_terminated_pids=(),
                    save_prompt_protected_pids=tuple(protected),
                    remaining_grace_seconds=remaining,
                )

            # Close window elapsed and app(s) remain open: evaluate explicit opt-in force-kill ONLY
            # when NO save prompt is active.
            terminated: list[int] = []
            still_open_or_protected = False
            for app_id, pid in all_pids:
                if self._actions.has_active_save_prompt(pid):
                    if pid not in protected:
                        protected.append(pid)
                    still_open_or_protected = True
                    continue
                if self._force_opt_in.get(app_id, False):
                    if self._actions.terminate_process(pid):
                        terminated.append(pid)
                    else:
                        still_open_or_protected = True
                else:
                    # Force termination disabled by default: leave open honestly & mark needs_attention.
                    still_open_or_protected = True

            if still_open_or_protected:
                self._state = "needs_attention"
                return CutoffStepOutcome(
                    state="needs_attention",
                    reason_code=(
                        "SAVE_PROMPT_ACTIVE" if protected else "PROCESS_REMAINS_OPEN"
                    ),
                    relaunch_blocked=True,
                    health_state="needs_attention",
                    save_warning_active=False,
                    graceful_close_sent_pids=tuple(sent),
                    force_terminated_pids=tuple(terminated),
                    save_prompt_protected_pids=tuple(protected),
                    remaining_grace_seconds=0.0,
                )

            self._state = "blocked"
            return CutoffStepOutcome(
                state="blocked",
                reason_code="FORCE_TERMINATED_OPT_IN",
                relaunch_blocked=True,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_pids=tuple(sent),
                force_terminated_pids=tuple(terminated),
                save_prompt_protected_pids=tuple(protected),
                remaining_grace_seconds=0.0,
            )

        # Phase 3: blocked / needs_attention — keep relaunch blocked until new backend lease.
        if not all_pids:
            self._state = "blocked"
            return CutoffStepOutcome(
                state="blocked",
                reason_code="NO_ACTIVE_TARGET",
                relaunch_blocked=True,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_pids=(),
                force_terminated_pids=(),
                save_prompt_protected_pids=(),
                remaining_grace_seconds=0.0,
            )

        # App still open or relaunched without authorization: retry graceful close best-effort.
        sent_retry: list[int] = []
        protected_retry: list[int] = []
        for _app_id, pid in all_pids:
            if self._actions.has_active_save_prompt(pid):
                protected_retry.append(pid)
                continue
            if self._actions.request_graceful_close(pid):
                sent_retry.append(pid)
        self._state = "needs_attention"
        return CutoffStepOutcome(
            state="needs_attention",
            reason_code="SAVE_PROMPT_ACTIVE" if protected_retry else "UNAUTHORIZED_PROCESS_ACTIVE",
            relaunch_blocked=True,
            health_state="needs_attention",
            save_warning_active=False,
            graceful_close_sent_pids=tuple(sent_retry),
            force_terminated_pids=(),
            save_prompt_protected_pids=tuple(protected_retry),
            remaining_grace_seconds=0.0,
        )
