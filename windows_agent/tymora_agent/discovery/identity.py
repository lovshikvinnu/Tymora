"""Versioned, tamper-detecting desktop application identity model (Slice L).

Never identifies an application by display name alone, filename alone, uncanonicalized
path string, or unsigned file metadata.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import stat
from typing import Any, Literal
from uuid import UUID

from tymora_agent.discovery.authenticode import (
    AuthenticodeVerifier,
    SignatureStatus,
    Win32AuthenticodeVerifier,
)
from tymora_agent.discovery.paths import (
    ExecutablePathError,
    PathResolver,
    canonicalize_executable_path,
)

APPLICATION_IDENTITY_SCHEMA_VERSION = 1
DEFAULT_MAX_HASH_BYTES = 128 * 1024 * 1024  # 128 MiB bounded SHA-256

IdentityMatchStatus = Literal["matched", "needs_revalidation", "mismatch"]


@dataclass(frozen=True, slots=True)
class ApplicationIdentity:
    """Typed, versioned application identity bound to canonical path and trust evidence."""

    schema_version: int
    canonical_path: str
    executable_name: str
    signature_status: SignatureStatus
    signer_subject: str | None
    signer_thumbprint_sha256: str | None
    install_identity: str | None
    file_size: int | None
    file_mtime_ns: int | None
    file_sha256: str | None
    target_id: str | None = None
    target_snapshot_version: int | None = None
    target_snapshot_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class IdentityMatchResult:
    matched: bool
    status: IdentityMatchStatus
    reason_code: str
    detail: str


def _validate_optional_uuidv4(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a UUIDv4 string.")
    parsed = UUID(value)
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a canonical lowercase UUIDv4 string.")
    return value


def _compute_file_sha256(path_str: str, file_size: int, max_hash_bytes: int) -> str | None:
    if file_size < 0 or file_size > max_hash_bytes:
        return None
    hasher = hashlib.sha256()
    with Path(path_str).open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def build_application_identity(
    raw_path: str,
    *,
    install_identity: str | None = None,
    target_id: str | None = None,
    target_snapshot_version: int | None = None,
    target_snapshot_hash: str | None = None,
    allow_unc: bool = False,
    path_resolver: PathResolver | None = None,
    verifier: AuthenticodeVerifier | None = None,
    compute_hash: bool = True,
    max_hash_bytes: int = DEFAULT_MAX_HASH_BYTES,
) -> ApplicationIdentity:
    """Resolve canonical path, Authenticode signature, and file metadata into an identity."""
    resolved = canonicalize_executable_path(
        raw_path,
        allow_unc=allow_unc,
        path_resolver=path_resolver,
        require_exists=True,
    )
    validated_target_id = _validate_optional_uuidv4(target_id, "target_id")
    if target_snapshot_version is not None and (
        isinstance(target_snapshot_version, bool)
        or not isinstance(target_snapshot_version, int)
        or target_snapshot_version < 0
    ):
        raise ValueError("target_snapshot_version must be a non-negative integer.")
    if target_snapshot_hash is not None and (
        not isinstance(target_snapshot_hash, str)
        or len(target_snapshot_hash) != 64
        or not all(ch in "0123456789abcdef" for ch in target_snapshot_hash)
    ):
        raise ValueError("target_snapshot_hash must be a lowercase 64-char hex SHA-256.")

    st = os.stat(resolved.canonical_path)
    if not stat.S_ISREG(st.st_mode):
        raise ExecutablePathError("NOT_REGULAR_FILE", "Canonical executable is not a regular file.")
    file_size = int(st.st_size)
    file_mtime_ns = int(st.st_mtime_ns)

    file_sha256: str | None = None
    if compute_hash:
        try:
            file_sha256 = _compute_file_sha256(resolved.canonical_path, file_size, max_hash_bytes)
        except OSError:
            file_sha256 = None
        # Re-stat after hashing to fail closed if file changed mid-read (TOCTOU guard).
        st_after = os.stat(resolved.canonical_path)
        if int(st_after.st_size) != file_size or int(st_after.st_mtime_ns) != file_mtime_ns:
            raise ExecutablePathError(
                "FILE_MODIFIED_DURING_CHECK",
                "Executable changed while computing identity hash.",
            )

    sig_verifier = verifier if verifier is not None else Win32AuthenticodeVerifier()
    sig_res = sig_verifier.verify(resolved.canonical_path)

    # NEVER populate signer_subject / thumbprint unless Authenticode verified AND bound a thumbprint.
    has_bound_signer = (
        sig_res.status == "verified"
        and isinstance(sig_res.signer_thumbprint_sha256, str)
        and len(sig_res.signer_thumbprint_sha256) == 64
    )
    signer_subject = sig_res.signer_subject if has_bound_signer else None
    signer_thumbprint = sig_res.signer_thumbprint_sha256 if has_bound_signer else None
    effective_sig_status: SignatureStatus = sig_res.status
    if sig_res.status == "verified" and not has_bound_signer:
        effective_sig_status = "verified_no_signer_id"

    clean_install_id = (
        install_identity.strip()
        if isinstance(install_identity, str) and install_identity.strip()
        else None
    )

    return ApplicationIdentity(
        schema_version=APPLICATION_IDENTITY_SCHEMA_VERSION,
        canonical_path=resolved.canonical_path,
        executable_name=resolved.executable_name,
        signature_status=effective_sig_status,
        signer_subject=signer_subject,
        signer_thumbprint_sha256=signer_thumbprint,
        install_identity=clean_install_id,
        file_size=file_size,
        file_mtime_ns=file_mtime_ns,
        file_sha256=file_sha256,
        target_id=validated_target_id,
        target_snapshot_version=target_snapshot_version,
        target_snapshot_hash=target_snapshot_hash,
    )


def verify_application_identity(
    expected: ApplicationIdentity,
    *,
    observed_path: str | None = None,
    install_identity: str | None = None,
    allow_unc: bool = False,
    path_resolver: PathResolver | None = None,
    verifier: AuthenticodeVerifier | None = None,
    compute_hash: bool = True,
    max_hash_bytes: int = DEFAULT_MAX_HASH_BYTES,
) -> IdentityMatchResult:
    """Verify a live executable path strictly against an expected ``ApplicationIdentity``."""
    if expected.schema_version != APPLICATION_IDENTITY_SCHEMA_VERSION:
        return IdentityMatchResult(
            matched=False,
            status="needs_revalidation",
            reason_code="UNSUPPORTED_IDENTITY_SCHEMA",
            detail=f"Unsupported ApplicationIdentity schema version {expected.schema_version}.",
        )

    candidate_path = observed_path if observed_path is not None else expected.canonical_path
    try:
        actual = build_application_identity(
            candidate_path,
            install_identity=install_identity,
            allow_unc=allow_unc,
            path_resolver=path_resolver,
            verifier=verifier,
            compute_hash=compute_hash,
            max_hash_bytes=max_hash_bytes,
        )
    except ExecutablePathError as exc:
        status: IdentityMatchStatus = (
            "needs_revalidation" if exc.reason_code in ("PATH_NOT_FOUND", "ACCESS_DENIED") else "mismatch"
        )
        return IdentityMatchResult(
            matched=False,
            status=status,
            reason_code=exc.reason_code,
            detail=str(exc),
        )
    except OSError as exc:
        return IdentityMatchResult(
            matched=False,
            status="needs_revalidation",
            reason_code="PATH_INACCESSIBLE",
            detail=f"Could not inspect executable ({type(exc).__name__}).",
        )

    return compare_identities(expected, actual)


def compare_identities(
    expected: ApplicationIdentity,
    actual: ApplicationIdentity,
) -> IdentityMatchResult:
    """Compare expected and observed identities strictly (never filename-only)."""
    if actual.canonical_path != expected.canonical_path:
        return IdentityMatchResult(
            matched=False,
            status="mismatch",
            reason_code="CANONICAL_PATH_MISMATCH",
            detail="Observed canonical executable path does not match configured identity.",
        )

    if expected.install_identity is not None and actual.install_identity is not None:
        if actual.install_identity != expected.install_identity:
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="INSTALL_IDENTITY_CHANGED",
                detail="Stable installation identity changed since selection.",
            )

    if expected.signature_status == "verified":
        if not expected.signer_thumbprint_sha256:
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="MISSING_SIGNER_IDENTITY",
                detail="Expected verified signature lacks a bound signer certificate thumbprint.",
            )
        if actual.signature_status != "verified":
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="SIGNATURE_NO_LONGER_VERIFIED",
                detail=f"Expected verified signature, observed {actual.signature_status!r}.",
            )
        if actual.signer_thumbprint_sha256 != expected.signer_thumbprint_sha256:
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="SIGNER_CHANGED",
                detail="Authenticode signer certificate thumbprint changed.",
            )
    elif expected.signature_status == "verified_no_signer_id":
        if actual.signature_status not in ("verified", "verified_no_signer_id"):
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="SIGNATURE_NO_LONGER_VERIFIED",
                detail=f"Expected trusted signature, observed {actual.signature_status!r}.",
            )
        # Without a bound signer thumbprint, exact SHA-256 content match is mandatory.
        if expected.file_sha256 is None or actual.file_sha256 is None:
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="MISSING_SIGNER_AND_CONTENT_HASH",
                detail="Cannot verify signer-less trusted executable without SHA-256 content hash.",
            )
    elif actual.signature_status == "invalid":
        return IdentityMatchResult(
            matched=False,
            status="needs_revalidation",
            reason_code="SIGNATURE_INVALID",
            detail="Executable has an invalid Authenticode signature.",
        )

    if expected.file_sha256 is not None and actual.file_sha256 is not None:
        if actual.file_sha256 != expected.file_sha256:
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="EXECUTABLE_CONTENT_CHANGED",
                detail="Executable SHA-256 content changed since selection.",
            )
    else:
        if (
            expected.file_size is not None
            and actual.file_size is not None
            and actual.file_size != expected.file_size
        ) or (
            expected.file_mtime_ns is not None
            and actual.file_mtime_ns is not None
            and actual.file_mtime_ns != expected.file_mtime_ns
        ):
            return IdentityMatchResult(
                matched=False,
                status="needs_revalidation",
                reason_code="EXECUTABLE_METADATA_CHANGED",
                detail="Executable size or modification timestamp changed since selection.",
            )

    return IdentityMatchResult(
        matched=True,
        status="matched",
        reason_code="OK",
        detail="Application identity verified.",
    )
