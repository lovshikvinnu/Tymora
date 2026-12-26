"""Graceful exhaustion UX and best-effort cutoff controller (Slice O).

State machine:
    authorized -> save_warning (default 30s) -> graceful_close_requested (default 30s)
               -> blocked | needs_attention

Non-negotiable safety invariants:
- Tracks processes strictly by Batch 04's ``ProcessInstanceKey(pid, creation_filetime_100ns, session_id)``
  — bare integer PIDs are rejected so PID reuse cannot confuse close/save-prompt/termination state.
- The 30 + 30s grace is a UX shutdown window, NOT extra lease time, credit, or overdraft.
- Never fabricates usage or creates debt because an app refuses to close.
- Never force-kills by default; explicit per-app opt-in NEVER overrides an active save prompt,
  fails closed whenever the adapter does not certify safe force termination
  (``supports_safe_force_termination == False``, e.g., ``Win32WindowActionAdapter``), and
  revalidates ``is_same_live_instance()`` immediately before invoking ``terminate_process()``.
- Exhaustion modes are represented distinctly in controller outcome metadata without adding any
  unapproved OS-level lock mechanism:
  - ``close_and_lock``: ``persistent_lock_active=True``, ``lock_scope="persistent_until_authorized"``
  - ``close_without_persistent_lock``: ``persistent_lock_active=False``, ``lock_scope="session_until_authorized"``
  - ``keep_open_during_grace``: ``relaunch_blocked=False``, ``lock_scope="none"``,
    ``close_deferred_for_grace=True`` during ``save_warning``; blocks after grace elapses.
- None of the three modes grants free entertainment time or resumes ``authorized`` without a
  newly verified backend-issued signed lease via ``apply_verified_lease()``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Literal

from tymora_agent.enforcement.preferences import (
    EnforcementPreferencesSnapshot,
    ExhaustionMode,
)
from tymora_agent.enforcement.window_actions import (
    Win32WindowActionAdapter,
    WindowActionAdapter,
)
from tymora_agent.monitoring.models import ProcessInstanceKey
from tymora_agent.reconciliation.models import ReconciliationOutcome


DEFAULT_MAX_RECONCILIATION_AGE_SECONDS = 30.0
MAX_ALLOWED_RECONCILIATION_AGE_SECONDS = 60.0


class LeaseAuthorizationError(ValueError):
    """Raised when a reconciliation/lease cannot authorize exiting the blocked/cutoff state."""

EnforcementState = Literal[
    "authorized",
    "save_warning",
    "graceful_close_requested",
    "blocked",
    "needs_attention",
]
LockScope = Literal[
    "none",
    "persistent_until_authorized",
    "session_until_authorized",
]


def _validate_instance_mapping(
    mapping: Mapping[str, tuple[ProcessInstanceKey, ...]] | None,
    *,
    label: str,
) -> dict[str, tuple[ProcessInstanceKey, ...]]:
    if mapping is None:
        return {}
    validated: dict[str, tuple[ProcessInstanceKey, ...]] = {}
    for app_id, instances in mapping.items():
        if not isinstance(instances, tuple):
            raise TypeError(f"{label}[{app_id!r}] must be a tuple of ProcessInstanceKey.")
        for inst in instances:
            if not isinstance(inst, ProcessInstanceKey):
                raise TypeError(
                    f"{label}[{app_id!r}] must contain ProcessInstanceKey objects, not {type(inst).__name__}."
                )
        validated[app_id] = instances
    return validated


@dataclass(frozen=True, slots=True)
class CutoffStepOutcome:
    state: EnforcementState
    reason_code: str
    exhaustion_mode: ExhaustionMode
    relaunch_blocked: bool
    persistent_lock_active: bool
    lock_scope: LockScope
    close_deferred_for_grace: bool
    health_state: Literal["healthy", "recovering", "needs_attention"]
    save_warning_active: bool
    graceful_close_sent_instances: tuple[ProcessInstanceKey, ...]
    force_terminated_instances: tuple[ProcessInstanceKey, ...]
    save_prompt_protected_instances: tuple[ProcessInstanceKey, ...]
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
        self._close_requested_for_instances: set[ProcessInstanceKey] = set()
        self._last_reason = "OK"
        self._last_authorized_lease_id: str | None = None
        self._last_authorized_session_id: str | None = None
        self._last_authorized_sequence: int | None = None
        self._consumed_reconciliations: set[tuple[str, str, str, int, datetime]] = set()

    @property
    def state(self) -> EnforcementState:
        return self._state

    @property
    def preferences(self) -> EnforcementPreferencesSnapshot:
        return self._prefs

    def update_preferences(self, preferences: EnforcementPreferencesSnapshot) -> None:
        self._prefs = preferences

    def apply_verified_lease(
        self,
        reconciliation: ReconciliationOutcome,
        *,
        now_utc: datetime,
        expected_device_id: str,
        expected_session_id: str | None = None,
        expected_target_hash: str | None = None,
        min_sequence_number: int | None = None,
        max_reconciliation_age_seconds: float = DEFAULT_MAX_RECONCILIATION_AGE_SECONDS,
    ) -> None:
        """Return to ``authorized`` ONLY for a fresh, reconciled, locally-bound active lease.

        Cryptographic verification alone does not prove current applicability: this enforces
        reconciled status, bounded freshness of ``state.server_time`` vs ``now_utc``, single-use
        consumption of a reconciliation snapshot, mandatory local ``expected_device_id`` binding,
        active device/session/current-lease bindings, target-hash match, absence of active
        Pause/Stop commands, UTC validity (``issued_at <= now_utc < expires_at``), and non-stale
        sequence ordering BEFORE mutating controller state.

        Qualification: bounded freshness (default 30s) limits staleness rather than providing
        instantaneous synchronization — a Pause/Stop command issued immediately after
        reconciliation can remain unseen until the next reconciliation/command poll. The eventual
        runtime orchestration loop must poll commands/reconcile accordingly.
        """
        if not isinstance(expected_device_id, str) or not expected_device_id.strip():
            raise LeaseAuthorizationError(
                "expected_device_id is mandatory and must be a non-empty device ID string."
            )
        if isinstance(max_reconciliation_age_seconds, bool) or not isinstance(
            max_reconciliation_age_seconds, (int, float)
        ):
            raise LeaseAuthorizationError(
                "max_reconciliation_age_seconds must be a finite number in "
                f"(0, {MAX_ALLOWED_RECONCILIATION_AGE_SECONDS}]."
            )
        try:
            max_age = float(max_reconciliation_age_seconds)
        except OverflowError as exc:
            raise LeaseAuthorizationError(
                "max_reconciliation_age_seconds must be a finite number in "
                f"(0, {MAX_ALLOWED_RECONCILIATION_AGE_SECONDS}]."
            ) from exc
        if (
            not math.isfinite(max_age)
            or max_age <= 0
            or max_age > MAX_ALLOWED_RECONCILIATION_AGE_SECONDS
        ):
            raise LeaseAuthorizationError(
                "max_reconciliation_age_seconds must be a finite number in "
                f"(0, {MAX_ALLOWED_RECONCILIATION_AGE_SECONDS}]."
            )
        if not isinstance(now_utc, datetime) or now_utc.tzinfo is None or now_utc.utcoffset() is None:
            raise LeaseAuthorizationError("now_utc must be a timezone-aware UTC datetime.")
        now_u = now_utc.astimezone(timezone.utc)

        if not isinstance(reconciliation, ReconciliationOutcome):
            raise LeaseAuthorizationError(
                "apply_verified_lease requires a current ReconciliationOutcome, "
                f"not {type(reconciliation).__name__}."
            )
        if reconciliation.status != "reconciled":
            raise LeaseAuthorizationError(
                f"Reconciliation status must be 'reconciled' (got {reconciliation.status!r})."
            )
        if reconciliation.unverified_active_lease or reconciliation.verified_lease is None:
            raise LeaseAuthorizationError(
                "Reconciliation outcome does not carry a cryptographically verified active lease."
            )
        state = reconciliation.state
        if state is None:
            raise LeaseAuthorizationError(
                "Reconciliation outcome is missing authoritative backend state snapshot."
            )
        if (
            not isinstance(state.server_time, datetime)
            or state.server_time.tzinfo is None
            or state.server_time.utcoffset() is None
        ):
            raise LeaseAuthorizationError(
                "Reconciled state.server_time must be a timezone-aware UTC datetime."
            )
        server_u = state.server_time.astimezone(timezone.utc)
        reconciliation_age = (now_u - server_u).total_seconds()
        if reconciliation_age > max_age:
            raise LeaseAuthorizationError(
                f"Reconciliation snapshot is stale ({reconciliation_age:.1f}s old; "
                f"max allowed {max_age:.1f}s)."
            )
        if reconciliation_age < -max_age:
            raise LeaseAuthorizationError(
                f"Reconciliation snapshot server_time is skewed ahead of now_utc "
                f"({-reconciliation_age:.1f}s; max allowed {max_age:.1f}s)."
            )

        lease = reconciliation.verified_lease
        if lease.authorized_seconds < 1:
            raise LeaseAuthorizationError("Verified lease must have positive authorized_seconds.")
        if now_u < lease.issued_at:
            raise LeaseAuthorizationError("Verified lease is not yet valid at now_utc.")
        if now_u >= lease.expires_at:
            raise LeaseAuthorizationError("Verified lease is already expired at now_utc.")

        if state.device.status != "active":
            raise LeaseAuthorizationError(
                f"Device must be active to authorize playback (got {state.device.status!r})."
            )
        if lease.device_id != state.device.device_id:
            raise LeaseAuthorizationError("Verified lease device_id does not match reconciled device.")
        if lease.device_id != expected_device_id:
            raise LeaseAuthorizationError(
                "Verified lease device_id does not match local expected_device_id."
            )

        if state.session is None or state.session.status != "active":
            raise LeaseAuthorizationError("Reconciled session must exist and be active.")
        if state.session.device_id != state.device.device_id:
            raise LeaseAuthorizationError("Reconciled session device_id does not match device.")
        if lease.entertainment_session_id != state.session.id:
            raise LeaseAuthorizationError(
                "Verified lease entertainment_session_id does not match reconciled active session."
            )
        if expected_session_id is not None and lease.entertainment_session_id != expected_session_id:
            raise LeaseAuthorizationError(
                "Verified lease entertainment_session_id does not match expected session."
            )

        if state.active_command_summary is not None:
            raise LeaseAuthorizationError(
                f"Active command ({state.active_command_summary.command_type}/"
                f"{state.active_command_summary.status}) blocks returning to authorized."
            )

        if (
            state.targets.target_hash != state.device.target_hash
            or lease.target_snapshot_hash != state.targets.target_hash
        ):
            raise LeaseAuthorizationError(
                "Verified lease target_snapshot_hash does not match reconciled target snapshot."
            )
        if expected_target_hash is not None and lease.target_snapshot_hash != expected_target_hash:
            raise LeaseAuthorizationError(
                "Verified lease target_snapshot_hash does not match expected target snapshot."
            )

        cur = state.current_lease
        if cur is None or cur.status != "active":
            raise LeaseAuthorizationError("Reconciled current_lease must exist and be active.")
        if (
            cur.lease_id != lease.lease_id
            or cur.entertainment_session_id != lease.entertainment_session_id
            or cur.device_id != lease.device_id
            or cur.sequence_number != lease.sequence_number
            or cur.target_snapshot_hash != lease.target_snapshot_hash
            or cur.issued_at != lease.issued_at
            or cur.expires_at != lease.expires_at
        ):
            raise LeaseAuthorizationError(
                "Verified lease does not match the reconciled current active lease snapshot."
            )

        if min_sequence_number is not None and lease.sequence_number < min_sequence_number:
            raise LeaseAuthorizationError(
                f"Verified lease sequence {lease.sequence_number} is below required "
                f"minimum {min_sequence_number}."
            )
        if (
            self._last_authorized_session_id == lease.entertainment_session_id
            and self._last_authorized_sequence is not None
            and (
                lease.sequence_number <= self._last_authorized_sequence
                or lease.lease_id == self._last_authorized_lease_id
            )
        ):
            raise LeaseAuthorizationError(
                f"Verified lease sequence {lease.sequence_number} is stale for session "
                f"{lease.entertainment_session_id}."
            )

        rec_fingerprint = (
            state.device.device_id,
            state.session.id,
            lease.lease_id,
            lease.sequence_number,
            server_u,
        )
        if rec_fingerprint in self._consumed_reconciliations:
            raise LeaseAuthorizationError(
                "Reconciliation snapshot has already been consumed; fresh reconciliation required."
            )

        self._consumed_reconciliations.add(rec_fingerprint)
        self._state = "authorized"
        self._phase_started_monotonic = None
        self._close_requested_for_instances.clear()
        self._last_reason = "NEW_VERIFIED_LEASE"
        self._last_authorized_lease_id = lease.lease_id
        self._last_authorized_session_id = lease.entertainment_session_id
        self._last_authorized_sequence = lease.sequence_number

    def trigger_exhaustion(
        self,
        *,
        now_monotonic: float,
        reason_code: str = "LEASE_EXPIRED",
        exhausted_lease_id: str | None = None,
        exhausted_session_id: str | None = None,
        exhausted_sequence_number: int | None = None,
    ) -> None:
        """Enter the configured exhaustion UX sequence at cutoff (no extra allowance)."""
        if self._state != "authorized":
            return
        if exhausted_session_id is not None and exhausted_sequence_number is not None:
            self._last_authorized_session_id = exhausted_session_id
            self._last_authorized_sequence = exhausted_sequence_number
            self._last_authorized_lease_id = exhausted_lease_id
        self._last_reason = reason_code
        self._phase_started_monotonic = float(now_monotonic)
        self._close_requested_for_instances.clear()
        if self._prefs.save_warning_seconds > 0:
            self._state = "save_warning"
        else:
            self._state = "graceful_close_requested"

    def _mode_lock_contract(self) -> tuple[bool, bool, LockScope, bool]:
        """Return ``(relaunch_blocked, persistent_lock_active, lock_scope, close_deferred_for_grace)``."""
        mode = self._prefs.exhaustion_mode
        if self._state == "authorized":
            return (False, False, "none", False)
        if self._state == "save_warning" and mode == "keep_open_during_grace":
            # Defers close and relaunch blocking ONLY during the UX warning window;
            # authorized_grace_usage_seconds remains strictly 0.
            return (False, False, "none", True)
        if mode == "close_and_lock":
            return (True, True, "persistent_until_authorized", False)
        # close_without_persistent_lock (and keep_open_during_grace after warning expires)
        return (True, False, "session_until_authorized", False)

    def _related_instances_for(
        self,
        *,
        app_id: str,
        target: ProcessInstanceKey,
        active_map: Mapping[str, tuple[ProcessInstanceKey, ...]],
        related_map: Mapping[str, tuple[ProcessInstanceKey, ...]],
    ) -> tuple[ProcessInstanceKey, ...]:
        combined: list[ProcessInstanceKey] = []
        for candidate in (*related_map.get(app_id, ()), *active_map.get(app_id, ())):
            if candidate != target and candidate not in combined:
                combined.append(candidate)
        return tuple(combined)

    def step(
        self,
        *,
        now_monotonic: float,
        active_instances_by_app: Mapping[str, tuple[ProcessInstanceKey, ...]],
        related_instances_by_app: Mapping[str, tuple[ProcessInstanceKey, ...]] | None = None,
    ) -> CutoffStepOutcome:
        """Advance the exhaustion state machine by one deterministic tick."""
        active_map = _validate_instance_mapping(
            active_instances_by_app, label="active_instances_by_app"
        )
        related_map = _validate_instance_mapping(
            related_instances_by_app, label="related_instances_by_app"
        )
        now_m = float(now_monotonic)
        all_instances: list[tuple[str, ProcessInstanceKey]] = [
            (app_id, inst) for app_id, instances in active_map.items() for inst in instances
        ]

        if self._state == "authorized":
            blocked, persistent, scope, deferred = self._mode_lock_contract()
            return CutoffStepOutcome(
                state="authorized",
                reason_code="OK",
                exhaustion_mode=self._prefs.exhaustion_mode,
                relaunch_blocked=blocked,
                persistent_lock_active=persistent,
                lock_scope=scope,
                close_deferred_for_grace=deferred,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_instances=(),
                force_terminated_instances=(),
                save_prompt_protected_instances=(),
                remaining_grace_seconds=0.0,
            )

        if self._phase_started_monotonic is None:
            self._phase_started_monotonic = now_m

        elapsed = max(0.0, now_m - self._phase_started_monotonic)

        # Phase 1: Save-work warning (default 30s). Zero forced kills, zero close requests yet.
        if self._state == "save_warning":
            remaining = max(0.0, float(self._prefs.save_warning_seconds) - elapsed)
            if remaining > 0.0:
                blocked, persistent, scope, deferred = self._mode_lock_contract()
                return CutoffStepOutcome(
                    state="save_warning",
                    reason_code=self._last_reason,
                    exhaustion_mode=self._prefs.exhaustion_mode,
                    relaunch_blocked=blocked,
                    persistent_lock_active=persistent,
                    lock_scope=scope,
                    close_deferred_for_grace=deferred,
                    health_state="recovering",
                    save_warning_active=True,
                    graceful_close_sent_instances=(),
                    force_terminated_instances=(),
                    save_prompt_protected_instances=(),
                    remaining_grace_seconds=remaining,
                )
            self._state = "graceful_close_requested"
            self._phase_started_monotonic = now_m
            elapsed = 0.0

        # Phase 2: Graceful close window (default 30s). Request WM_CLOSE once per ProcessInstanceKey.
        if self._state == "graceful_close_requested":
            sent: list[ProcessInstanceKey] = []
            protected: list[ProcessInstanceKey] = []
            for app_id, inst in all_instances:
                related = self._related_instances_for(
                    app_id=app_id,
                    target=inst,
                    active_map=active_map,
                    related_map=related_map,
                )
                if self._actions.has_active_save_prompt(inst, related_instances=related):
                    protected.append(inst)
                    continue
                if inst not in self._close_requested_for_instances:
                    if self._actions.request_graceful_close(inst):
                        self._close_requested_for_instances.add(inst)
                        sent.append(inst)

            if not all_instances:
                self._state = "blocked"
                blocked, persistent, scope, deferred = self._mode_lock_contract()
                return CutoffStepOutcome(
                    state="blocked",
                    reason_code="CLOSED_CLEANLY",
                    exhaustion_mode=self._prefs.exhaustion_mode,
                    relaunch_blocked=blocked,
                    persistent_lock_active=persistent,
                    lock_scope=scope,
                    close_deferred_for_grace=deferred,
                    health_state="recovering",
                    save_warning_active=False,
                    graceful_close_sent_instances=tuple(sent),
                    force_terminated_instances=(),
                    save_prompt_protected_instances=tuple(protected),
                    remaining_grace_seconds=0.0,
                )

            remaining = max(0.0, float(self._prefs.close_wait_seconds) - elapsed)
            if remaining > 0.0:
                blocked, persistent, scope, deferred = self._mode_lock_contract()
                return CutoffStepOutcome(
                    state="graceful_close_requested",
                    reason_code="GRACEFUL_CLOSE_PENDING",
                    exhaustion_mode=self._prefs.exhaustion_mode,
                    relaunch_blocked=blocked,
                    persistent_lock_active=persistent,
                    lock_scope=scope,
                    close_deferred_for_grace=deferred,
                    health_state="recovering",
                    save_warning_active=False,
                    graceful_close_sent_instances=tuple(sent),
                    force_terminated_instances=(),
                    save_prompt_protected_instances=tuple(protected),
                    remaining_grace_seconds=remaining,
                )

            # Close window elapsed and app(s) remain open: evaluate explicit opt-in force-kill ONLY
            # when adapter certifies safe force termination, NO save prompt (incl. helpers) is active,
            # AND is_same_live_instance() still matches immediately before terminate_process().
            terminated: list[ProcessInstanceKey] = []
            still_open_or_protected = False
            force_blocked_reason: str | None = None
            adapter_supports_force = bool(
                getattr(self._actions, "supports_safe_force_termination", False)
            )
            for app_id, inst in all_instances:
                related = self._related_instances_for(
                    app_id=app_id,
                    target=inst,
                    active_map=active_map,
                    related_map=related_map,
                )
                if self._actions.has_active_save_prompt(inst, related_instances=related):
                    if inst not in protected:
                        protected.append(inst)
                    still_open_or_protected = True
                    continue
                if not self._force_opt_in.get(app_id, False):
                    # Force termination disabled by default: leave open honestly & mark needs_attention.
                    still_open_or_protected = True
                    continue
                if not adapter_supports_force:
                    # Fail closed until cross-process helper-dialog safety is established.
                    still_open_or_protected = True
                    if force_blocked_reason is None:
                        force_blocked_reason = "FORCE_TERMINATION_UNSAFE_FAIL_CLOSED"
                    continue
                if not self._actions.is_same_live_instance(inst):
                    # Exited or PID reused between save-prompt check and termination — NEVER kill!
                    still_open_or_protected = True
                    if force_blocked_reason is None:
                        force_blocked_reason = "PROCESS_INSTANCE_CHANGED"
                    continue
                if self._actions.terminate_process(inst):
                    terminated.append(inst)
                else:
                    still_open_or_protected = True
                    if force_blocked_reason is None:
                        force_blocked_reason = "FORCE_TERMINATION_REFUSED"

            if still_open_or_protected:
                self._state = "needs_attention"
                blocked, persistent, scope, deferred = self._mode_lock_contract()
                reason = (
                    "SAVE_PROMPT_ACTIVE"
                    if protected
                    else (force_blocked_reason or "PROCESS_REMAINS_OPEN")
                )
                return CutoffStepOutcome(
                    state="needs_attention",
                    reason_code=reason,
                    exhaustion_mode=self._prefs.exhaustion_mode,
                    relaunch_blocked=blocked,
                    persistent_lock_active=persistent,
                    lock_scope=scope,
                    close_deferred_for_grace=deferred,
                    health_state="needs_attention",
                    save_warning_active=False,
                    graceful_close_sent_instances=tuple(sent),
                    force_terminated_instances=tuple(terminated),
                    save_prompt_protected_instances=tuple(protected),
                    remaining_grace_seconds=0.0,
                )

            self._state = "blocked"
            blocked, persistent, scope, deferred = self._mode_lock_contract()
            return CutoffStepOutcome(
                state="blocked",
                reason_code="FORCE_TERMINATED_OPT_IN",
                exhaustion_mode=self._prefs.exhaustion_mode,
                relaunch_blocked=blocked,
                persistent_lock_active=persistent,
                lock_scope=scope,
                close_deferred_for_grace=deferred,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_instances=tuple(sent),
                force_terminated_instances=tuple(terminated),
                save_prompt_protected_instances=tuple(protected),
                remaining_grace_seconds=0.0,
            )

        # Phase 3: blocked / needs_attention — keep relaunch blocked until new backend lease.
        if not all_instances:
            self._state = "blocked"
            blocked, persistent, scope, deferred = self._mode_lock_contract()
            return CutoffStepOutcome(
                state="blocked",
                reason_code="NO_ACTIVE_TARGET",
                exhaustion_mode=self._prefs.exhaustion_mode,
                relaunch_blocked=blocked,
                persistent_lock_active=persistent,
                lock_scope=scope,
                close_deferred_for_grace=deferred,
                health_state="recovering",
                save_warning_active=False,
                graceful_close_sent_instances=(),
                force_terminated_instances=(),
                save_prompt_protected_instances=(),
                remaining_grace_seconds=0.0,
            )

        # App still open or relaunched without authorization: retry graceful close best-effort.
        sent_retry: list[ProcessInstanceKey] = []
        protected_retry: list[ProcessInstanceKey] = []
        for app_id, inst in all_instances:
            related = self._related_instances_for(
                app_id=app_id,
                target=inst,
                active_map=active_map,
                related_map=related_map,
            )
            if self._actions.has_active_save_prompt(inst, related_instances=related):
                protected_retry.append(inst)
                continue
            if self._actions.request_graceful_close(inst):
                sent_retry.append(inst)
        self._state = "needs_attention"
        blocked, persistent, scope, deferred = self._mode_lock_contract()
        return CutoffStepOutcome(
            state="needs_attention",
            reason_code="SAVE_PROMPT_ACTIVE" if protected_retry else "UNAUTHORIZED_PROCESS_ACTIVE",
            exhaustion_mode=self._prefs.exhaustion_mode,
            relaunch_blocked=blocked,
            persistent_lock_active=persistent,
            lock_scope=scope,
            close_deferred_for_grace=deferred,
            health_state="needs_attention",
            save_warning_active=False,
            graceful_close_sent_instances=tuple(sent_retry),
            force_terminated_instances=(),
            save_prompt_protected_instances=tuple(protected_retry),
            remaining_grace_seconds=0.0,
        )
