"""Restrictive current-user Windows ACL helpers.

- Applies NTFS ACLs via standard-user ``icacls`` using explicit SID notation (no localized names).
- Verifies resulting DACLs directly via Win32 security descriptor APIs (``advapi32``
  ``GetNamedSecurityInfoW`` / ``GetSecurityDescriptorControl`` / ``GetSecurityDescriptorDacl`` /
  ``GetAclInformation`` / ``GetAce`` / ``ConvertSidToStringSidW``) — zero dependency on
  localized ``icacls`` display text!

Security scope note:
  NTFS owner-only ACLs restrict access by *other standard users* on the machine. They do
  not protect against the same interactive user account, local Administrators, or SYSTEM.
  POSIX ``chmod`` alone does not enforce Windows NTFS ACLs.
"""

from __future__ import annotations

import csv
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import io
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable

_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")

SE_FILE_OBJECT = 1
DACL_SECURITY_INFORMATION = 0x00000004
SE_DACL_PROTECTED = 0x1000
ACL_SIZE_INFORMATION = 2
ACCESS_ALLOWED_ACE_TYPE = 0x00
INHERITED_ACE = 0x10
FILE_ALL_ACCESS = 0x001F01FF
GENERIC_ALL = 0x10000000


class AclProtectionError(RuntimeError):
    """Raised when restrictive current-user Windows ACLs cannot be applied or verified."""


@dataclass(frozen=True, slots=True)
class AceInfo:
    """Locale-independent representation of one Windows DACL ACE."""

    ace_type: int
    ace_flags: int
    mask: int
    sid: str

    @property
    def is_inherited(self) -> bool:
        return bool(self.ace_flags & INHERITED_ACE)

    @property
    def grants_full_control(self) -> bool:
        return (self.mask & FILE_ALL_ACCESS) == FILE_ALL_ACCESS or (
            self.mask & GENERIC_ALL
        ) == GENERIC_ALL


@dataclass(frozen=True, slots=True)
class DaclSnapshot:
    """Locale-independent Windows DACL snapshot read via Win32 security descriptor APIs."""

    protected: bool
    aces: tuple[AceInfo, ...]


class _ACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", ctypes.c_ushort),
    ]


class _ACCESS_ALLOWED_ACE(ctypes.Structure):
    _fields_ = [
        ("Header", _ACE_HEADER),
        ("Mask", ctypes.c_uint32),
        ("SidStart", ctypes.c_uint32),
    ]


class _ACL_SIZE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("AceCount", wintypes.DWORD),
        ("AclBytesInUse", wintypes.DWORD),
        ("AclBytesFree", wintypes.DWORD),
    ]


def get_current_user_sid() -> str:
    """Resolve the current interactive Windows user's SID via ``whoami /user``."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL resolution requires win32.")
    proc = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        raise AclProtectionError(f"whoami /user failed (exit {proc.returncode}).")
    rows = list(csv.reader(io.StringIO(proc.stdout.strip())))
    if not rows or len(rows[0]) < 2:
        raise AclProtectionError("Could not parse SID from whoami /user output.")
    sid = rows[0][1].strip()
    if not _SID_RE.fullmatch(sid):
        raise AclProtectionError(f"Resolved invalid Windows SID format: {sid!r}.")
    return sid


def _run_icacls(args: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["icacls", *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise AclProtectionError(
            f"icacls failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc


def _strip_extra_explicit_aces(resolved: Path, *, owner_sid: str) -> None:
    """Remove any explicit ACEs belonging to principals other than ``owner_sid`` (locale-independent)."""
    snapshot = read_dacl_snapshot(resolved)
    extra_sids = sorted({ace.sid for ace in snapshot.aces if ace.sid != owner_sid})
    if not extra_sids:
        return
    args = [str(resolved)]
    for extra_sid in extra_sids:
        args.extend(["/remove:g", f"*{extra_sid}"])
        args.extend(["/remove:d", f"*{extra_sid}"])
    _run_icacls(args)


def protect_directory_current_user(directory: Path, *, sid: str | None = None) -> str:
    """Create ``directory`` (if missing) and restrict its NTFS ACL strictly to the current user SID."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL protection requires win32.")
    resolved = directory.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    owner_sid = sid if sid is not None else get_current_user_sid()
    if not _SID_RE.fullmatch(owner_sid):
        raise AclProtectionError(f"Invalid SID: {owner_sid!r}.")
    _run_icacls(
        [
            str(resolved),
            "/inheritance:r",
            "/grant:r",
            f"*{owner_sid}:(OI)(CI)F",
        ]
    )
    _strip_extra_explicit_aces(resolved, owner_sid=owner_sid)
    verify_owner_only_acl(resolved, expected_sid=owner_sid)
    return owner_sid


def protect_file_current_user(file_path: Path, *, sid: str | None = None) -> str:
    """Restrict an existing file's NTFS ACL strictly to the current user SID only."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL protection requires win32.")
    resolved = file_path.resolve()
    if not resolved.exists():
        raise AclProtectionError(f"Cannot apply ACL to missing file: {resolved}")
    owner_sid = sid if sid is not None else get_current_user_sid()
    if not _SID_RE.fullmatch(owner_sid):
        raise AclProtectionError(f"Invalid SID: {owner_sid!r}.")
    _run_icacls(
        [
            str(resolved),
            "/inheritance:r",
            "/grant:r",
            f"*{owner_sid}:F",
        ]
    )
    _strip_extra_explicit_aces(resolved, owner_sid=owner_sid)
    verify_owner_only_acl(resolved, expected_sid=owner_sid)
    return owner_sid


def read_dacl_snapshot(path: Path) -> DaclSnapshot:
    """Read a locale-independent DACL snapshot using Win32 security descriptor APIs."""
    if sys.platform != "win32":
        raise AclProtectionError("Win32 security descriptor inspection requires win32.")

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    get_named_sec_info = advapi32.GetNamedSecurityInfoW
    get_named_sec_info.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    get_named_sec_info.restype = wintypes.DWORD

    get_sd_control = advapi32.GetSecurityDescriptorControl
    get_sd_control.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_sd_control.restype = wintypes.BOOL

    get_acl_info = advapi32.GetAclInformation
    get_acl_info.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_int,
    ]
    get_acl_info.restype = wintypes.BOOL

    get_ace = advapi32.GetAce
    get_ace.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    get_ace.restype = wintypes.BOOL

    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    convert_sid.restype = wintypes.BOOL

    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    p_dacl = ctypes.c_void_p()
    p_sd = ctypes.c_void_p()
    status = get_named_sec_info(
        str(path.resolve()),
        SE_FILE_OBJECT,
        DACL_SECURITY_INFORMATION,
        None,
        None,
        ctypes.byref(p_dacl),
        None,
        ctypes.byref(p_sd),
    )
    if status != 0:
        raise AclProtectionError(
            f"GetNamedSecurityInfoW failed for {path} with Win32 error {status}."
        )

    try:
        control = wintypes.WORD(0)
        revision = wintypes.DWORD(0)
        if not get_sd_control(p_sd, ctypes.byref(control), ctypes.byref(revision)):
            raise AclProtectionError(
                f"GetSecurityDescriptorControl failed for {path} (error {ctypes.get_last_error()})."
            )
        is_protected = bool(control.value & SE_DACL_PROTECTED)

        if not p_dacl.value:
            # A NULL DACL grants full access to everyone — fail closed immediately.
            return DaclSnapshot(protected=is_protected, aces=())

        size_info = _ACL_SIZE_INFORMATION()
        if not get_acl_info(
            p_dacl,
            ctypes.byref(size_info),
            ctypes.sizeof(size_info),
            ACL_SIZE_INFORMATION,
        ):
            raise AclProtectionError(
                f"GetAclInformation failed for {path} (error {ctypes.get_last_error()})."
            )

        aces: list[AceInfo] = []
        for idx in range(int(size_info.AceCount)):
            p_ace = ctypes.c_void_p()
            if not get_ace(p_dacl, idx, ctypes.byref(p_ace)):
                raise AclProtectionError(
                    f"GetAce({idx}) failed for {path} (error {ctypes.get_last_error()})."
                )
            ace_struct = ctypes.cast(p_ace, ctypes.POINTER(_ACCESS_ALLOWED_ACE)).contents
            p_sid = ctypes.c_void_p(p_ace.value + _ACCESS_ALLOWED_ACE.SidStart.offset)
            sid_buf = wintypes.LPWSTR()
            if not convert_sid(p_sid, ctypes.byref(sid_buf)):
                raise AclProtectionError(
                    f"ConvertSidToStringSidW failed for ACE {idx} on {path} (error {ctypes.get_last_error()})."
                )
            try:
                sid_str = sid_buf.value or ""
            finally:
                local_free(ctypes.cast(sid_buf, ctypes.c_void_p))
            aces.append(
                AceInfo(
                    ace_type=int(ace_struct.Header.AceType),
                    ace_flags=int(ace_struct.Header.AceFlags),
                    mask=int(ace_struct.Mask),
                    sid=sid_str,
                )
            )
        return DaclSnapshot(protected=is_protected, aces=tuple(aces))
    finally:
        if p_sd.value:
            local_free(p_sd)


def verify_owner_only_acl(
    path: Path,
    *,
    expected_sid: str,
    inspector: Callable[[Path], DaclSnapshot] | None = None,
) -> None:
    """Verify via Win32 DACL inspection that only ``expected_sid`` holds explicit full-control ACEs."""
    if not _SID_RE.fullmatch(expected_sid):
        raise AclProtectionError(f"Invalid expected SID format: {expected_sid!r}.")
    snapshot = inspector(path) if inspector is not None else read_dacl_snapshot(path)

    if not snapshot.protected:
        raise AclProtectionError(
            f"DACL on {path} does not have SE_DACL_PROTECTED set (inheritance is enabled)."
        )
    if not snapshot.aces:
        raise AclProtectionError(
            f"DACL on {path} is empty or NULL (fail closed)."
        )

    saw_owner_full_control = False
    for ace in snapshot.aces:
        if ace.is_inherited:
            raise AclProtectionError(
                f"Inherited ACE detected on {path} for SID {ace.sid!r}; expected explicit owner-only ACEs."
            )
        if ace.ace_type != ACCESS_ALLOWED_ACE_TYPE:
            raise AclProtectionError(
                f"Unexpected ACE type {ace.ace_type} on {path} for SID {ace.sid!r}."
            )
        if ace.sid != expected_sid:
            raise AclProtectionError(
                f"Unexpected principal SID {ace.sid!r} present on {path}; expected only {expected_sid!r}."
            )
        if ace.grants_full_control:
            saw_owner_full_control = True

    if not saw_owner_full_control:
        raise AclProtectionError(
            f"Expected explicit full-control ACE for SID {expected_sid!r} is missing on {path}."
        )
