"""Canonical Windows executable path validation and symlink/junction resolution (Slice L)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import sys
from typing import Callable

if sys.platform == "win32":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_NORMAL = 0x00000080
    _VOLUME_NAME_DOS = 0x0

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

_SUPPORTED_EXTENSIONS = frozenset({".exe"})
_FORBIDDEN_CHARS = frozenset({"*", "?", "<", ">", "|", "\x00"})


class ExecutablePathError(ValueError):
    """Typed error raised when an executable path cannot be safely canonicalized."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class CanonicalPathResult:
    canonical_path: str
    executable_name: str
    original_path: str


PathResolver = Callable[[str], str]


def is_unc_path(raw_path: str) -> bool:
    """Return True if *raw_path* uses Windows UNC or extended-length UNC notation."""
    text = raw_path.strip()
    if text.startswith("\\\\?\\UNC\\") or text.startswith("\\\\.\\UNC\\"):
        return True
    if text.startswith("\\\\") and not text.startswith("\\\\?\\") and not text.startswith("\\\\.\\"):
        return True
    if text.startswith("//"):
        return True
    return False


def _strip_extended_drive_prefix(path_str: str) -> str:
    if path_str.startswith("\\\\?\\") and not path_str.startswith("\\\\?\\UNC\\"):
        inner = path_str[4:]
        if len(inner) >= 3 and inner[1] == ":" and inner[2] in ("\\", "/"):
            return inner
    return path_str


def resolve_final_path_win32(path_str: str) -> str:
    """Resolve symlinks, junctions, and 8.3 names via Win32 ``GetFinalPathNameByHandleW``."""
    if sys.platform != "win32":
        return os.path.realpath(path_str)
    handle = _kernel32.CreateFileW(
        path_str,
        0,  # metadata only; no read/execute permission needed to resolve final path
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or not handle:
        err = ctypes.get_last_error()
        if err in (2, 3):
            raise ExecutablePathError("PATH_NOT_FOUND", "Executable path does not exist.")
        if err in (5, 32):
            raise ExecutablePathError("ACCESS_DENIED", f"Cannot access executable path (Win32 {err}).")
        raise ExecutablePathError("PATH_INACCESSIBLE", f"Cannot open executable path (Win32 {err}).")
    try:
        buf_len = 512
        for _ in range(4):
            buf = ctypes.create_unicode_buffer(buf_len)
            needed = int(_kernel32.GetFinalPathNameByHandleW(handle, buf, buf_len, _VOLUME_NAME_DOS))
            if needed == 0:
                err = ctypes.get_last_error()
                raise ExecutablePathError(
                    "CANONICALIZE_FAILED",
                    f"GetFinalPathNameByHandleW failed (Win32 {err}).",
                )
            if needed < buf_len:
                return _strip_extended_drive_prefix(buf.value)
            buf_len = needed + 1
        raise ExecutablePathError("CANONICALIZE_FAILED", "Resolved executable path exceeds buffer limit.")
    finally:
        _kernel32.CloseHandle(handle)


def normalize_canonical_key(path_str: str) -> str:
    """Normalize an already-resolved path into a case-folded Windows comparison key."""
    cleaned = _strip_extended_drive_prefix(path_str.strip())
    return os.path.normcase(os.path.normpath(cleaned))


def canonicalize_executable_path(
    raw_path: str,
    *,
    allow_unc: bool = False,
    path_resolver: PathResolver | None = None,
    require_exists: bool = True,
) -> CanonicalPathResult:
    """Strictly validate and canonicalize a Windows executable path."""
    if not isinstance(raw_path, str):
        raise ExecutablePathError("INVALID_PATH", "Executable path must be a string.")
    cleaned = raw_path.strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        raise ExecutablePathError("INVALID_PATH", "Executable path must not be empty.")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ExecutablePathError("INVALID_PATH", "Executable path contains control characters.")

    if is_unc_path(cleaned) and not allow_unc:
        raise ExecutablePathError("UNC_NOT_ALLOWED", "UNC network executable paths are not supported.")

    # Reject relative paths (must have drive root or allowed UNC prefix).
    if not is_unc_path(cleaned):
        stripped = _strip_extended_drive_prefix(cleaned)
        if any(ch in _FORBIDDEN_CHARS for ch in stripped):
            raise ExecutablePathError("INVALID_PATH", "Executable path contains invalid characters.")
        if not (len(stripped) >= 3 and stripped[0].isalpha() and stripped[1] == ":" and stripped[2] in ("\\", "/")):
            raise ExecutablePathError("RELATIVE_PATH", "Executable path must be absolute.")
        cleaned = stripped
    else:
        if any(ch in _FORBIDDEN_CHARS for ch in cleaned.replace("\\\\?\\UNC\\", "", 1)):
            raise ExecutablePathError("INVALID_PATH", "Executable path contains invalid characters.")

    if require_exists:
        try:
            st = os.stat(cleaned)
        except FileNotFoundError as exc:
            raise ExecutablePathError("PATH_NOT_FOUND", "Executable path does not exist.") from exc
        except PermissionError as exc:
            raise ExecutablePathError("ACCESS_DENIED", "Executable path is not accessible.") from exc
        except OSError as exc:
            raise ExecutablePathError("PATH_INACCESSIBLE", f"Executable path error ({type(exc).__name__}).") from exc
        if stat.S_ISDIR(st.st_mode):
            raise ExecutablePathError("IS_DIRECTORY", "Selected path is a directory, not an executable file.")
        if not stat.S_ISREG(st.st_mode):
            raise ExecutablePathError("NOT_REGULAR_FILE", "Selected path is not a regular file.")

    resolver = path_resolver if path_resolver is not None else resolve_final_path_win32
    resolved = resolver(cleaned)
    resolved = _strip_extended_drive_prefix(resolved)
    if is_unc_path(resolved) and not allow_unc:
        raise ExecutablePathError(
            "UNC_NOT_ALLOWED",
            "Resolved target points to a UNC network path, which is not supported.",
        )

    canonical = normalize_canonical_key(resolved)
    ext = os.path.splitext(canonical)[1].lower()
    if ext not in _SUPPORTED_EXTENSIONS:
        raise ExecutablePathError(
            "UNSUPPORTED_EXTENSION",
            f"Unsupported executable extension {ext!r}; only .exe is supported.",
        )
    exe_name = os.path.basename(canonical)
    if not exe_name or exe_name in (".", ".."):
        raise ExecutablePathError("INVALID_PATH", "Canonical path does not name a valid executable.")

    return CanonicalPathResult(
        canonical_path=canonical,
        executable_name=exe_name,
        original_path=cleaned,
    )
