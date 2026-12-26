"""Tests for Slice F: standalone Windows agent bootstrap, lifecycle, mutex, config, and logging."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import threading
from uuid import uuid4

import pytest

from tymora_agent.application import TymoraAgentApp
from tymora_agent.config import AgentConfig, AgentConfigError
from tymora_agent.lifecycle import AgentState, InvalidLifecycleTransitionError, LifecycleMachine
from tymora_agent.logging_setup import LOG_FILENAME, close_logging, configure_logging, scrub_sensitive_text
from tymora_agent.platform.windows_instance import (
    ERROR_ACCESS_DENIED,
    ERROR_ALREADY_EXISTS,
    AlreadyRunningError,
    MutexCleanupError,
    MutexUnavailableError,
    WindowsNamedMutexGuard,
)

AGENT_PKG_DIR = Path(__file__).resolve().parents[1] / "tymora_agent"


class _FakeMutexApi:
    def __init__(self, create_result: tuple[int, int] = (42, 0), raise_exc: Exception | None = None) -> None:
        self.create_result = create_result
        self.raise_exc = raise_exc
        self.created_names: list[str] = []
        self.released: list[int] = []
        self.closed: list[int] = []

    def create_mutex(self, name: str) -> tuple[int, int]:
        self.created_names.append(name)
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.create_result

    def release_mutex(self, handle: int) -> bool:
        self.released.append(handle)
        return True

    def close_handle(self, handle: int) -> bool:
        self.closed.append(handle)
        return True


def test_no_backend_imports_anywhere_in_agent_package() -> None:
    """Agent package must remain strictly independent from backend.app."""
    for py_file in AGENT_PKG_DIR.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("backend"), f"Forbidden import in {py_file}: {alias.name}"
                    assert alias.name != "fastapi", f"Forbidden import in {py_file}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("backend"), f"Forbidden import in {py_file}: {node.module}"
                assert not node.module.startswith("fastapi"), f"Forbidden import in {py_file}: {node.module}"


def test_lifecycle_valid_and_invalid_transitions() -> None:
    machine = LifecycleMachine()
    assert machine.state == AgentState.NEW

    machine.transition_to(AgentState.STARTING)
    machine.transition_to(AgentState.RUNNING)
    machine.transition_to(AgentState.STOPPING)
    machine.transition_to(AgentState.STOPPED)
    assert machine.history == (
        AgentState.NEW,
        AgentState.STARTING,
        AgentState.RUNNING,
        AgentState.STOPPING,
        AgentState.STOPPED,
    )

    # STOPPED is terminal — no restart/duplicate initialization.
    for target in AgentState:
        with pytest.raises(InvalidLifecycleTransitionError):
            machine.transition_to(target)

    # FAILED is terminal.
    failed = LifecycleMachine()
    failed.transition_to(AgentState.FAILED)
    for target in AgentState:
        with pytest.raises(InvalidLifecycleTransitionError):
            failed.transition_to(target)

    # Cannot jump NEW -> RUNNING or NEW -> STOPPED.
    fresh = LifecycleMachine()
    with pytest.raises(InvalidLifecycleTransitionError):
        fresh.transition_to(AgentState.RUNNING)
    with pytest.raises(InvalidLifecycleTransitionError):
        fresh.transition_to(AgentState.STOPPED)


def test_config_validation_and_separation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AgentConfig.from_data_dir(tmp_path / "agent")
    assert cfg.db_path.parent != cfg.log_dir
    assert cfg.db_path.name == "agent.db"
    assert cfg.log_dir.name == "logs"
    assert cfg.mutex_name.startswith("Local\\")

    # Reject missing LOCALAPPDATA when no override is supplied.
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir()

    # Reject log_dir overlapping db_path.parent.
    with pytest.raises(AgentConfigError):
        AgentConfig(data_dir=tmp_path, db_path=tmp_path / "agent.db", log_dir=tmp_path)

    # Reject invalid log level, rotation bounds, non-Local mutex name, boolean/zero poll interval.
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, log_level="VERBOSE")
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, log_max_bytes=100)
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, log_backup_count=0)
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, mutex_name=r"Global\WrongScope")
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, shutdown_poll_seconds=0)
    with pytest.raises(AgentConfigError):
        AgentConfig.from_data_dir(tmp_path, shutdown_poll_seconds=True)  # type: ignore[arg-type]


def test_mutex_guard_acquire_release_and_failures() -> None:
    # Happy path + idempotent double release.
    api = _FakeMutexApi(create_result=(123, 0))
    guard = WindowsNamedMutexGuard(r"Local\TestTymora1", api=api)
    guard.acquire()
    assert guard.is_owned is True
    guard.acquire()  # idempotent
    assert len(api.created_names) == 1
    guard.release()
    guard.release()
    assert api.released == [123]
    assert api.closed == [123]
    assert guard.is_owned is False

    # Already exists -> closes duplicate handle WITHOUT calling ReleaseMutex on owner!
    dup_api = _FakeMutexApi(create_result=(999, ERROR_ALREADY_EXISTS))
    dup_guard = WindowsNamedMutexGuard(r"Local\TestTymora2", api=dup_api)
    with pytest.raises(AlreadyRunningError):
        dup_guard.acquire()
    assert dup_api.released == []
    assert dup_api.closed == [999]
    assert dup_guard.is_owned is False

    # Null handle / access denied -> fail closed.
    err_api = _FakeMutexApi(create_result=(0, ERROR_ACCESS_DENIED))
    err_guard = WindowsNamedMutexGuard(r"Local\TestTymora3", api=err_api)
    with pytest.raises(MutexUnavailableError):
        err_guard.acquire()

    # OSError during CreateMutexW -> fail closed.
    os_api = _FakeMutexApi(raise_exc=OSError("kernel error"))
    os_guard = WindowsNamedMutexGuard(r"Local\TestTymora4", api=os_api)
    with pytest.raises(MutexUnavailableError):
        os_guard.acquire()

    # Non-Local prefix rejected.
    with pytest.raises(MutexUnavailableError):
        WindowsNamedMutexGuard(r"Global\Forbidden", api=api)


def test_logging_rotation_and_privacy_scrubbing(tmp_path: Path) -> None:
    cfg = AgentConfig.from_data_dir(tmp_path / "agent", log_max_bytes=1024, log_backup_count=2)
    logger, _handler = configure_logging(cfg)
    try:
        logger.info("event=test_safe_entry status=ok")
        logger.info("hmac_secret=super_secret_value_12345")
        logger.info("Authorization: Bearer abc.def.ghi")
        logger.info("window_title=Private Document Title")
        for i in range(60):
            logger.info("event=rotation_check index=%d payload=%s", i, "x" * 40)
    finally:
        close_logging(logger)

    log_files = sorted(p.name for p in cfg.log_dir.glob(f"{LOG_FILENAME}*"))
    assert LOG_FILENAME in log_files
    assert f"{LOG_FILENAME}.1" in log_files
    assert len(log_files) <= 3  # active + 2 backups

    combined = "\n".join((cfg.log_dir / name).read_text(encoding="utf-8") for name in log_files)
    assert "super_secret_value_12345" not in combined
    assert "abc.def.ghi" not in combined
    assert "Private Document Title" not in combined
    assert scrub_sensitive_text("url=https://private.example/secret") == "[REDACTED_SENSITIVE_LOG_ENTRY]"


def test_app_repeated_start_stop_and_failure_releases_mutex(tmp_path: Path) -> None:
    cfg = AgentConfig.from_data_dir(tmp_path / "agent")
    api = _FakeMutexApi(create_result=(77, 0))
    app = TymoraAgentApp(cfg, instance_guard=WindowsNamedMutexGuard(cfg.mutex_name, api=api))

    stop_event = threading.Event()
    stop_event.set()
    assert app.run(stop_event=stop_event) == 0
    assert app.state == AgentState.STOPPED
    assert api.released == [77]
    assert api.closed == [77]

    # Repeated start on STOPPED instance fails cleanly.
    with pytest.raises(InvalidLifecycleTransitionError):
        app.start()

    # Repeated stop is idempotent.
    app.stop()
    assert app.state == AgentState.STOPPED

    # Startup hook error releases mutex and transitions to FAILED.
    fail_api = _FakeMutexApi(create_result=(88, 0))

    def _boom(_cfg, _log):
        raise RuntimeError("boom")

    fail_app = TymoraAgentApp(
        AgentConfig.from_data_dir(tmp_path / "agent_fail"),
        instance_guard=WindowsNamedMutexGuard(cfg.mutex_name, api=fail_api),
        on_start=_boom,
    )
    with pytest.raises(RuntimeError, match="boom"):
        fail_app.start()
    assert fail_app.state == AgentState.FAILED
    assert fail_api.released == [88]
    assert fail_api.closed == [88]


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native named mutex test")
def test_windows_real_named_mutex_single_instance_and_release() -> None:
    mutex_name = f"Local\\TymoraTest_{uuid4().hex}"
    g1 = WindowsNamedMutexGuard(mutex_name)
    g2 = WindowsNamedMutexGuard(mutex_name)
    g1.acquire()
    try:
        assert g1.is_owned is True
        with pytest.raises(AlreadyRunningError):
            g2.acquire()
    finally:
        g1.release()
    assert g1.is_owned is False

    # After release, a new instance can acquire cleanly.
    g3 = WindowsNamedMutexGuard(mutex_name)
    try:
        g3.acquire()
        assert g3.is_owned is True
    finally:
        g3.release()


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows subprocess entrypoint test")
def test_windows_module_entrypoint_clean_exit(tmp_path: Path) -> None:
    agent_root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(agent_root)}
    proc = subprocess.run(
        [sys.executable, "-m", "tymora_agent", "--data-dir", str(tmp_path / "cli_agent"), "--once"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}"
    log_path = tmp_path / "cli_agent" / "logs" / LOG_FILENAME
    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    assert "event=agent_running" in content
    assert "event=agent_stopped" in content


def test_mutex_release_and_close_failures_raise_typed_error_and_fail_stop(tmp_path: Path) -> None:
    """PR #36 review fix: ReleaseMutex / CloseHandle failures raise MutexCleanupError and fail app.stop()."""

    class _FailMutexApi(_FakeMutexApi):
        def __init__(self, *, release_ok: bool = True, close_ok: bool = True) -> None:
            super().__init__(create_result=(55, 0))
            self.release_ok = release_ok
            self.close_ok = close_ok

        def release_mutex(self, handle: int) -> bool:
            self.released.append(handle)
            return self.release_ok

        def close_handle(self, handle: int) -> bool:
            self.closed.append(handle)
            return self.close_ok

    # ReleaseMutex returns False -> still closes handle, raises MutexCleanupError, double release is safe no-op.
    rel_api = _FailMutexApi(release_ok=False, close_ok=True)
    g_rel = WindowsNamedMutexGuard(r"Local\TestRelFail", api=rel_api)
    g_rel.acquire()
    with pytest.raises(MutexCleanupError, match="ReleaseMutex returned false"):
        g_rel.release()
    assert rel_api.released == [55]
    assert rel_api.closed == [55]
    g_rel.release()  # idempotent
    assert rel_api.released == [55]
    assert rel_api.closed == [55]

    # CloseHandle returns False -> raises MutexCleanupError, double release is safe no-op.
    cls_api = _FailMutexApi(release_ok=True, close_ok=False)
    g_cls = WindowsNamedMutexGuard(r"Local\TestClsFail", api=cls_api)
    g_cls.acquire()
    with pytest.raises(MutexCleanupError, match="CloseHandle returned false"):
        g_cls.release()
    assert cls_api.released == [55]
    assert cls_api.closed == [55]
    g_cls.release()
    assert cls_api.closed == [55]

    # App.stop() must transition to FAILED (NOT STOPPED) when mutex cleanup fails.
    stop_api = _FailMutexApi(release_ok=False, close_ok=True)
    cfg = AgentConfig.from_data_dir(tmp_path / "stop_fail")
    app = TymoraAgentApp(cfg, instance_guard=WindowsNamedMutexGuard(cfg.mutex_name, api=stop_api))
    app.start()
    assert app.state == AgentState.RUNNING
    with pytest.raises(MutexCleanupError):
        app.stop()
    assert app.state == AgentState.FAILED
    log_text = (cfg.log_dir / LOG_FILENAME).read_text(encoding="utf-8")
    assert "event=agent_mutex_cleanup_failed" in log_text
    assert "event=agent_stopped" not in log_text


def test_startup_failure_with_mutex_cleanup_failure_preserves_original_error(tmp_path: Path) -> None:
    """PR #36 review fix: mutex cleanup errors during startup failure cannot mask original error or skip close."""

    class _BoomReleaseApi(_FakeMutexApi):
        def release_mutex(self, handle: int) -> bool:
            self.released.append(handle)
            return False

    cfg = AgentConfig.from_data_dir(tmp_path / "double_fail")
    api = _BoomReleaseApi(create_result=(66, 0))

    class _OriginalStartupError(RuntimeError):
        pass

    def _boom(_cfg, _log):
        raise _OriginalStartupError("original failure")

    app = TymoraAgentApp(
        cfg,
        instance_guard=WindowsNamedMutexGuard(cfg.mutex_name, api=api),
        on_start=_boom,
    )
    with pytest.raises(_OriginalStartupError, match="original failure"):
        app.start()

    assert app.state == AgentState.FAILED
    assert api.released == [66]
    assert api.closed == [66]
    # Log file handlers are closed cleanly and both events are recorded without secrets.
    assert app._logger is None
    log_text = (cfg.log_dir / LOG_FILENAME).read_text(encoding="utf-8")
    assert "event=agent_mutex_cleanup_failed" in log_text
    assert "MutexCleanupError" in log_text
    assert "event=agent_failed state=FAILED error_type=_OriginalStartupError" in log_text
