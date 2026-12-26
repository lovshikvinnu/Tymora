"""Comprehensive deterministic and Win32 smoke tests for Slice O (graceful cutoff)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sys
from unittest.mock import patch
from uuid import uuid4

import pytest

from tymora_agent.enforcement import (
    ExhaustionController,
    LeaseAuthorizationError,
    PreferenceValidationError,
    Win32WindowActionAdapter,
    detect_save_prompt_in_windows,
    parse_enforcement_preferences,
)
from tymora_agent.monitoring.models import ProcessInstanceKey
from tymora_agent.reconciliation.models import (
    AgentActiveCommandSnapshot,
    AgentDeviceSnapshot,
    AgentEntitlementSnapshot,
    AgentLeaseSnapshot,
    AgentSessionSnapshot,
    AgentStateSnapshot,
    AgentTargetsSnapshot,
    ReconciliationOutcome,
)
from tymora_agent.security import VerifiedLeaseContract

BASE_UTC = datetime(2026, 12, 26, 16, 0, 0, tzinfo=timezone.utc)


def _inst(pid: int, created: int = 1000, session_id: int = 1) -> ProcessInstanceKey:
    return ProcessInstanceKey(pid=pid, creation_filetime_100ns=created, session_id=session_id)


class _FakeWindowActions:
    def __init__(
        self,
        *,
        save_prompt_instances: set[ProcessInstanceKey] | None = None,
        live_instances: set[ProcessInstanceKey] | None = None,
        replace_on_prompt_check: set[ProcessInstanceKey] | None = None,
        supports_safe_force_termination: bool = True,
        terminate_ok: bool = True,
    ) -> None:
        self.save_prompt_instances = set(save_prompt_instances or ())
        self.live_instances = None if live_instances is None else set(live_instances)
        self.replace_on_prompt_check = set(replace_on_prompt_check or ())
        self.supports_safe_force_termination = supports_safe_force_termination
        self.terminate_ok = terminate_ok
        self.close_sent: list[ProcessInstanceKey] = []
        self.terminated: list[ProcessInstanceKey] = []
        self.prompt_checks: list[tuple[ProcessInstanceKey, tuple[ProcessInstanceKey, ...]]] = []

    def is_same_live_instance(self, instance: ProcessInstanceKey) -> bool:
        if self.live_instances is None:
            return True
        return instance in self.live_instances

    def request_graceful_close(self, instance: ProcessInstanceKey) -> bool:
        self.close_sent.append(instance)
        return True

    def has_active_save_prompt(
        self,
        instance: ProcessInstanceKey,
        *,
        related_instances: tuple[ProcessInstanceKey, ...] = (),
    ) -> bool:
        self.prompt_checks.append((instance, related_instances))
        if instance in self.replace_on_prompt_check and self.live_instances is not None:
            # Simulate process exiting or PID being reused between save-prompt check and terminate!
            self.live_instances.discard(instance)
        if instance in self.save_prompt_instances:
            return True
        return any(rel in self.save_prompt_instances for rel in related_instances)

    def terminate_process(self, instance: ProcessInstanceKey) -> bool:
        if self.terminate_ok:
            self.terminated.append(instance)
            return True
        return False


def _reconciled_outcome(
    *,
    device_id: str | None = None,
    session_id: str | None = None,
    lease_id: str | None = None,
    sequence_number: int = 2,
    target_hash: str = "a" * 64,
    state_target_hash: str | None = None,
    device_status: str = "active",
    session_status: str = "active",
    lease_status: str = "active",
    issued_at: datetime = BASE_UTC,
    expires_at: datetime = BASE_UTC + timedelta(seconds=60),
    active_command: AgentActiveCommandSnapshot | None = None,
    status: str = "reconciled",
    unverified_active_lease: bool = False,
) -> ReconciliationOutcome:
    dev_id = device_id or str(uuid4())
    sess_id = session_id or str(uuid4())
    l_id = lease_id or str(uuid4())
    ext_id = str(uuid4())
    eff_state_hash = state_target_hash if state_target_hash is not None else target_hash
    lease = VerifiedLeaseContract(
        lease_id=l_id,
        entertainment_session_id=sess_id,
        device_id=dev_id,
        sequence_number=sequence_number,
        entitlement_type="extension",
        authorized_seconds=60,
        issued_at=issued_at,
        expires_at=expires_at,
        target_snapshot_hash=target_hash,
        policy_snapshot_hash="b" * 64,
        signing_key_id="signing-v1",
        contract_version=1,
        extension_authorization_id=ext_id,
    )
    state = AgentStateSnapshot(
        device=AgentDeviceSnapshot(
            device_id=dev_id,
            display_name="Test PC",
            status=device_status,
            target_version=1,
            target_hash=eff_state_hash,
            last_seen_at=BASE_UTC,
        ),
        session=AgentSessionSnapshot(
            id=sess_id,
            device_id=dev_id,
            status=session_status,
            started_at=BASE_UTC - timedelta(minutes=5),
            paused_at=None,
            total_active_seconds=60,
            credits_deducted_seconds=60,
        ),
        current_lease=AgentLeaseSnapshot(
            lease_id=l_id,
            entertainment_session_id=sess_id,
            device_id=dev_id,
            sequence_number=sequence_number,
            entitlement_type="extension",
            authorized_seconds=60,
            status=lease_status,
            issued_at=issued_at,
            expires_at=expires_at,
            target_snapshot_id=str(uuid4()),
            target_snapshot_hash=target_hash,
            signing_key_id="signing-v1",
            contract_version=1,
            extension_authorization_id=ext_id,
        ),
        active_command_summary=active_command,
        targets=AgentTargetsSnapshot(
            target_version=1,
            target_hash=eff_state_hash,
            snapshot_id=str(uuid4()),
            canonical_json="[]",
            effective_target_keys=(),
            items=(),
        ),
        target_exclusions=(),
        key_revocation_list_envelope={"revocation_list": {}, "root_signature": ""},
        entitlement=AgentEntitlementSnapshot(
            available_wallet_seconds=0,
            reserved_wallet_seconds=0,
            has_active_extension_authorization=True,
            extension_remaining_exposure_seconds=240,
            max_lease_seconds=900,
        ),
        server_time=BASE_UTC,
    )
    return ReconciliationOutcome(
        status=status,  # type: ignore[arg-type]
        reason_code="OK",
        detail="test",
        health_state="recovering",
        state=state,
        verified_lease=lease,
        unverified_active_lease=unverified_active_lease,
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
    "mode,warn_blocked,warn_persistent,warn_scope,warn_deferred,post_persistent,post_scope",
    [
        ("close_and_lock", True, True, "persistent_until_authorized", False, True, "persistent_until_authorized"),
        ("close_without_persistent_lock", True, False, "session_until_authorized", False, False, "session_until_authorized"),
        ("keep_open_during_grace", False, False, "none", True, False, "session_until_authorized"),
    ],
)
def test_cutoff_all_modes_distinct_contracts_and_no_free_usage(
    mode: str,
    warn_blocked: bool,
    warn_persistent: bool,
    warn_scope: str,
    warn_deferred: bool,
    post_persistent: bool,
    post_scope: str,
) -> None:
    actions = _FakeWindowActions()
    prefs = parse_enforcement_preferences(_valid_prefs_dict(mode))
    ctrl = ExhaustionController(preferences=prefs, window_actions=actions)
    app_inst = _inst(500, created=1111)

    ctrl.trigger_exhaustion(now_monotonic=100.0, reason_code="LEASE_EXPIRED")
    # During 30s save warning: zero close requests, zero forced kills, zero authorized grace usage!
    s_warn = ctrl.step(now_monotonic=110.0, active_instances_by_app={"app-a": (app_inst,)})
    assert s_warn.state == "save_warning"
    assert s_warn.exhaustion_mode == mode
    assert s_warn.save_warning_active is True
    assert s_warn.relaunch_blocked is warn_blocked
    assert s_warn.persistent_lock_active is warn_persistent
    assert s_warn.lock_scope == warn_scope
    assert s_warn.close_deferred_for_grace is warn_deferred
    assert s_warn.authorized_grace_usage_seconds == 0
    assert actions.close_sent == [] and actions.terminated == []

    # At t=130 -> transitions to graceful_close_requested, sends WM_CLOSE once.
    s_close = ctrl.step(now_monotonic=130.0, active_instances_by_app={"app-a": (app_inst,)})
    assert s_close.state == "graceful_close_requested"
    assert s_close.relaunch_blocked is True
    assert s_close.persistent_lock_active is post_persistent
    assert s_close.lock_scope == post_scope
    assert s_close.close_deferred_for_grace is False
    assert s_close.authorized_grace_usage_seconds == 0
    assert actions.close_sent == [app_inst] and actions.terminated == []

    # App closes cleanly at t=140 -> blocked (relaunch prevented until new verified lease).
    s_closed = ctrl.step(now_monotonic=140.0, active_instances_by_app={})
    assert s_closed.state == "blocked" and s_closed.reason_code == "CLOSED_CLEANLY"
    assert s_closed.relaunch_blocked is True
    assert s_closed.persistent_lock_active is post_persistent
    assert s_closed.lock_scope == post_scope

    # None of the three modes resumes authorized without a verified backend lease!
    s_still = ctrl.step(now_monotonic=500.0, active_instances_by_app={"app-a": (_inst(501, created=2222),)})
    assert s_still.state == "needs_attention" and s_still.relaunch_blocked is True

    # Only a current, reconciled, validly-bound backend lease restores authorized state.
    rec_ok = _reconciled_outcome()
    assert rec_ok.verified_lease is not None
    ctrl.apply_verified_lease(
        rec_ok,
        now_utc=BASE_UTC + timedelta(seconds=10),
        expected_device_id=rec_ok.verified_lease.device_id,
    )
    assert ctrl.state == "authorized"


def test_cutoff_pid_reuse_does_not_suppress_close_or_accept_bare_pids() -> None:
    actions = _FakeWindowActions()
    ctrl = ExhaustionController(window_actions=actions)
    ctrl.trigger_exhaustion(now_monotonic=0.0)

    # Bare integer PIDs MUST be rejected.
    with pytest.raises(TypeError):
        ctrl.step(now_monotonic=30.0, active_instances_by_app={"app-a": (500,)})  # type: ignore[arg-type]

    old_inst = _inst(500, created=1000, session_id=1)
    reused_inst = _inst(500, created=2000, session_id=1)

    s1 = ctrl.step(now_monotonic=30.0, active_instances_by_app={"app-a": (old_inst,)})
    assert s1.graceful_close_sent_instances == (old_inst,)
    # Same instance does not receive duplicate WM_CLOSE.
    s2 = ctrl.step(now_monotonic=35.0, active_instances_by_app={"app-a": (old_inst,)})
    assert s2.graceful_close_sent_instances == ()
    # Same PID reused with a NEW creation_filetime_100ns MUST receive a fresh WM_CLOSE!
    s3 = ctrl.step(now_monotonic=40.0, active_instances_by_app={"app-a": (reused_inst,)})
    assert s3.graceful_close_sent_instances == (reused_inst,)
    assert actions.close_sent == [old_inst, reused_inst]


def test_cutoff_save_prompt_protection_default_no_force_and_opt_in_force() -> None:
    # 1. Default (force_terminate_opt_in empty): app remains open after close wait -> needs_attention, NEVER killed!
    i1 = _inst(101, created=1001)
    act_default = _FakeWindowActions()
    ctrl_default = ExhaustionController(window_actions=act_default)
    ctrl_default.trigger_exhaustion(now_monotonic=0.0)
    ctrl_default.step(now_monotonic=30.0, active_instances_by_app={"app-a": (i1,)})
    s_timeout = ctrl_default.step(now_monotonic=60.0, active_instances_by_app={"app-a": (i1,)})
    assert s_timeout.state == "needs_attention"
    assert s_timeout.reason_code == "PROCESS_REMAINS_OPEN"
    assert s_timeout.health_state == "needs_attention"
    assert s_timeout.authorized_grace_usage_seconds == 0
    assert act_default.terminated == []

    # 2. Explicit force opt-in WITH active save prompt -> STILL NEVER force-killed!
    i2 = _inst(202, created=2002)
    act_save = _FakeWindowActions(save_prompt_instances={i2})
    ctrl_save = ExhaustionController(
        window_actions=act_save,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_save.trigger_exhaustion(now_monotonic=0.0)
    ctrl_save.step(now_monotonic=30.0, active_instances_by_app={"app-a": (i2,)})
    s_save = ctrl_save.step(now_monotonic=60.0, active_instances_by_app={"app-a": (i2,)})
    assert s_save.state == "needs_attention"
    assert s_save.reason_code == "SAVE_PROMPT_ACTIVE"
    assert s_save.save_prompt_protected_instances == (i2,)
    assert act_save.close_sent == [] and act_save.terminated == []

    # 3. Explicit force opt-in WITH helper-process dialog -> NEVER force-killed!
    target = _inst(303, created=3003)
    helper = _inst(304, created=3004)
    act_helper = _FakeWindowActions(save_prompt_instances={helper})
    ctrl_helper = ExhaustionController(
        window_actions=act_helper,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_helper.trigger_exhaustion(now_monotonic=0.0)
    ctrl_helper.step(
        now_monotonic=30.0,
        active_instances_by_app={"app-a": (target,)},
        related_instances_by_app={"app-a": (helper,)},
    )
    s_helper = ctrl_helper.step(
        now_monotonic=60.0,
        active_instances_by_app={"app-a": (target,)},
        related_instances_by_app={"app-a": (helper,)},
    )
    assert s_helper.state == "needs_attention"
    assert s_helper.reason_code == "SAVE_PROMPT_ACTIVE"
    assert act_helper.terminated == []

    # 4. Process exits or PID is reused between save-prompt check and terminate -> NEVER killed!
    raced = _inst(404, created=4004)
    act_race = _FakeWindowActions(live_instances={raced}, replace_on_prompt_check={raced})
    ctrl_race = ExhaustionController(
        window_actions=act_race,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_race.trigger_exhaustion(now_monotonic=0.0)
    ctrl_race.step(now_monotonic=30.0, active_instances_by_app={"app-a": (raced,)})
    s_race = ctrl_race.step(now_monotonic=60.0, active_instances_by_app={"app-a": (raced,)})
    assert s_race.state == "needs_attention"
    assert s_race.reason_code == "PROCESS_INSTANCE_CHANGED"
    assert act_race.terminated == []

    # 5. Adapter explicitly certifying safe force termination, same live instance, zero prompts -> terminates once.
    i5 = _inst(505, created=5005)
    act_opt = _FakeWindowActions(live_instances={i5}, supports_safe_force_termination=True)
    ctrl_opt = ExhaustionController(
        window_actions=act_opt,
        force_terminate_opt_in={"app-a": True},
    )
    ctrl_opt.trigger_exhaustion(now_monotonic=0.0)
    ctrl_opt.step(now_monotonic=30.0, active_instances_by_app={"app-a": (i5,)})
    s_term = ctrl_opt.step(now_monotonic=60.0, active_instances_by_app={"app-a": (i5,)})
    assert s_term.state == "blocked"
    assert s_term.reason_code == "FORCE_TERMINATED_OPT_IN"
    assert s_term.force_terminated_instances == (i5,)
    assert act_opt.terminated == [i5]


def test_detect_save_prompt_catches_helper_owned_dialog() -> None:
    # Target PID 100 is visible & enabled; SEPARATE helper PID 200 owns a #32770 dialog whose GW_OWNER is PID 100!
    assert (
        detect_save_prompt_in_windows(
            monitored_pids=frozenset({100}),
            visible_windows=[
                (100, "MainAppWindow", 0, None),
                (200, "#32770", 0, 100),
            ],
        )
        is True
    )
    # Unrelated dialog owned by unrelated process -> does NOT falsely trigger.
    assert (
        detect_save_prompt_in_windows(
            monitored_pids=frozenset({100}),
            visible_windows=[
                (100, "MainAppWindow", 0, None),
                (300, "#32770", 0, 300),
            ],
        )
        is False
    )


def test_win32_adapter_force_termination_fails_closed_even_when_opted_in() -> None:
    adapter = Win32WindowActionAdapter()
    assert adapter.supports_safe_force_termination is False
    target = _inst(606, created=6006)
    assert adapter.terminate_process(target) is False

    ctrl = ExhaustionController(window_actions=adapter, force_terminate_opt_in={"app-a": True})
    ctrl.trigger_exhaustion(now_monotonic=0.0)
    with (
        patch.object(adapter, "has_active_save_prompt", return_value=False),
        patch.object(adapter, "request_graceful_close", return_value=True),
        patch.object(adapter, "is_same_live_instance", return_value=True),
    ):
        ctrl.step(now_monotonic=30.0, active_instances_by_app={"app-a": (target,)})
        s_fc = ctrl.step(now_monotonic=60.0, active_instances_by_app={"app-a": (target,)})
    assert s_fc.state == "needs_attention"
    assert s_fc.reason_code == "FORCE_TERMINATION_UNSAFE_FAIL_CLOSED"
    assert s_fc.force_terminated_instances == ()


def test_apply_verified_lease_validates_freshness_reconciliation_and_bindings() -> None:
    dev_id = str(uuid4())
    sess_id = str(uuid4())
    target_hash = "a" * 64
    now = BASE_UTC + timedelta(seconds=10)
    ctrl = ExhaustionController(window_actions=_FakeWindowActions())
    ctrl.trigger_exhaustion(
        now_monotonic=0.0,
        exhausted_lease_id=str(uuid4()),
        exhausted_session_id=sess_id,
        exhausted_sequence_number=2,
    )
    ctrl.step(now_monotonic=30.0, active_instances_by_app={"app-a": (_inst(100, 1000),)})
    ctrl.step(now_monotonic=60.0, active_instances_by_app={"app-a": (_inst(100, 1000),)})
    assert ctrl.state == "needs_attention"

    valid = _reconciled_outcome(
        device_id=dev_id,
        session_id=sess_id,
        sequence_number=3,
        target_hash=target_hash,
    )

    # 1. Bare VerifiedLeaseContract (not a ReconciliationOutcome) rejected.
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid.verified_lease, now_utc=now, expected_device_id=dev_id)  # type: ignore[arg-type]

    # 1b. Omitting mandatory local expected_device_id fails immediately.
    with pytest.raises(TypeError):
        ctrl.apply_verified_lease(valid, now_utc=now)  # type: ignore[call-arg]

    # 2. Naive datetime / blank expected_device_id / invalid max age rejected.
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=datetime(2026, 12, 26, 16, 0, 10), expected_device_id=dev_id)
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id="   ")
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id, max_reconciliation_age_seconds=0)
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id, max_reconciliation_age_seconds=61)
    for bad_age in (float("nan"), float("inf"), float("-inf"), 10**400, -(10**400)):
        with pytest.raises(LeaseAuthorizationError):
            ctrl.apply_verified_lease(
                valid,
                now_utc=now,
                expected_device_id=dev_id,
                max_reconciliation_age_seconds=bad_age,
            )

    # 2b. Stale reconciliation snapshot (still-valid lease, old state.server_time > 30s ago) rejected!
    # Simulates backend issuing Pause/Stop after reconciliation while old signed lease hasn't expired.
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(
            valid,
            now_utc=BASE_UTC + timedelta(seconds=31),
            expected_device_id=dev_id,
        )
    assert ctrl.state == "needs_attention"

    # 2c. Future-skewed reconciliation snapshot (state.server_time > 30s ahead of now_utc) rejected!
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(
            valid,
            now_utc=BASE_UTC - timedelta(seconds=31),
            expected_device_id=dev_id,
        )
    assert ctrl.state == "needs_attention"

    # 3. Unreconciled / unverified outcome rejected.
    for bad in (
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=3, status="recovering"),
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=3, unverified_active_lease=True),
        # 4. Expired or not-yet-issued lease rejected.
        _reconciled_outcome(
            device_id=dev_id,
            session_id=sess_id,
            sequence_number=3,
            issued_at=BASE_UTC - timedelta(seconds=120),
            expires_at=BASE_UTC - timedelta(seconds=1),
        ),
        _reconciled_outcome(
            device_id=dev_id,
            session_id=sess_id,
            sequence_number=3,
            issued_at=BASE_UTC + timedelta(seconds=30),
            expires_at=BASE_UTC + timedelta(seconds=90),
        ),
        # 5. Revoked device / paused session / non-active lease / active command rejected.
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=3, device_status="revoked"),
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=3, session_status="paused"),
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=3, lease_status="settled"),
        _reconciled_outcome(
            device_id=dev_id,
            session_id=sess_id,
            sequence_number=3,
            active_command=AgentActiveCommandSnapshot(
                command_id=str(uuid4()),
                command_type="pause",
                status="pending",
                lease_id=str(uuid4()),
                sequence_number=1,
            ),
        ),
        # 6. Mismatched target hash between signed lease and reconciled state rejected.
        _reconciled_outcome(
            device_id=dev_id,
            session_id=sess_id,
            sequence_number=3,
            target_hash=target_hash,
            state_target_hash="c" * 64,
        ),
        # 7. Stale sequence (<= exhausted sequence 2) for same session rejected.
        _reconciled_outcome(device_id=dev_id, session_id=sess_id, sequence_number=2, target_hash=target_hash),
    ):
        with pytest.raises(LeaseAuthorizationError):
            ctrl.apply_verified_lease(bad, now_utc=now, expected_device_id=dev_id, expected_session_id=sess_id, expected_target_hash=target_hash)
        assert ctrl.state == "needs_attention"  # state MUST remain unchanged!

    # 8. Caller-expected wrong device / session / target hash / min sequence rejected.
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=str(uuid4()))
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id, expected_session_id=str(uuid4()))
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id, expected_target_hash="d" * 64)
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id, min_sequence_number=4)
    assert ctrl.state == "needs_attention"

    # 9. Valid current reconciled authorization transitions cleanly to authorized!
    ctrl.apply_verified_lease(
        valid,
        now_utc=now,
        expected_device_id=dev_id,
        expected_session_id=sess_id,
        expected_target_hash=target_hash,
        min_sequence_number=3,
    )
    assert ctrl.state == "authorized"

    # 10. Re-applying that exact same reconciliation snapshot (even within freshness window) is rejected!
    ctrl.trigger_exhaustion(now_monotonic=100.0)
    with pytest.raises(LeaseAuthorizationError):
        ctrl.apply_verified_lease(valid, now_utc=now, expected_device_id=dev_id)
    assert ctrl.state == "save_warning"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native adapter safety check")
def test_windows_window_action_adapter_safe_guards() -> None:
    adapter = Win32WindowActionAdapter()
    bad = _inst(-1, created=0, session_id=0)
    # Invalid instance fails safe (refuses force-kill, sends no close).
    assert adapter.is_same_live_instance(bad) is False
    assert adapter.has_active_save_prompt(bad) is True
    assert adapter.request_graceful_close(bad) is False
    assert adapter.terminate_process(bad) is False
