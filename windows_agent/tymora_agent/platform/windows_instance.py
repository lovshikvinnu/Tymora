"""Windows current-session named mutex single-instance guard (standard-user safe)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Protocol

ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5


class SingleInstanceError(RuntimeError):
    """Base error for single-instance guard failures."""


class AlreadyRunningError(SingleInstanceError):
    """Raised when another instance already owns the session mutex."""


class MutexUnavailableError(SingleInstanceError):
    """Raised when the single-instance guarantee cannot be established (fail closed)."""


class MutexCleanupError(SingleInstanceError):
    """Raised when releasing or closing the owned Win32 mutex handle fails."""


class Win32MutexApi(Protocol):
    """Injectable Win32 mutex surface for deterministic unit testing."""

    def create_mutex(self, name: str) -> tuple[int, int]:
        """Return ``(handle, last_error)`` from CreateMutexW."""
        ...

    def release_mutex(self, handle: int) -> bool:
        """Release mutex ownership; return True on success."""
        ...

    def close_handle(self, handle: int) -> bool:
        """Close the Win32 kernel handle; return True on success."""
        ...


class _CtypesWin32MutexApi:
    """Real Win32 kernel32 implementation with explicit 64-bit-safe arg/return types."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise MutexUnavailableError(
                "WindowsNamedMutexGuard requires Windows (win32); refusing to skip single-instance lock."
            )
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        create_mutex_w = kernel32.CreateMutexW
        create_mutex_w.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        create_mutex_w.restype = wintypes.HANDLE

        release_mutex = kernel32.ReleaseMutex
        release_mutex.argtypes = [wintypes.HANDLE]
        release_mutex.restype = wintypes.BOOL

        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        self._create_mutex_w = create_mutex_w
        self._release_mutex = release_mutex
        self._close_handle = close_handle

    def create_mutex(self, name: str) -> tuple[int, int]:
        ctypes.set_last_error(0)
        handle = self._create_mutex_w(None, True, name)
        err = ctypes.get_last_error()
        return int(handle or 0), int(err)

    def release_mutex(self, handle: int) -> bool:
        return bool(self._release_mutex(wintypes.HANDLE(handle)))

    def close_handle(self, handle: int) -> bool:
        return bool(self._close_handle(wintypes.HANDLE(handle)))


class WindowsNamedMutexGuard:
    """Acquires and owns a per-user-session Windows named mutex (fails closed on errors)."""

    def __init__(self, mutex_name: str, *, api: Win32MutexApi | None = None) -> None:
        if not mutex_name or not mutex_name.startswith("Local\\"):
            raise MutexUnavailableError("Mutex name must start with 'Local\\' for user-session isolation.")
        self._mutex_name = mutex_name
        self._api = api
        self._handle: int | None = None
        self._owned = False

    @property
    def is_owned(self) -> bool:
        return self._owned

    @property
    def mutex_name(self) -> str:
        return self._mutex_name

    def acquire(self) -> None:
        """Acquire exclusive ownership of the session mutex; fail closed on any error."""
        if self._owned:
            return
        api = self._api if self._api is not None else _CtypesWin32MutexApi()
        try:
            handle, last_error = api.create_mutex(self._mutex_name)
        except OSError as exc:
            raise MutexUnavailableError(f"Failed to invoke CreateMutexW: {exc}") from exc

        if handle == 0:
            raise MutexUnavailableError(
                f"CreateMutexW failed with Win32 error {last_error}; failing closed."
            )

        if last_error == ERROR_ALREADY_EXISTS:
            # Close the duplicate handle immediately; do NOT call ReleaseMutex on someone else's mutex.
            api.close_handle(handle)
            raise AlreadyRunningError(
                f"Another Tymora agent instance already holds mutex {self._mutex_name!r}."
            )

        self._api = api
        self._handle = handle
        self._owned = True

    def release(self) -> None:
        """Idempotently release mutex ownership and close the handle; raise on Win32 failure."""
        handle = self._handle
        api = self._api
        if handle is None or api is None:
            return
        # Clear state first so repeated calls never double-close or touch another owner's mutex.
        self._handle = None
        was_owned = self._owned
        self._owned = False

        failures: list[str] = []
        if was_owned:
            try:
                released = api.release_mutex(handle)
            except OSError as exc:
                failures.append(f"ReleaseMutex raised {type(exc).__name__}")
            else:
                if not released:
                    failures.append("ReleaseMutex returned false")
        try:
            closed = api.close_handle(handle)
        except OSError as exc:
            failures.append(f"CloseHandle raised {type(exc).__name__}")
        else:
            if not closed:
                failures.append("CloseHandle returned false")

        if failures:
            raise MutexCleanupError(
                f"Failed to clean up session mutex {self._mutex_name!r}: {'; '.join(failures)}."
            )

    def __enter__(self) -> WindowsNamedMutexGuard:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
