"""Comprehensive deterministic and Win32 smoke tests for Slice O (graceful cutoff)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
from uuid import uuid4

import pytest

from tymora_agent.enforcement import (
    EnforcementPreferencesSnapshot,
    ExhaustionController,
    PreferenceValidationError,
    Win32WindowActionAdapter,
    parse_enforcement_preferences,
)
from tymora_agent.security import VerifiedLeaseContract

BASE_UTC = datetime(2026, 12, 26, 16, 0, 0, tzinfo=timezone.utc)


class _FakeWindowActions:
    def __init__(self, *, save_prompt_pids: set[int] | None = None, terminate_ok: bool = True) -> None:
        self.save_prompt_pids = set(save_prompt_pids or ())
        self.terminate_ok = terminate_ok
        self.close_sent: list[int] = []
        self.terminated: list[int] = []

    def request_graceful_close(self, pid: int) -> bool:
        self.close_sent.append(pid)
        return True

    def has_active_save_prompt(self, pid: int) -> bool:
        return pid in self.save_prompt_pids

    def terminate_process(self, pid: int) -> bool:
        if self.terminate_ok:
            self.terminated.append(pid)
            return True
        return False


def _new_lease() -> VerifiedLeaseContract:
    return VerifiedLeaseContract(
        lease_id=str(uuid4()),
        entertainment_session_id=str(uuid4()),
        device_id=str(uuid4()),
        sequence_number=2,
        entitlement_type="extension",
        authorized_seconds=60,
        issued_at=BASE_UTC,
        expires_at=BASE_UTC + timedelta(seconds=60),
        target_snapshot_hash="a" * 64,
        policy_snapshot_hash="b" * 64,
        signing_key_id="signing-v1",
        contract_version=1,
        extension_authorization_id=str(uuid4()),
    )


def _valid_prefs_dict(mode: str = "close_and_lock") -> dict:
    return {
        "schema_version": 1,
        "revision": 2,
        "exhaustion_mode": mode,
        "save_warning_seconds": 30,
        "close_wait_seconds": 30,
        "notifications": {
            "low_balance": True,
            "exhaustion": True,
            "save_work": True,
            "extension_debt": True,
            "agent_health": True,
            "connectivity": True,
            "temporary_exclusion": True,
        },
        "default_extension_seconds": 300,
        "updated_at": "2026-12-26T16:00:00Z",
    }


def test_parse_enforcement_preferences_strict_validation() -> None:
    snap = parse_enforcement_preferences(_valid_prefs_dict("keep_open_during_grace"))
    assert snap.exhaustion_mode == "keep_open_during_grace"
    assert snap.save_warning_seconds == 30 and snap.close_wait_seconds == 30

    for bad in (
        {**_valid_prefs_dict(), "extra": 1},
        {**_valid_prefs_dict(), "schema_version": 2},
        {**_valid_prefs_dict(), "exhaustion_mode": "never_close"},
        {**_valid_prefs_dict(), "save_warning_seconds": 121},
        {**_valid_prefs_dict(), "close_wait_seconds": True},
        {**_valid_prefs_dict(), "default_extension_seconds": 0},
        {**_valid_prefs_dict(), "notifications": {**_valid_prefs_dict()["notifications"], "save_work": 1}},
    ):
        with pytest.raises(PreferenceValidationError):
            parse_enforcement_preferences(bad)


@pytest.mark.parametrize(
    "mode,warn_blocked",
    [
        ("close_and_lock", True),
        ("close_without_persistent_lock", True),
        ("keep_open_during_grace", False),
    ],
)
def test_cutoff_all_modes_warning_graceful_close_and_no_free_usage(mode: str, warn_blocked: bool) -> None:
    actions = _FakeWindowActions()
    prefs = parse_enforcement_preferences(_valid_prefs_dict(mode))
    ctrl = ExhaustionController(preferences=prefs, window_actions=actions)

    ctrl.trigger_exhaustion(now_monotonic=100.0, reason_code="LEASE_EXPIRED")
    # During 30s save warning: zero close requests, zero forced kills, zero authorized grace usage!
    s_warn = ctrl.step(now_monotonic=110.0, active_pids_by_app={"app-a": (500,)})
    assert s_warn.state == "save_warning"
    assert s_warn.save_warning_active is True
    assert s_warn.relaunch_blocked is warn_blocked
    assert s_warn.authorized_grace_usage_seconds == 0
    assert actions.close_sent == [] and actions.terminated == []

    # At t=130 -> transitions to graceful_close_requested, sends WM_CLOSE once.
    s_close = ctrl.step(now_monotonic=130.0, active_pids_by_app={"app-a": (500,)})
    assert s_close.state == "graceful_close_requested"
    assert s_close.relaunch_blocked is True
    assert s_close.authorized_grace_usage_seconds == 0
    assert actions.close_sent == [500] and actions.terminated == []

    # App closes cleanly at t=140 -> blocked (relaunch prevented until new verified lease).
    s_closed = ctrl.step(now_monotonic=140.0, active_pids_by_app={})
    assert s_closed.state == "blocked" and s_closed.reason_code == "CLOSED_CLEANLY"
    assert s_closed.relaunch_blocked is True

    # Only a verified backend lease restores authorized state (never local preference/timeout).
    ctrl.apply_verified_lease(_new_lease())
    assert ctrl.state == "authorized"


def test_cutoff_save_prompt_protection_default_no_force_and_opt_in_force() -> None:
    # 1. Default (force_terminate_opt_in empty): app remains open after close wait -> needs_attention, NEVER killed!
    act_default = _FakeWindowActions()
    ctrl_default = ExhaustionController(window_actions=act_default)
    ctrl_default.trigger_exhaustion(now_monotonic=0.0)
    ctrl_default.step(now_monotonic=30.0, active_pids_by_app={"app-a": (101,)})
    s_timeout = ctrl_default.step(now_monotonic=60.0, active_pids_by_app={"app-a": (101,)})
    assert s_timeout.state == "needs_attention"
    assert s_timeout.reason_code == "PROCESS_REMAINS_OPEN"
    assert s_timeout.health_state == "needs_attention"
    assert s_timeout.authorized_grace_usage_seconds == 0
    assert act_default.terminated == []

    # 2. Explicit force opt-in WITH active save prompt -> STILL NEVER force-killed!
    act_save = _FakeWindowActions(save_prompt_pids={202})
    ctrl_save = ExhaustionController(
        window_actions=act_save,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_save.trigger_exhaustion(now_monotonic=0.0)
    ctrl_save.step(now_monotonic=30.0, active_pids_by_app={"app-a": (202,)})
    s_save = ctrl_save.step(now_monotonic=60.0, active_pids_by_app={"app-a": (202,)})
    assert s_save.state == "needs_attention"
    assert s_save.reason_code == "SAVE_PROMPT_ACTIVE"
    assert s_save.save_prompt_protected_pids == (202,)
    assert act_save.close_sent == [] and act_save.terminated == []

    # 3. Explicit force opt-in WITHOUT save prompt after grace elapses -> terminates once cleanly.
    act_opt = _FakeWindowActions()
    ctrl_opt = ExhaustionController(
        window_actions=act_opt,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_opt.trigger_exhaustion(now_monotonic=0.0)
    ctrl_opt.step(now_monotonic=30.0, active_pids_by_app={"app-a": (303,)})
    s_term = ctrl_opt.step(now_monotonic=60.0, active_pids_by_app={"app-a": (303,)})
    assert s_term.state == "blocked"
    assert s_term.reason_code == "FORCE_TERMINATED_OPT_IN"
    assert s_term.force_terminated_pids == (303,)
    assert act_opt.terminated == [303]


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native adapter safety check")
def test_windows_window_action_adapter_safe_guards() -> None:
    adapter = Win32WindowActionAdapter()
    # Invalid PID fails safe (refuses force-kill, sends no close).
    assert adapter.has_active_save_prompt(-1) is True
    assert adapter.request_graceful_close(-1) is False
    assert adapter.terminate_process(-1) is False
