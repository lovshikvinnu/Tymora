"""Privacy-safe, process-instance-aware Win32 graceful close & save-prompt helpers (Slice O).

Security & privacy invariants:
- NEVER reads, stores, or logs window titles or window content.
- Binds every action to Batch 04's ``ProcessInstanceKey(pid, creation_filetime_100ns, session_id)``
  so PID reuse cannot misdirect ``WM_CLOSE``, save-prompt checks, or termination checks.
- Save-prompt detection inspects visible top-level windows for the target instance, related
  sibling/helper instances, AND any ``#32770`` modal dialog whose ``GW_OWNER`` belongs to one of
  those PIDs (catching dialogs owned by helper processes). Fails safe (``True``) on any error.
- Automatic force termination on Windows is **intentionally disabled (fail-closed)** in this
  adapter until full cross-process helper-dialog safety is established without a check/use race.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Protocol

from tymora_agent.monitoring.models import ProcessInstanceKey

if sys.platform == "win32":
    from ctypes import wintypes

    _WM_CLOSE = 0x0010
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _WS_DISABLED = 0x08000000
    _GWL_STYLE = -16
    _GW_OWNER = 4

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _ENUMWINDOWSPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_ENUMWINDOWSPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def _is_valid_instance_key(instance: ProcessInstanceKey) -> bool:
    return (
        isinstance(instance, ProcessInstanceKey)
        and isinstance(instance.pid, int)
        and not isinstance(instance.pid, bool)
        and instance.pid > 0
        and isinstance(instance.creation_filetime_100ns, int)
        and not isinstance(instance.creation_filetime_100ns, bool)
        and instance.creation_filetime_100ns > 0
        and isinstance(instance.session_id, int)
        and not isinstance(instance.session_id, bool)
        and instance.session_id >= 0
    )


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def detect_save_prompt_in_windows(
    *,
    monitored_pids: frozenset[int],
    visible_windows: list[tuple[int, str, int, int | None]],
) -> bool:
    """Pure conservative helper-dialog predicate (easy to unit test without Win32).

    Each tuple in *visible_windows* is ``(window_pid, class_name, style, owner_pid)``.
    Returns ``True`` (block force termination) if:
    - Any visible top-level window of a monitored PID is disabled (indicating a modal dialog), OR
    - Any visible standard dialog (``#32770``) has an owner window belonging to a monitored PID
      (even when the dialog itself is owned by a separate helper process!).
    """
    for win_pid, class_name, style, owner_pid in visible_windows:
        if win_pid in monitored_pids and (style & _WS_DISABLED_CONST):
            return True
        if class_name == "#32770" and owner_pid is not None and owner_pid in monitored_pids:
            return True
        if win_pid in monitored_pids and class_name == "#32770" and owner_pid is not None:
            return True
    return False


_WS_DISABLED_CONST = 0x08000000


class WindowActionAdapter(Protocol):
    supports_safe_force_termination: bool

    def is_same_live_instance(self, instance: ProcessInstanceKey) -> bool: ...
    def request_graceful_close(self, instance: ProcessInstanceKey) -> bool: ...
    def has_active_save_prompt(
        self,
        instance: ProcessInstanceKey,
        *,
        related_instances: tuple[ProcessInstanceKey, ...] = (),
    ) -> bool: ...
    def terminate_process(self, instance: ProcessInstanceKey) -> bool: ...


class Win32WindowActionAdapter:
    """Standard-user Win32 window close / modal-dialog check (zero title reading).

    ``supports_safe_force_termination`` is ``False``: automatic force termination fails
    closed until cross-process helper-dialog safety and handle-bound termination are proven.
    """

    supports_safe_force_termination: bool = False

    def _verify_handle_matches_instance(self, handle: int, instance: ProcessInstanceKey) -> bool:
        if sys.platform != "win32" or not _is_valid_instance_key(instance):
            return False
        creation = _FILETIME()
        exit_t = _FILETIME()
        kernel_t = _FILETIME()
        user_t = _FILETIME()
        if not _kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            return False
        if _filetime_to_int(creation) != instance.creation_filetime_100ns:
            return False
        exit_code = wintypes.DWORD(0)
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        if int(exit_code.value) != _STILL_ACTIVE:
            return False
        session_id = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(instance.pid, ctypes.byref(session_id)):
            return False
        return int(session_id.value) == instance.session_id

    def is_same_live_instance(self, instance: ProcessInstanceKey) -> bool:
        """Verify *instance*'s PID still refers to the exact same live process creation/session."""
        if sys.platform != "win32" or not _is_valid_instance_key(instance):
            return False
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, instance.pid)
        if not handle:
            return False
        try:
            return self._verify_handle_matches_instance(handle, instance)
        finally:
            _kernel32.CloseHandle(handle)

    def _enumerate_visible_top_level_windows(
        self,
    ) -> list[tuple[int, int, str, int, int | None]] | None:
        """Return ``(hwnd, pid, class_name, style, owner_pid)`` or ``None`` if enumeration fails."""
        if sys.platform != "win32":
            return None
        items: list[tuple[int, int, str, int, int | None]] = []
        class_buf = ctypes.create_unicode_buffer(64)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not _user32.IsWindowVisible(hwnd):
                return True
            proc_id = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            win_pid = int(proc_id.value)
            style = int(_user32.GetWindowLongW(hwnd, _GWL_STYLE))
            length = int(_user32.GetClassNameW(hwnd, class_buf, 64))
            class_name = class_buf.value if length > 0 else ""
            owner_pid: int | None = None
            owner_hwnd = _user32.GetWindow(hwnd, _GW_OWNER)
            if owner_hwnd:
                owner_proc = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(owner_hwnd, ctypes.byref(owner_proc))
                if int(owner_proc.value) > 0:
                    owner_pid = int(owner_proc.value)
            items.append((int(hwnd), win_pid, class_name, style, owner_pid))
            return True

        cb = _ENUMWINDOWSPROC(_callback)
        if not _user32.EnumWindows(cb, 0):
            return None
        return items

    def request_graceful_close(self, instance: ProcessInstanceKey) -> bool:
        """Post ``WM_CLOSE`` to visible top-level windows of the verified *instance* only."""
        if sys.platform != "win32" or not _is_valid_instance_key(instance):
            return False
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, instance.pid)
        if not handle:
            return False
        try:
            if not self._verify_handle_matches_instance(handle, instance):
                return False
            windows = self._enumerate_visible_top_level_windows()
            if windows is None:
                return False
            sent = False
            for hwnd, win_pid, _cls, _style, _owner_pid in windows:
                if win_pid != instance.pid:
                    continue
                if not self._verify_handle_matches_instance(handle, instance):
                    return sent
                if _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
                    sent = True
            return sent
        finally:
            _kernel32.CloseHandle(handle)

    def has_active_save_prompt(
        self,
        instance: ProcessInstanceKey,
        *,
        related_instances: tuple[ProcessInstanceKey, ...] = (),
    ) -> bool:
        """Conservatively detect modal confirmation dialogs without reading window text.

        Returns ``True`` (refuse force termination) whenever:
        - *instance* is invalid, non-Windows, exited, or replaced (PID reused), OR
        - ``EnumWindows`` fails or raises any exception, OR
        - Any visible top-level window of *instance* or *related_instances* is disabled, OR
        - Any visible ``#32770`` modal dialog (including helper-process-owned dialogs!) has a
          ``GW_OWNER`` window belonging to *instance* or any related PID.
        """
        if sys.platform != "win32" or not _is_valid_instance_key(instance):
            return True
        try:
            if not self.is_same_live_instance(instance):
                return True
            windows = self._enumerate_visible_top_level_windows()
            if windows is None:
                return True
            monitored_pids = {instance.pid}
            for rel in related_instances:
                if _is_valid_instance_key(rel) and self.is_same_live_instance(rel):
                    monitored_pids.add(rel.pid)
            return detect_save_prompt_in_windows(
                monitored_pids=frozenset(monitored_pids),
                visible_windows=[
                    (win_pid, cls, style, owner_pid)
                    for _hwnd, win_pid, cls, style, owner_pid in windows
                ],
            )
        except Exception:
            # Fail safe: uncertainty about save prompts MUST block force termination.
            return True

    def terminate_process(self, instance: ProcessInstanceKey) -> bool:
        """Fail closed: automatic Win32 force termination is disabled.

        Until cross-process helper-dialog safety and race-free instance-bound termination are
        formally verified, this adapter never invokes ``TerminateProcess``.
        """
        _ = instance
        return False
