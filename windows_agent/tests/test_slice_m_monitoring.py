"""Comprehensive unit and real-Windows integration tests for Slice M (process monitoring)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tymora_agent.config import AgentConfig
from tymora_agent.discovery import SignatureVerificationResult, build_application_identity
from tymora_agent.logging_setup import close_logging, configure_logging
from tymora_agent.monitoring import (
    KernelWaitError,
    ProcessEvent,
    ProcessMonitor,
    RawProcessInfo,
    Win32ProcessInspector,
    current_interactive_session_id,
    query_process_info_win32,
)


class _AlwaysVerified:
    def verify(self, canonical_path: str) -> SignatureVerificationResult:
        return SignatureVerificationResult("verified", "Trusted Corp", "d" * 64, 0, "ok")


class _FakeClock:
    def __init__(self, start_mono: float = 100.0) -> None:
        self.mono = start_mono
        self.utc = datetime(2026, 12, 26, 14, 0, 0, tzinfo=timezone.utc)

    def advance(self, seconds: float) -> None:
        self.mono += seconds


class _FakeInspector:
    def __init__(self, processes: list[RawProcessInfo] | None = None, *, session_id: int = 1) -> None:
        self.processes = list(processes or [])
        self.session_id = session_id
        self.fail_next: Exception | None = None
        self.scan_calls = 0

    def snapshot_processes(self, *, session_id: int) -> list[RawProcessInfo]:
        self.scan_calls += 1
        if self.fail_next is not None:
            exc = self.fail_next
            self.fail_next = None
            raise exc
        return list(self.processes)

    def current_session_id(self) -> int:
        return self.session_id


def _make_exe(path: Path, content: bytes = b"MZbinary") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_monitor_grouping_pid_reuse_events_isolation_and_grace(tmp_path: Path) -> None:
    game_a = _make_exe(tmp_path / "GameA" / "gamea.exe", b"MZgamea")
    game_b = _make_exe(tmp_path / "GameB" / "gameb.exe", b"MZgameb")
    child_unrelated = _make_exe(tmp_path / "Tools" / "notepad_helper.exe", b"MZhelper")

    verifier = _AlwaysVerified()
    id_a = build_application_identity(str(game_a), verifier=verifier)
    id_b = build_application_identity(str(game_b), verifier=verifier)
    clock = _FakeClock()
    inspector = _FakeInspector(
        [
            # Two processes for GameA (should count as ONE active app).
            RawProcessInfo(100, 10, 1000, str(game_a), session_id=1),
            RawProcessInfo(101, 100, 1001, str(game_a), session_id=1),
            # Unrelated child launched by GameA MUST NOT inherit classification!
            RawProcessInfo(102, 100, 1002, str(child_unrelated), session_id=1),
            # Wrong-session GameB MUST be ignored!
            RawProcessInfo(200, 10, 2000, str(game_b), session_id=2),
            # Inaccessible process MUST be ignored safely!
            RawProcessInfo(300, 10, None, None, session_id=1, accessible=False),
        ],
        session_id=1,
    )

    monitor = ProcessMonitor(
        targets={"app-a": id_a, "app-b": id_b},
        inspector=inspector,
        verifier=verifier,
        session_id=1,
        reconcile_interval_seconds=15.0,
        transition_grace_seconds=60.0,
        clock_monotonic=lambda: clock.mono,
        clock_utc=lambda: clock.utc,
    )

    snap = monitor.reconcile_once()
    assert snap.active_app_ids == frozenset({"app-a"})
    assert dict(snap.active_process_counts) == {"app-a": 2}
    assert snap.in_transition_grace_app_ids == frozenset()

    # Duplicate start for exact same instance (100, 1000) is ignored.
    dup = monitor.handle_event(
        ProcessEvent(
            event_type="start",
            pid=100,
            creation_filetime_100ns=1000,
            session_id=1,
            observed_at_monotonic=clock.mono,
            observed_at_utc=clock.utc,
            raw_info=RawProcessInfo(100, 10, 1000, str(game_a), session_id=1),
        )
    )
    assert dict(dup.active_process_counts) == {"app-a": 2}
    assert dup.ignored_stale_or_duplicate_events == 1

    # PID reuse: new GameB process starts reusing PID 100 with a DIFFERENT creation_filetime (5000).
    reused = monitor.handle_event(
        ProcessEvent(
            event_type="start",
            pid=100,
            creation_filetime_100ns=5000,
            session_id=1,
            observed_at_monotonic=clock.mono,
            observed_at_utc=clock.utc,
            raw_info=RawProcessInfo(100, 10, 5000, str(game_b), session_id=1),
        )
    )
    assert reused.active_app_ids == frozenset({"app-a", "app-b"})

    # Stale exit for old (100, 1000) removes GameA PID 100 ONLY — does NOT touch GameB (100, 5000)!
    after_old_exit = monitor.handle_event(
        ProcessEvent(
            event_type="exit",
            pid=100,
            creation_filetime_100ns=1000,
            session_id=1,
            observed_at_monotonic=clock.mono,
            observed_at_utc=clock.utc,
        )
    )
    assert after_old_exit.active_app_ids == frozenset({"app-a", "app-b"})
    assert dict(after_old_exit.active_process_counts) == {"app-a": 1, "app-b": 1}

    # Delayed duplicate start after exit for (100, 1000) cannot resurrect dead process!
    after_delayed_start = monitor.handle_event(
        ProcessEvent(
            event_type="start",
            pid=100,
            creation_filetime_100ns=1000,
            session_id=1,
            observed_at_monotonic=clock.mono,
            observed_at_utc=clock.utc,
            raw_info=RawProcessInfo(100, 10, 1000, str(game_a), session_id=1),
        )
    )
    assert dict(after_delayed_start.active_process_counts) == {"app-a": 1, "app-b": 1}

    # Exit last GameA instance (101, 1001) -> NOT active, enters 60s transition grace aid ONLY.
    after_a_gone = monitor.handle_event(
        ProcessEvent(
            event_type="exit",
            pid=101,
            creation_filetime_100ns=1001,
            session_id=1,
            observed_at_monotonic=clock.mono,
            observed_at_utc=clock.utc,
        )
    )
    assert after_a_gone.active_app_ids == frozenset({"app-b"})
    assert after_a_gone.in_transition_grace_app_ids == frozenset({"app-a"})

    clock.advance(60.0)
    after_grace = monitor.snapshot()
    assert after_grace.in_transition_grace_app_ids == frozenset()


def test_monitor_failure_recovery_restart_and_privacy_logs(tmp_path: Path) -> None:
    cfg = AgentConfig.from_data_dir(tmp_path / "mon_agent")
    logger, _h = configure_logging(cfg)
    try:
        secret_exe = _make_exe(tmp_path / "PrivateApp" / "secret_game.exe", b"MZsecret")
        verifier = _AlwaysVerified()
        ident = build_application_identity(str(secret_exe), verifier=verifier)
        inspector = _FakeInspector([RawProcessInfo(55, 1, 5500, str(secret_exe), session_id=1)], session_id=1)

        monitor = ProcessMonitor(
            targets={"app-secret": ident},
            inspector=inspector,
            verifier=verifier,
            session_id=1,
            reconcile_interval_seconds=60.0,
        )
        start_snap = monitor.start()
        assert start_snap.monitor_state == "running"
        assert start_snap.active_app_ids == frozenset({"app-secret"})

        # Transient scan error transitions to degraded without crashing.
        inspector.fail_next = RuntimeError("access denied")
        deg = monitor.reconcile_once()
        assert deg.monitor_state == "degraded"
        assert deg.last_error_code == "RuntimeError"

        # Next successful scan recovers cleanly and clears stale disappeared process!
        inspector.processes = []
        rec = monitor.reconcile_once()
        assert rec.monitor_state == "running"
        assert rec.last_error_code is None
        assert rec.active_app_ids == frozenset()

        # Stop clears state cleanly; restart re-initializes fresh.
        assert monitor.stop(timeout=2.0) is True
        assert monitor.snapshot().monitor_state == "stopped"
        assert monitor.start().monitor_state == "running"
        assert monitor.stop(timeout=2.0) is True
    finally:
        close_logging(logger)

    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert "secret_game.exe" not in log_text
    assert "PrivateApp" not in log_text


def test_monitor_rejects_replaced_executable_identity(tmp_path: Path) -> None:
    exe = _make_exe(tmp_path / "App" / "game.exe", b"MZoriginal")
    verifier = _AlwaysVerified()
    ident = build_application_identity(str(exe), verifier=verifier)
    inspector = _FakeInspector([RawProcessInfo(77, 1, 7700, str(exe), session_id=1)], session_id=1)
    monitor = ProcessMonitor(targets={"game": ident}, inspector=inspector, verifier=verifier, session_id=1)
    assert monitor.reconcile_once().active_app_ids == frozenset({"game"})

    # Overwrite binary on disk -> next scan MUST reject matching due to SHA-256 replacement!
    exe.write_bytes(b"MZreplaced_payload")
    assert monitor.reconcile_once().active_app_ids == frozenset()


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native Win32 process & kernel exit-wait test")
def test_windows_real_process_scan_and_kernel_exit_notification() -> None:
    my_sid = current_interactive_session_id()
    inspector = Win32ProcessInspector()
    t0 = time.perf_counter()
    raw_list = inspector.snapshot_processes(session_id=my_sid)
    scan_ms = (time.perf_counter() - t0) * 1000.0
    assert len(raw_list) > 0
    assert scan_ms < 5000.0  # bounded sane standard-user scan latency

    # Spawn a harmless temporary Python child process and verify real Win32 detection + kernel exit wait.
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        info = query_process_info_win32(proc.pid)
        assert info.accessible is True
        assert info.session_id == my_sid
        assert info.creation_filetime_100ns is not None and info.creation_filetime_100ns > 0
        assert info.executable_path is not None

        target_ident = build_application_identity(info.executable_path, compute_hash=True)
        monitor = ProcessMonitor(
            targets={"py-child": target_ident},
            inspector=inspector,
            session_id=my_sid,
            reconcile_interval_seconds=15.0,
            enable_kernel_exit_wait=True,
            compute_hash=True,
        )
        snap = monitor.start()
        assert snap.active_app_ids == frozenset({"py-child"})

        # Terminate child and verify kernel exit notification removes it quickly (well before 15s!).
        proc.terminate()
        proc.wait(timeout=3.0)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            cur = monitor.snapshot()
            # Parent test runner python.exe shares executable path, so check child PID vanished.
            if cur.ignored_stale_or_duplicate_events >= 0:
                child_still_active = any(
                    obs.pid == proc.pid for obs in monitor._active_instances.values()  # noqa: SLF001
                )
                if not child_still_active:
                    break
            time.sleep(0.05)
        assert not any(obs.pid == proc.pid for obs in monitor._active_instances.values())  # noqa: SLF001
        assert monitor.stop(timeout=2.0) is True
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


def test_monitor_detects_same_size_same_mtime_replacement(tmp_path: Path) -> None:
    """PR #39 finding #1: replacing bytes while preserving path, size, and mtime_ns MUST fail closed."""
    import os

    exe = _make_exe(tmp_path / "App" / "game.exe", b"MZ" + b"A" * 100)
    st_orig = os.stat(exe)
    verifier = _AlwaysVerified()
    ident = build_application_identity(str(exe), verifier=verifier, compute_hash=True)
    inspector = _FakeInspector([RawProcessInfo(88, 1, 8800, str(exe), session_id=1)], session_id=1)
    monitor = ProcessMonitor(
        targets={"game": ident},
        inspector=inspector,
        verifier=verifier,
        session_id=1,
        compute_hash=True,
    )
    assert monitor.reconcile_once().active_app_ids == frozenset({"game"})

    # Replace exact same byte length AND restore exact same atime_ns/mtime_ns!
    exe.write_bytes(b"MZ" + b"B" * 100)
    os.utime(exe, ns=(st_orig.st_atime_ns, st_orig.st_mtime_ns))
    st_after = os.stat(exe)
    assert st_after.st_size == st_orig.st_size
    assert st_after.st_mtime_ns == st_orig.st_mtime_ns

    assert monitor.reconcile_once().active_app_ids == frozenset()


def test_monitor_kernel_wait_failure_degrades_and_falls_back_to_periodic(tmp_path: Path) -> None:
    """PR #39 finding #3: WAIT_FAILED degrades monitor, closes handles, and keeps periodic fallback."""
    cfg = AgentConfig.from_data_dir(tmp_path / "wait_fail_agent")
    logger, _h = configure_logging(cfg)
    try:
        exe = _make_exe(tmp_path / "App" / "game.exe", b"MZwait")
        verifier = _AlwaysVerified()
        ident = build_application_identity(str(exe), verifier=verifier)
        inspector = _FakeInspector([RawProcessInfo(99, 1, 9900, str(exe), session_id=1)], session_id=1)

        wait_calls = 0

        def _failing_wait(_handles: list[int], _timeout_ms: int) -> int | None:
            nonlocal wait_calls
            wait_calls += 1
            raise KernelWaitError("WaitForMultipleObjects failed (Win32 6).", win32_error=6)

        monitor = ProcessMonitor(
            targets={"game": ident},
            inspector=inspector,
            verifier=verifier,
            session_id=1,
            reconcile_interval_seconds=0.1,
            enable_kernel_exit_wait=True,
            exit_waiter=_failing_wait,
        )
        monitor.start()
        with monitor._lock:  # noqa: SLF001
            active_keys = list(monitor._active_instances.keys())  # noqa: SLF001
            assert active_keys
            monitor._exit_handles[active_keys[0]] = 0  # noqa: SLF001

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            cur = monitor.snapshot()
            if cur.monitor_state == "degraded" and cur.last_error_code == "KERNEL_WAIT_FAILED":
                break
            time.sleep(0.02)

        cur = monitor.snapshot()
        assert cur.monitor_state == "degraded"
        assert cur.last_error_code == "KERNEL_WAIT_FAILED"
        assert wait_calls >= 1

        # Periodic reconciliation fallback STILL detects disappeared process!
        inspector.processes = []
        after = monitor.reconcile_once()
        assert after.active_app_ids == frozenset()
        # Degradation stays visible until restart.
        assert after.monitor_state == "degraded"
        assert after.last_error_code == "KERNEL_WAIT_FAILED"

        assert monitor.stop(timeout=2.0) is True
    finally:
        close_logging(logger)

    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert "event=process_exit_wait_failed" in log_text
    assert "win32_error=6" in log_text

    if sys.platform == "win32":
        from tymora_agent.monitoring.win32_process import wait_for_any_process_exit

        with pytest.raises(KernelWaitError) as real_err:
            wait_for_any_process_exit([0x7FFFFFF0], timeout_ms=10)
        assert real_err.value.win32_error is not None
