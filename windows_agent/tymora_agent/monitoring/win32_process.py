"""Standard-user Win32 process enumeration and kernel exit-wait helpers (Slice M).

Detection strategy:
- Toolhelp snapshot (``CreateToolhelp32Snapshot``) + ``OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)``
  for initial scan and low-frequency periodic reconciliation (zero elevation, zero new deps).
- Kernel ``WaitForMultipleObjects`` on ``SYNCHRONIZE`` handles for zero-CPU process exit
  notifications on already-matched target processes (up to 63 handles per wait group).
- Never reads window titles, command lines, URLs, environment blocks, or process memory.
"""

from __future__ import annotations

import ctypes
import os
import sys

from tymora_agent.monitoring.models import RawProcessInfo

if sys.platform == "win32":
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x00000002
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SYNCHRONIZE = 0x00100000
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _MAX_WAIT_OBJECTS = 64
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _WAIT_FAILED = 0xFFFFFFFF

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    _kernel32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


def current_interactive_session_id() -> int:
    """Return the current process's Windows session ID (0 on non-Windows)."""
    if sys.platform != "win32":
        return 0
    sid = wintypes.DWORD(0)
    if not _kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        err = ctypes.get_last_error()
        raise OSError(f"ProcessIdToSessionId failed (Win32 {err}).")
    return int(sid.value)


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def query_process_info_win32(pid: int, *, parent_pid: int | None = None) -> RawProcessInfo:
    """Query minimal metadata for one PID using ``PROCESS_QUERY_LIMITED_INFORMATION``."""
    if sys.platform != "win32":
        return RawProcessInfo(
            pid=pid,
            parent_pid=parent_pid,
            creation_filetime_100ns=None,
            executable_path=None,
            session_id=None,
            accessible=False,
        )
    if pid <= 0:
        return RawProcessInfo(
            pid=pid,
            parent_pid=parent_pid,
            creation_filetime_100ns=None,
            executable_path=None,
            session_id=None,
            accessible=False,
        )

    session_id: int | None = None
    sid = wintypes.DWORD(0)
    if _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
        session_id = int(sid.value)

    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return RawProcessInfo(
            pid=pid,
            parent_pid=parent_pid,
            creation_filetime_100ns=None,
            executable_path=None,
            session_id=session_id,
            accessible=False,
        )
    try:
        ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        creation_ft: int | None = None
        if _kernel32.GetProcessTimes(
            handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)
        ):
            creation_ft = _filetime_to_int(ct)

        exe_path: str | None = None
        buf_len = wintypes.DWORD(1024)
        for _ in range(3):
            buf = ctypes.create_unicode_buffer(buf_len.value)
            size_var = wintypes.DWORD(buf_len.value)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size_var)):
                exe_path = buf.value
                break
            err = ctypes.get_last_error()
            if err != 122:  # ERROR_INSUFFICIENT_BUFFER
                break
            buf_len = wintypes.DWORD(buf_len.value * 2)

        return RawProcessInfo(
            pid=pid,
            parent_pid=parent_pid,
            creation_filetime_100ns=creation_ft,
            executable_path=exe_path,
            session_id=session_id,
            accessible=exe_path is not None and creation_ft is not None,
        )
    finally:
        _kernel32.CloseHandle(handle)


def enumerate_processes_win32(*, only_session_id: int | None = None) -> list[RawProcessInfo]:
    """Enumerate running processes via Toolhelp snapshot (least-privilege, privacy-minimal).

    When ``only_session_id`` is provided, skips calling ``OpenProcess`` on other sessions
    to minimize unnecessary cross-session inspection.
    """
    if sys.platform != "win32":
        return []
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == _INVALID_HANDLE_VALUE or not snap:
        err = ctypes.get_last_error()
        raise OSError(f"CreateToolhelp32Snapshot failed (Win32 {err}).")
    results: list[RawProcessInfo] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            ppid = int(entry.th32ParentProcessID)
            if pid > 0:
                if only_session_id is not None:
                    sid = wintypes.DWORD(0)
                    if _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
                        if int(sid.value) != only_session_id:
                            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
                            continue
                results.append(query_process_info_win32(pid, parent_pid=ppid))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
        return results
    finally:
        _kernel32.CloseHandle(snap)


def open_process_sync_handle(pid: int) -> int | None:
    """Open a ``SYNCHRONIZE`` wait handle for one matched target process exit notification."""
    if sys.platform != "win32" or pid <= 0:
        return None
    handle = _kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    return int(handle) if handle else None


class KernelWaitError(OSError):
    """Raised when Win32 ``WaitForMultipleObjects`` fails (distinct from timeout)."""

    def __init__(self, message: str, *, win32_error: int | None = None) -> None:
        super().__init__(message)
        self.win32_error = win32_error


def wait_for_any_process_exit(handles: list[int], *, timeout_ms: int) -> int | None:
    """Block on up to 64 Win32 handles via ``WaitForMultipleObjects``.

    Returns the signaled handle index, or ``None`` strictly on ``WAIT_TIMEOUT``.
    Raises ``KernelWaitError`` on ``WAIT_FAILED`` or unexpected wait return codes.
    """
    if sys.platform != "win32" or not handles:
        return None
    count = min(len(handles), _MAX_WAIT_OBJECTS)
    arr_type = wintypes.HANDLE * count
    arr = arr_type(*handles[:count])
    res = int(_kernel32.WaitForMultipleObjects(count, arr, False, max(0, int(timeout_ms))))
    if res == _WAIT_TIMEOUT:
        return None
    if res == _WAIT_FAILED:
        err = ctypes.get_last_error()
        raise KernelWaitError(
            f"WaitForMultipleObjects failed (Win32 {err}).",
            win32_error=err,
        )
    if _WAIT_OBJECT_0 <= res < _WAIT_OBJECT_0 + count:
        return res - _WAIT_OBJECT_0
    err = ctypes.get_last_error()
    raise KernelWaitError(
        f"WaitForMultipleObjects returned unexpected status 0x{res & 0xFFFFFFFF:08X}.",
        win32_error=err,
    )


def close_handle_safe(handle: int | None) -> None:
    if sys.platform == "win32" and handle:
        _kernel32.CloseHandle(handle)


class Win32ProcessInspector:
    """Default standard-user Win32 process inspector."""

    def snapshot_processes(self, *, session_id: int) -> list[RawProcessInfo]:
        return enumerate_processes_win32(only_session_id=session_id)

    def current_session_id(self) -> int:
        return current_interactive_session_id()
