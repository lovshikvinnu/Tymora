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
ACCESS_DENIED_ACE_TYPE = 0x01
SUPPORTED_ACE_TYPES = frozenset({ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE})
INHERITED_ACE = 0x10
FILE_ALL_ACCESS = 0x001F01FF
GENERIC_ALL = 0x10000000
_ACE_HEADER_SIZE = 4
_ACE_MASK_OFFSET = 4
_ACE_SID_OFFSET = 8
_MIN_SID_HEADER_SIZE = 8  # Revision(1) + SubAuthorityCount(1) + IdentifierAuthority(6)
_SID_SUB_AUTH_SIZE = 4
_SID_MAX_SUB_AUTHORITIES = 15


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


class _ACCESS_DENIED_ACE(ctypes.Structure):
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


def _sid_bytes_to_string(sid_bytes: bytes) -> str:
    """Validate and format a raw binary Windows SID into canonical ``S-1-...`` notation."""
    if len(sid_bytes) < _MIN_SID_HEADER_SIZE:
        raise AclProtectionError(
            f"Malformed SID data: length {len(sid_bytes)} is smaller than minimum {_MIN_SID_HEADER_SIZE} bytes."
        )
    revision = sid_bytes[0]
    sub_auth_count = sid_bytes[1]
    if revision != 1:
        raise AclProtectionError(f"Malformed SID data: unsupported revision {revision}.")
    if sub_auth_count > _SID_MAX_SUB_AUTHORITIES:
        raise AclProtectionError(
            f"Malformed SID data: sub-authority count {sub_auth_count} exceeds maximum {_SID_MAX_SUB_AUTHORITIES}."
        )
    expected_len = _MIN_SID_HEADER_SIZE + sub_auth_count * _SID_SUB_AUTH_SIZE
    if len(sid_bytes) != expected_len:
        raise AclProtectionError(
            f"Malformed SID data: expected {expected_len} bytes for {sub_auth_count} sub-authorities, "
            f"got {len(sid_bytes)}."
        )
    identifier_authority = int.from_bytes(sid_bytes[2:8], byteorder="big")
    parts = [f"S-{revision}-{identifier_authority}"]
    for i in range(sub_auth_count):
        offset = _MIN_SID_HEADER_SIZE + i * _SID_SUB_AUTH_SIZE
        sub_auth = int.from_bytes(sid_bytes[offset : offset + _SID_SUB_AUTH_SIZE], byteorder="little")
        parts.append(str(sub_auth))
    sid_str = "-".join(parts)
    if not _SID_RE.fullmatch(sid_str):
        raise AclProtectionError(f"Malformed SID string produced: {sid_str!r}.")
    return sid_str


def parse_raw_ace(
    raw_ace: bytes,
    *,
    sid_converter: Callable[[bytes], str] | None = None,
) -> AceInfo:
    """Header-first, bounds-checked parser for supported Windows ACE layouts only.

    Reads ``ACE_HEADER`` first, checks ``AceType`` before interpreting any body fields,
    validates that the mask and complete binary SID fit inside ``AceSize``, and fails
    closed with ``AclProtectionError`` on unsupported ACE types or truncated/malformed data.
    """
    if len(raw_ace) < _ACE_HEADER_SIZE:
        raise AclProtectionError(
            f"Truncated ACE header: got {len(raw_ace)} bytes, need at least {_ACE_HEADER_SIZE}."
        )
    ace_type = raw_ace[0]
    ace_flags = raw_ace[1]
    ace_size = int.from_bytes(raw_ace[2:4], byteorder="little")

    if ace_size < _ACE_HEADER_SIZE:
        raise AclProtectionError(
            f"Invalid ACE size {ace_size}: smaller than ACE header ({_ACE_HEADER_SIZE} bytes)."
        )
    if ace_size > len(raw_ace):
        raise AclProtectionError(
            f"Truncated ACE buffer: reported AceSize={ace_size} exceeds available {len(raw_ace)} bytes."
        )
    if ace_type not in SUPPORTED_ACE_TYPES:
        raise AclProtectionError(
            f"Unsupported Windows ACE type {ace_type}; failing closed without parsing layout."
        )

    # Use explicit per-type layout validation (both ACCESS_ALLOWED and ACCESS_DENIED
    # carry a 4-byte Mask at offset 4 followed by a binary SID at offset 8).
    min_ace_size = _ACE_SID_OFFSET + _MIN_SID_HEADER_SIZE
    if ace_size < min_ace_size:
        raise AclProtectionError(
            f"Truncated ACE (type {ace_type}): AceSize={ace_size} is smaller than minimum {min_ace_size} bytes."
        )

    ace_view = raw_ace[:ace_size]
    if ace_type == ACCESS_ALLOWED_ACE_TYPE:
        struct_type = _ACCESS_ALLOWED_ACE
    else:
        struct_type = _ACCESS_DENIED_ACE
    # Confirm fixed struct header + mask fit safely inside AceSize before accessing.
    if struct_type.SidStart.offset > ace_size:
        raise AclProtectionError(
            f"Truncated ACE (type {ace_type}): AceSize={ace_size} cannot hold fixed fields."
        )

    mask = int.from_bytes(ace_view[_ACE_MASK_OFFSET:_ACE_SID_OFFSET], byteorder="little")
    sid_region = ace_view[_ACE_SID_OFFSET:ace_size]
    if len(sid_region) < _MIN_SID_HEADER_SIZE:
        raise AclProtectionError(
            f"Malformed SID data in ACE (type {ace_type}): length {len(sid_region)} < {_MIN_SID_HEADER_SIZE}."
        )
    sub_auth_count = sid_region[1]
    if sub_auth_count > _SID_MAX_SUB_AUTHORITIES:
        raise AclProtectionError(
            f"Malformed SID data in ACE (type {ace_type}): sub-authority count {sub_auth_count} invalid."
        )
    sid_len = _MIN_SID_HEADER_SIZE + sub_auth_count * _SID_SUB_AUTH_SIZE
    if sid_len > len(sid_region):
        raise AclProtectionError(
            f"Truncated SID data in ACE (type {ace_type}): requires {sid_len} bytes, only {len(sid_region)} fit in AceSize={ace_size}."
        )
    sid_bytes = sid_region[:sid_len]
    converter = sid_converter if sid_converter is not None else _sid_bytes_to_string
    sid_str = converter(sid_bytes)
    if not _SID_RE.fullmatch(sid_str):
        raise AclProtectionError(f"Malformed SID string {sid_str!r} in ACE (type {ace_type}).")

    return AceInfo(
        ace_type=int(ace_type),
        ace_flags=int(ace_flags),
        mask=int(mask),
        sid=sid_str,
    )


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

    is_valid_sid = advapi32.IsValidSid
    is_valid_sid.argtypes = [ctypes.c_void_p]
    is_valid_sid.restype = wintypes.BOOL

    get_length_sid = advapi32.GetLengthSid
    get_length_sid.argtypes = [ctypes.c_void_p]
    get_length_sid.restype = wintypes.DWORD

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
            # Parse common ACE_HEADER ONLY first — never cast arbitrary ACEs to _ACCESS_ALLOWED_ACE!
            header = ctypes.cast(p_ace, ctypes.POINTER(_ACE_HEADER)).contents
            ace_size = int(header.AceSize)
            if ace_size < _ACE_HEADER_SIZE:
                raise AclProtectionError(
                    f"Invalid ACE header size {ace_size} for ACE {idx} on {path}."
                )
            ace_offset = int(p_ace.value) - int(p_dacl.value)
            if ace_offset < 0 or ace_offset + ace_size > int(size_info.AclBytesInUse):
                raise AclProtectionError(
                    f"ACE {idx} size {ace_size} exceeds DACL buffer bounds ({size_info.AclBytesInUse} bytes) on {path}."
                )
            raw_ace = ctypes.string_at(p_ace.value, ace_size)

            def _convert_win32_sid(sid_bytes: bytes) -> str:
                buf = ctypes.create_string_buffer(sid_bytes, len(sid_bytes))
                p_sid = ctypes.cast(buf, ctypes.c_void_p)
                if not is_valid_sid(p_sid):
                    raise AclProtectionError(
                        f"IsValidSid rejected SID bytes in ACE {idx} on {path}."
                    )
                if int(get_length_sid(p_sid)) != len(sid_bytes):
                    raise AclProtectionError(
                        f"GetLengthSid mismatch in ACE {idx} on {path}."
                    )
                sid_buf = wintypes.LPWSTR()
                if not convert_sid(p_sid, ctypes.byref(sid_buf)):
                    raise AclProtectionError(
                        f"ConvertSidToStringSidW failed for ACE {idx} on {path} (error {ctypes.get_last_error()})."
                    )
                try:
                    return sid_buf.value or ""
                finally:
                    local_free(ctypes.cast(sid_buf, ctypes.c_void_p))

            aces.append(parse_raw_ace(raw_ace, sid_converter=_convert_win32_sid))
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
