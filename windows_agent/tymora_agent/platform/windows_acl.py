"""Restrictive current-user Windows ACL helpers using standard-user ``icacls``.

Note: POSIX ``chmod`` does NOT provide effective Windows NTFS ACL protection.
These helpers disable ACE inheritance and restrict access to the current user's
SID only (never failing open when ACL enforcement cannot be verified).
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
import re
import subprocess
import sys

_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")


class AclProtectionError(RuntimeError):
    """Raised when restrictive current-user Windows ACLs cannot be applied or verified."""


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


def protect_directory_current_user(directory: Path, *, sid: str | None = None) -> str:
    """Create ``directory`` (if missing) and restrict its NTFS ACL to the current user SID."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL protection requires win32.")
    resolved = directory.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    owner_sid = sid if sid is not None else get_current_user_sid()
    if not _SID_RE.fullmatch(owner_sid):
        raise AclProtectionError(f"Invalid SID: {owner_sid!r}.")
    # Disable inheritance, strip inherited ACEs, and grant full control ONLY to current user SID.
    _run_icacls(
        [
            str(resolved),
            "/inheritance:r",
            "/grant:r",
            f"*{owner_sid}:(OI)(CI)F",
        ]
    )
    return owner_sid


def protect_file_current_user(file_path: Path, *, sid: str | None = None) -> str:
    """Restrict an existing file's NTFS ACL to the current user SID only."""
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
    return owner_sid


def get_acl_text(path: Path) -> str:
    """Return raw ``icacls`` output for inspection/verification."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL inspection requires win32.")
    proc = _run_icacls([str(path.resolve())])
    return proc.stdout


def verify_owner_only_acl(path: Path, *, expected_sid: str) -> None:
    """Verify no broad principals (Everyone, Users, Authenticated Users) hold ACEs on ``path``."""
    if sys.platform != "win32":
        raise AclProtectionError("Windows ACL verification requires win32.")
    raw = get_acl_text(path)
    lowered = raw.lower()
    forbidden_principals = (
        "everyone:",
        "builtin\\users:",
        "nt authority\\authenticated users:",
        "builtin\\guests:",
    )
    for principal in forbidden_principals:
        if principal in lowered:
            raise AclProtectionError(
                f"Overly permissive ACE {principal!r} detected on {path}."
            )
    # icacls displays SID or DOMAIN\user; verify at least one ACE exists and no unexpected SID.
    sid_matches = re.findall(r"S-1-\d+(?:-\d+)+", raw)
    for found_sid in sid_matches:
        if found_sid != expected_sid:
            raise AclProtectionError(
                f"Unexpected SID {found_sid!r} present on {path}; expected only {expected_sid!r}."
            )
    if "(f)" not in lowered:
        raise AclProtectionError(f"Owner full-control ACE missing on {path}.")
