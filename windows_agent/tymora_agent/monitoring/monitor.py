"""Shared, privacy-minimal Windows process monitoring foundation (Slice M).

Combines:
- Initial full process scan at startup/recovery.
- Kernel process-exit notifications (WaitForMultipleObjects on matched target handles)
  OR pluggable ProcessEventSource for deterministic testing / future push-start sources.
- Low-frequency periodic reconciliation safety net (default 15s; zero busy polling).
- Strict PID-reuse protection via (pid, creation_filetime_100ns, session_id).
- Strict verified executable identity matching (never filename-only, never unrelated child inheritance).
- Read-only ActiveAppSnapshot (multiple processes per app count once; no accounting clock here).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from datetime import datetime, timezone
import logging
import threading
import time
from typing import Callable, Protocol

from tymora_agent.discovery.authenticode import AuthenticodeVerifier, Win32AuthenticodeVerifier
from tymora_agent.discovery.identity import ApplicationIdentity, verify_application_identity
from tymora_agent.discovery.paths import (
    ExecutablePathError,
    PathResolver,
    canonicalize_executable_path,
)
from tymora_agent.monitoring.models import (
    ActiveAppSnapshot,
    MonitorState,
    ProcessEvent,
    ProcessInstanceKey,
    ProcessObservation,
    RawProcessInfo,
)
from tymora_agent.monitoring.win32_process import (
    KernelWaitError,
    Win32ProcessInspector,
    close_handle_safe,
    open_process_sync_handle,
    wait_for_any_process_exit,
)

DEFAULT_RECONCILE_INTERVAL_SECONDS = 15.0
DEFAULT_TRANSITION_GRACE_SECONDS = 60.0
_MAX_EXITED_HISTORY = 4096
_MAX_SYNC_HANDLES = 63

ExitWaiter = Callable[[list[int], int], int | None]


class ProcessInspector(Protocol):
    def snapshot_processes(self, *, session_id: int) -> list[RawProcessInfo]: ...
    def current_session_id(self) -> int: ...


class ProcessMonitor:
    """Thread-safe, least-privilege process monitor tracking configured targets only."""

    def __init__(
        self,
        *,
        targets: Mapping[str, ApplicationIdentity],
        inspector: ProcessInspector | None = None,
        verifier: AuthenticodeVerifier | None = None,
        path_resolver: PathResolver | None = None,
        session_id: int | None = None,
        reconcile_interval_seconds: float = DEFAULT_RECONCILE_INTERVAL_SECONDS,
        transition_grace_seconds: float = DEFAULT_TRANSITION_GRACE_SECONDS,
        allow_unc: bool = False,
        enable_kernel_exit_wait: bool = False,
        exit_waiter: ExitWaiter | None = None,
        compute_hash: bool = True,
        clock_monotonic: Callable[[], float] | None = None,
        clock_utc: Callable[[], datetime] | None = None,
    ) -> None:
        if reconcile_interval_seconds <= 0:
            raise ValueError("reconcile_interval_seconds must be positive.")
        if transition_grace_seconds < 0:
            raise ValueError("transition_grace_seconds must be non-negative.")

        self._lock = threading.Lock()
        self._targets: dict[str, ApplicationIdentity] = dict(targets)
        self._by_canonical: dict[str, list[tuple[str, ApplicationIdentity]]] = {}
        for app_id, ident in self._targets.items():
            self._by_canonical.setdefault(ident.canonical_path, []).append((app_id, ident))

        self._inspector: ProcessInspector = inspector if inspector is not None else Win32ProcessInspector()
        self._verifier: AuthenticodeVerifier = verifier if verifier is not None else Win32AuthenticodeVerifier()
        self._path_resolver = path_resolver
        self._session_id: int = session_id if session_id is not None else self._inspector.current_session_id()
        self._reconcile_interval = float(reconcile_interval_seconds)
        self._transition_grace = float(transition_grace_seconds)
        self._allow_unc = allow_unc
        self._enable_kernel_exit_wait = enable_kernel_exit_wait
        self._kernel_wait_active = enable_kernel_exit_wait
        self._exit_waiter: ExitWaiter = (
            exit_waiter
            if exit_waiter is not None
            else (lambda handles, timeout_ms: wait_for_any_process_exit(handles, timeout_ms=timeout_ms))
        )
        self._compute_hash = compute_hash
        self._mono = clock_monotonic if clock_monotonic is not None else time.monotonic
        self._utc = clock_utc if clock_utc is not None else (lambda: datetime.now(timezone.utc))

        # Active matched target instances ONLY (never stores unrelated process inventory).
        self._active_instances: dict[ProcessInstanceKey, ProcessObservation] = {}
        self._last_exit_monotonic: dict[str, float] = {}
        self._exited_order: deque[ProcessInstanceKey] = deque()
        self._exited_set: set[ProcessInstanceKey] = set()

        # Optional kernel exit-wait handles (Win32 SYNCHRONIZE).
        self._exit_handles: dict[ProcessInstanceKey, int] = {}

        self._state: MonitorState = "stopped"
        self._last_error_code: str | None = None
        self._reconciliation_count = 0
        self._ignored_events = 0

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _record_exited(self, key: ProcessInstanceKey) -> None:
        if key in self._exited_set:
            return
        if len(self._exited_order) >= _MAX_EXITED_HISTORY:
            oldest = self._exited_order.popleft()
            self._exited_set.discard(oldest)
        self._exited_order.append(key)
        self._exited_set.add(key)

    def _close_handle_for(self, key: ProcessInstanceKey) -> None:
        handle = self._exit_handles.pop(key, None)
        if handle is not None:
            close_handle_safe(handle)

    def _close_all_handles(self) -> None:
        for handle in list(self._exit_handles.values()):
            close_handle_safe(handle)
        self._exit_handles.clear()

    def _verify_live(self, expected: ApplicationIdentity, canonical_path: str) -> tuple[bool, str]:
        """Freshly verify canonical path, Authenticode signature, and content hash (no weak stat cache)."""
        res = verify_application_identity(
            expected,
            observed_path=canonical_path,
            install_identity=expected.install_identity,
            allow_unc=self._allow_unc,
            path_resolver=self._path_resolver,
            verifier=self._verifier,
            compute_hash=self._compute_hash,
        )
        return (True, "OK") if res.matched else (False, res.reason_code)

    def _classify(
        self,
        raw: RawProcessInfo,
        *,
        now_mono: float,
        now_utc: datetime,
    ) -> ProcessObservation:
        if raw.session_id is not None and raw.session_id != self._session_id:
            return ProcessObservation(
                pid=raw.pid,
                parent_pid=raw.parent_pid,
                creation_filetime_100ns=raw.creation_filetime_100ns,
                session_id=raw.session_id,
                canonical_path=None,
                observed_at_monotonic=now_mono,
                observed_at_utc=now_utc,
                accessible=raw.accessible,
                classification="wrong_session",
                matched_app_id=None,
                match_reason_code="WRONG_SESSION",
            )
        if not raw.accessible or not raw.executable_path or raw.creation_filetime_100ns is None:
            return ProcessObservation(
                pid=raw.pid,
                parent_pid=raw.parent_pid,
                creation_filetime_100ns=raw.creation_filetime_100ns,
                session_id=raw.session_id,
                canonical_path=None,
                observed_at_monotonic=now_mono,
                observed_at_utc=now_utc,
                accessible=False,
                classification="inaccessible",
                matched_app_id=None,
                match_reason_code="INACCESSIBLE_PROCESS",
            )

        try:
            resolved = canonicalize_executable_path(
                raw.executable_path,
                allow_unc=self._allow_unc,
                path_resolver=self._path_resolver,
                require_exists=True,
            )
        except ExecutablePathError as exc:
            return ProcessObservation(
                pid=raw.pid,
                parent_pid=raw.parent_pid,
                creation_filetime_100ns=raw.creation_filetime_100ns,
                session_id=raw.session_id,
                canonical_path=None,
                observed_at_monotonic=now_mono,
                observed_at_utc=now_utc,
                accessible=True,
                classification="unclassified",
                matched_app_id=None,
                match_reason_code=exc.reason_code,
            )

        candidates = self._by_canonical.get(resolved.canonical_path)
        if not candidates:
            # Never inherit classification from parent_pid; unrelated child stays unclassified.
            return ProcessObservation(
                pid=raw.pid,
                parent_pid=raw.parent_pid,
                creation_filetime_100ns=raw.creation_filetime_100ns,
                session_id=raw.session_id,
                canonical_path=resolved.canonical_path,
                observed_at_monotonic=now_mono,
                observed_at_utc=now_utc,
                accessible=True,
                classification="unclassified",
                matched_app_id=None,
                match_reason_code="NOT_CONFIGURED_TARGET",
            )

        last_reason = "IDENTITY_MISMATCH"
        for app_id, expected in candidates:
            ok, reason = self._verify_live(expected, resolved.canonical_path)
            if ok:
                return ProcessObservation(
                    pid=raw.pid,
                    parent_pid=raw.parent_pid,
                    creation_filetime_100ns=raw.creation_filetime_100ns,
                    session_id=raw.session_id,
                    canonical_path=resolved.canonical_path,
                    observed_at_monotonic=now_mono,
                    observed_at_utc=now_utc,
                    accessible=True,
                    classification="matched_target",
                    matched_app_id=app_id,
                    match_reason_code="OK",
                )
            last_reason = reason

        return ProcessObservation(
            pid=raw.pid,
            parent_pid=raw.parent_pid,
            creation_filetime_100ns=raw.creation_filetime_100ns,
            session_id=raw.session_id,
            canonical_path=resolved.canonical_path,
            observed_at_monotonic=now_mono,
            observed_at_utc=now_utc,
            accessible=True,
            classification="unclassified",
            matched_app_id=None,
            match_reason_code=last_reason,
        )

    def _app_is_active_locked(self, app_id: str) -> bool:
        return any(obs.matched_app_id == app_id for obs in self._active_instances.values())

    def _track_handle_locked(self, key: ProcessInstanceKey) -> None:
        if not self._kernel_wait_active:
            return
        if key in self._exit_handles or len(self._exit_handles) >= _MAX_SYNC_HANDLES:
            return
        handle = open_process_sync_handle(key.pid)
        if handle is not None:
            self._exit_handles[key] = handle

    def _remove_instance_locked(self, key: ProcessInstanceKey, *, now_mono: float) -> None:
        obs = self._active_instances.pop(key, None)
        self._close_handle_for(key)
        self._record_exited(key)
        if obs is not None and obs.matched_app_id is not None:
            if not self._app_is_active_locked(obs.matched_app_id):
                self._last_exit_monotonic[obs.matched_app_id] = now_mono

    def reconcile_once(self) -> ActiveAppSnapshot:
        """Perform one bounded full scan and reconcile matched active target instances."""
        now_mono = self._mono()
        now_utc = self._utc()
        try:
            raw_list = self._inspector.snapshot_processes(session_id=self._session_id)
        except Exception as exc:
            with self._lock:
                self._state = "degraded"
                self._last_error_code = type(exc).__name__
                logging.getLogger("tymora_agent").warning(
                    "event=process_monitor_scan_failed error_type=%s",
                    type(exc).__name__,
                )
                return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)

        seen_matched: dict[ProcessInstanceKey, ProcessObservation] = {}
        for raw in raw_list:
            obs = self._classify(raw, now_mono=now_mono, now_utc=now_utc)
            if obs.classification == "matched_target" and obs.instance_key is not None:
                seen_matched[obs.instance_key] = obs

        with self._lock:
            # Remove exited/disappeared instances (prevents stale active state indefinitely).
            for existing_key in list(self._active_instances.keys()):
                if existing_key not in seen_matched:
                    self._remove_instance_locked(existing_key, now_mono=now_mono)
            # Add or refresh matched active instances.
            for key, obs in seen_matched.items():
                if key not in self._active_instances:
                    self._active_instances[key] = obs
                    self._track_handle_locked(key)
                else:
                    self._active_instances[key] = obs
                if obs.matched_app_id is not None:
                    self._last_exit_monotonic.pop(obs.matched_app_id, None)

            self._reconciliation_count += 1
            # Keep KERNEL_WAIT_FAILED degradation visible until explicit monitor restart.
            if self._last_error_code != "KERNEL_WAIT_FAILED":
                self._last_error_code = None
                if self._state in ("degraded", "restarting"):
                    self._state = "running"
            return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)

    def handle_event(self, event: ProcessEvent) -> ActiveAppSnapshot:
        """Process one normalized start/exit notification safely (PID-reuse & out-of-order safe)."""
        with self._lock:
            now_mono = event.observed_at_monotonic
            now_utc = event.observed_at_utc

            if event.event_type == "exit":
                if event.creation_filetime_100ns is None or event.session_id is None:
                    self._ignored_events += 1
                    return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)
                key = ProcessInstanceKey(
                    pid=event.pid,
                    creation_filetime_100ns=event.creation_filetime_100ns,
                    session_id=event.session_id,
                )
                if key in self._active_instances:
                    self._remove_instance_locked(key, now_mono=now_mono)
                else:
                    # Stale exit for a replaced PID or already-removed process: ignore safely.
                    self._record_exited(key)
                    self._ignored_events += 1
                return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)

            # event_type == "start"
            if event.raw_info is None:
                self._ignored_events += 1
                return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)
            obs = self._classify(event.raw_info, now_mono=now_mono, now_utc=now_utc)
            key = obs.instance_key
            if obs.classification != "matched_target" or key is None:
                return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)
            if key in self._exited_set or key in self._active_instances:
                # Duplicate or delayed start after exit for exact same instance: ignore.
                self._ignored_events += 1
                return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)

            self._active_instances[key] = obs
            self._track_handle_locked(key)
            if obs.matched_app_id is not None:
                self._last_exit_monotonic.pop(obs.matched_app_id, None)
            return self._build_snapshot_locked(now_mono=now_mono, now_utc=now_utc)

    def _build_snapshot_locked(self, *, now_mono: float, now_utc: datetime) -> ActiveAppSnapshot:
        counts: dict[str, int] = {}
        for obs in self._active_instances.values():
            if obs.matched_app_id is not None:
                counts[obs.matched_app_id] = counts.get(obs.matched_app_id, 0) + 1
        active_ids = frozenset(counts.keys())
        grace_ids = frozenset(
            app_id
            for app_id, exited_at in self._last_exit_monotonic.items()
            if app_id not in active_ids and (now_mono - exited_at) < self._transition_grace
        )
        return ActiveAppSnapshot(
            observed_at_utc=now_utc,
            observed_at_monotonic=now_mono,
            active_app_ids=active_ids,
            active_process_counts=tuple(sorted(counts.items())),
            in_transition_grace_app_ids=grace_ids,
            monitor_state=self._state,
            last_error_code=self._last_error_code,
            reconciliation_count=self._reconciliation_count,
            ignored_stale_or_duplicate_events=self._ignored_events,
        )

    def snapshot(self) -> ActiveAppSnapshot:
        with self._lock:
            return self._build_snapshot_locked(now_mono=self._mono(), now_utc=self._utc())

    def start(self) -> ActiveAppSnapshot:
        """Start monitoring with a fresh initial scan and low-frequency reconciliation thread."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._build_snapshot_locked(now_mono=self._mono(), now_utc=self._utc())
            self._active_instances.clear()
            self._last_exit_monotonic.clear()
            self._exited_order.clear()
            self._exited_set.clear()
            self._close_all_handles()
            self._kernel_wait_active = self._enable_kernel_exit_wait
            self._stop_event.clear()
            self._state = "restarting"
            self._last_error_code = None

        initial = self.reconcile_once()
        with self._lock:
            if self._state != "degraded":
                self._state = "running"
            self._thread = threading.Thread(
                target=self._run_loop,
                name="tymora-process-monitor",
                daemon=True,
            )
            self._thread.start()
            return self._build_snapshot_locked(now_mono=self._mono(), now_utc=self._utc())

    def stop(self, *, timeout: float = 2.0) -> bool:
        """Stop monitoring cleanly, release all wait handles, and clear active state."""
        self._stop_event.set()
        thread = self._thread
        stopped_cleanly = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            stopped_cleanly = not thread.is_alive()
        with self._lock:
            self._thread = None
            self._close_all_handles()
            self._active_instances.clear()
            self._last_exit_monotonic.clear()
            self._state = "stopped"
        return stopped_cleanly

    def _run_loop(self) -> None:
        last_reconcile = self._mono()
        while not self._stop_event.is_set():
            with self._lock:
                wait_active = self._kernel_wait_active
                handle_items = list(self._exit_handles.items()) if wait_active else []
            if wait_active and handle_items:
                keys = [k for k, _h in handle_items]
                handles = [h for _k, h in handle_items]
                # Bounded wait slice (max 500ms) keeps stop() responsive with near-zero CPU,
                # while full periodic reconciliation still runs ONLY at reconcile_interval.
                slice_ms = int(min(self._reconcile_interval, 0.5) * 1000)
                try:
                    idx = self._exit_waiter(handles, slice_ms)
                except KernelWaitError as exc:
                    with self._lock:
                        self._kernel_wait_active = False
                        self._close_all_handles()
                        self._state = "degraded"
                        self._last_error_code = "KERNEL_WAIT_FAILED"
                    logging.getLogger("tymora_agent").warning(
                        "event=process_exit_wait_failed win32_error=%s fallback=periodic_reconcile",
                        exc.win32_error,
                    )
                    continue
                if idx is not None and 0 <= idx < len(keys):
                    exited_key = keys[idx]
                    self.handle_event(
                        ProcessEvent(
                            event_type="exit",
                            pid=exited_key.pid,
                            creation_filetime_100ns=exited_key.creation_filetime_100ns,
                            session_id=exited_key.session_id,
                            observed_at_monotonic=self._mono(),
                            observed_at_utc=self._utc(),
                        )
                    )
                    continue
                if self._stop_event.is_set():
                    break
                if (self._mono() - last_reconcile) >= self._reconcile_interval:
                    self.reconcile_once()
                    last_reconcile = self._mono()
            else:
                if self._stop_event.wait(timeout=self._reconcile_interval):
                    break
                self.reconcile_once()
                last_reconcile = self._mono()
