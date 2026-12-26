"""Windows current-user DPAPI wrapper via ``ctypes`` (no third-party dependencies).

Scope & safety:
- Uses current-user scope ONLY (never sets ``CRYPTPROTECT_LOCAL_MACHINE``).
- Always sets ``CRYPTPROTECT_UI_FORBIDDEN`` so background execution never blocks on UI.
- Validates input and output byte lengths and checks Win32 return codes.
- Always releases DPAPI-allocated output buffers via ``kernel32.LocalFree``.

Memory-zeroization limitation (Python runtime):
  Python ``bytes`` objects are immutable and may be copied or retained by the interpreter,
  allocator, or garbage collector before reclamation. While transient mutable ``bytearray``
  buffers can be wiped, Python cannot guarantee cryptographically reliable zeroization of
  immutable ``bytes`` objects in process memory. Keep plaintext credential lifetime as brief
  as possible and avoid copying, stringifying, logging, or caching secret bytes.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Protocol

CRYPTPROTECT_UI_FORBIDDEN = 0x1
CRYPTPROTECT_LOCAL_MACHINE = 0x4  # Explicitly NEVER used.
MAX_DPAPI_DATA_BYTES = 64 * 1024  # 64 KiB strict upper bound for credential blobs.


class DpapiError(RuntimeError):
    """Base error for DPAPI failures."""


class DpapiUnavailableError(DpapiError):
    """Raised when Windows DPAPI is unavailable on the current platform."""


class DpapiOperationError(DpapiError):
    """Raised when CryptProtectData or CryptUnprotectData fails or returns invalid output."""


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.c_void_p),
    ]


class DpapiApi(Protocol):
    """Injectable DPAPI surface for deterministic unit testing."""

    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        ...

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        ...


class _CtypesWin32DpapiApi:
    """Real Win32 crypt32/kernel32 DPAPI implementation with explicit 64-bit pointer types."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise DpapiUnavailableError("Windows DPAPI requires win32.")
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        crypt_protect = crypt32.CryptProtectData
        crypt_protect.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt_protect.restype = wintypes.BOOL

        crypt_unprotect = crypt32.CryptUnprotectData
        crypt_unprotect.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt_unprotect.restype = wintypes.BOOL

        local_free = kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p

        self._crypt_protect = crypt_protect
        self._crypt_unprotect = crypt_unprotect
        self._local_free = local_free

    def _free_blob_buffer(self, ptr: int | None) -> None:
        if ptr:
            self._local_free(ctypes.c_void_p(ptr))

    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
        in_blob = _DATA_BLOB(len(plaintext), ctypes.cast(in_buf, ctypes.c_void_p))
        out_blob = _DATA_BLOB()

        ok = self._crypt_protect(
            ctypes.byref(in_blob),
            description,
            None,
            None,
            None,
            flags,
            ctypes.byref(out_blob),
        )
        if not ok:
            err = ctypes.get_last_error()
            if out_blob.pbData:
                self._free_blob_buffer(out_blob.pbData)
            raise DpapiOperationError(f"CryptProtectData failed with Win32 error {err}.")
        try:
            out_len = int(out_blob.cbData)
            if not out_blob.pbData or out_len <= 0 or out_len > MAX_DPAPI_DATA_BYTES:
                raise DpapiOperationError(
                    f"CryptProtectData returned invalid output buffer size: {out_len}."
                )
            return ctypes.string_at(out_blob.pbData, out_len)
        finally:
            self._free_blob_buffer(out_blob.pbData)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
        in_blob = _DATA_BLOB(len(ciphertext), ctypes.cast(in_buf, ctypes.c_void_p))
        out_blob = _DATA_BLOB()
        desc_ptr = wintypes.LPWSTR()

        ok = self._crypt_unprotect(
            ctypes.byref(in_blob),
            ctypes.byref(desc_ptr),
            None,
            None,
            None,
            flags,
            ctypes.byref(out_blob),
        )
        try:
            if not ok:
                err = ctypes.get_last_error()
                raise DpapiOperationError(f"CryptUnprotectData failed with Win32 error {err}.")
            out_len = int(out_blob.cbData)
            if not out_blob.pbData or out_len <= 0 or out_len > MAX_DPAPI_DATA_BYTES:
                raise DpapiOperationError(
                    f"CryptUnprotectData returned invalid output buffer size: {out_len}."
                )
            return ctypes.string_at(out_blob.pbData, out_len)
        finally:
            if desc_ptr.value:
                self._free_blob_buffer(ctypes.cast(desc_ptr, ctypes.c_void_p).value)
            self._free_blob_buffer(out_blob.pbData)


class DpapiProtector:
    """High-level current-user DPAPI protector enforcing UI-forbidden and size bounds."""

    def __init__(
        self,
        *,
        api: DpapiApi | None = None,
        description: str = "Tymora Device Credential",
    ) -> None:
        self._api = api
        self._description = description

    def _get_api(self) -> DpapiApi:
        if self._api is None:
            self._api = _CtypesWin32DpapiApi()
        return self._api

    def protect(self, plaintext: bytes) -> bytes:
        if not isinstance(plaintext, (bytes, bytearray)):
            raise DpapiOperationError("DPAPI plaintext must be bytes.")
        raw = bytes(plaintext)
        if not (1 <= len(raw) <= MAX_DPAPI_DATA_BYTES):
            raise DpapiOperationError(
                f"DPAPI plaintext length {len(raw)} out of bounds (1..{MAX_DPAPI_DATA_BYTES})."
            )
        # Current-user scope only; explicitly forbid UI and never set CRYPTPROTECT_LOCAL_MACHINE.
        flags = CRYPTPROTECT_UI_FORBIDDEN
        assert not (flags & CRYPTPROTECT_LOCAL_MACHINE)
        protected = self._get_api().protect(raw, flags=flags, description=self._description)
        if not isinstance(protected, (bytes, bytearray)) or not (1 <= len(protected) <= MAX_DPAPI_DATA_BYTES):
            raise DpapiOperationError("DPAPI protect returned invalid output data.")
        return bytes(protected)

    def unprotect(self, ciphertext: bytes) -> bytes:
        if not isinstance(ciphertext, (bytes, bytearray)):
            raise DpapiOperationError("DPAPI ciphertext must be bytes.")
        raw = bytes(ciphertext)
        if not (1 <= len(raw) <= MAX_DPAPI_DATA_BYTES):
            raise DpapiOperationError(
                f"DPAPI ciphertext length {len(raw)} out of bounds (1..{MAX_DPAPI_DATA_BYTES})."
            )
        flags = CRYPTPROTECT_UI_FORBIDDEN
        assert not (flags & CRYPTPROTECT_LOCAL_MACHINE)
        plaintext = self._get_api().unprotect(raw, flags=flags)
        if not isinstance(plaintext, (bytes, bytearray)) or not (1 <= len(plaintext) <= MAX_DPAPI_DATA_BYTES):
            raise DpapiOperationError("DPAPI unprotect returned invalid output data.")
        return bytes(plaintext)
