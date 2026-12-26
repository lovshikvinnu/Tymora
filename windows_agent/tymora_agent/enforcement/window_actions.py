"""Privacy-safe Win32 graceful close & save-prompt detection helpers (Slice O).

NEVER reads, stores, or logs window titles or window content.
Save-prompt detection inspects only window class (standard dialog ``#32770``) and
ownership/enabled state conservatively, failing safe (True = refuse force-kill).
"""

from __future__ import annotations

import ctypes
import sys
from typing import Protocol

if sys.platform == "win32":
    from ctypes import wintypes

    _WM_CLOSE = 0x0010
    _PROCESS_TERMINATE = 0x0001
    _WS_DISABLED = 0x08000000
    _GWL_STYLE = -16
    _GW_OWNER = 4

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
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


class WindowActionAdapter(Protocol):
    def request_graceful_close(self, pid: int) -> bool: ...
    def has_active_save_prompt(self, pid: int) -> bool: ...
    def terminate_process(self, pid: int) -> bool: ...


class Win32WindowActionAdapter:
    """Standard-user Win32 window close / modal-dialog check (zero title reading)."""

    def _top_level_hwnds_for_pid(self, pid: int) -> list[int]:
        if sys.platform != "win32" or pid <= 0:
            return []
        hwnds: list[int] = []

        def _callback(hwnd: int, _lparam: int) -> bool:
            proc_id = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if int(proc_id.value) == pid and _user32.IsWindowVisible(hwnd):
                hwnds.append(int(hwnd))
            return True

        cb = _ENUMWINDOWSPROC(_callback)
        _user32.EnumWindows(cb, 0)
        return hwnds

    def request_graceful_close(self, pid: int) -> bool:
        """Post ``WM_CLOSE`` to visible top-level windows owned by *pid* (no titles read)."""
        if sys.platform != "win32" or pid <= 0:
            return False
        sent = False
        for hwnd in self._top_level_hwnds_for_pid(pid):
            if _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
                sent = True
        return sent

    def has_active_save_prompt(self, pid: int) -> bool:
        """Conservatively detect modal confirmation dialogs without reading window text.

        Returns True (refuse force-kill) if:
        - A visible standard dialog (``#32770``) owned by *pid* is open, OR
        - Any visible top-level window of *pid* is disabled (indicating a modal dialog), OR
        - Running on non-Windows where modal state cannot be inspected.
        """
        if sys.platform != "win32" or pid <= 0:
            return True
        try:
            class_buf = ctypes.create_unicode_buffer(64)
            for hwnd in self._top_level_hwnds_for_pid(pid):
                style = int(_user32.GetWindowLongW(hwnd, _GWL_STYLE))
                if style & _WS_DISABLED:
                    return True
                length = int(_user32.GetClassNameW(hwnd, class_buf, 64))
                if length > 0 and class_buf.value == "#32770":
                    owner = _user32.GetWindow(hwnd, _GW_OWNER)
                    if owner:
                        return True
            return False
        except Exception:
            # Fail safe: uncertainty about save prompts MUST block force termination.
            return True

    def terminate_process(self, pid: int) -> bool:
        """Best-effort ``TerminateProcess`` used ONLY when explicitly opted in & no save prompt."""
        if sys.platform != "win32" or pid <= 0:
            return False
        handle = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(_kernel32.TerminateProcess(handle, 1))
        finally:
            _kernel32.CloseHandle(handle)
