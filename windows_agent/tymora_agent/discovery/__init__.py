"""Installed application discovery, canonical path validation, and identity (Slice L)."""

from tymora_agent.discovery.authenticode import (
    AuthenticodeVerifier,
    SignatureStatus,
    SignatureVerificationResult,
    Win32AuthenticodeVerifier,
    verify_authenticode_signature,
)
from tymora_agent.discovery.catalogue import (
    DiscoveredAppEntry,
    RawRegistryApp,
    RegistryAppSource,
    Win32RegistryAppSource,
    discover_installed_applications,
    extract_exe_from_display_icon,
    select_manual_executable,
)
from tymora_agent.discovery.identity import (
    APPLICATION_IDENTITY_SCHEMA_VERSION,
    ApplicationIdentity,
    IdentityMatchResult,
    IdentityMatchStatus,
    build_application_identity,
    compare_identities,
    verify_application_identity,
)
from tymora_agent.discovery.lnk_parser import (
    LnkParseError,
    ParsedShortcut,
    parse_lnk_bytes,
    parse_lnk_file,
)
from tymora_agent.discovery.paths import (
    CanonicalPathResult,
    ExecutablePathError,
    canonicalize_executable_path,
    is_unc_path,
    normalize_canonical_key,
    resolve_final_path_win32,
)

__all__ = [
    "APPLICATION_IDENTITY_SCHEMA_VERSION",
    "ApplicationIdentity",
    "AuthenticodeVerifier",
    "CanonicalPathResult",
    "DiscoveredAppEntry",
    "ExecutablePathError",
    "IdentityMatchResult",
    "IdentityMatchStatus",
    "LnkParseError",
    "ParsedShortcut",
    "RawRegistryApp",
    "RegistryAppSource",
    "SignatureStatus",
    "SignatureVerificationResult",
    "Win32AuthenticodeVerifier",
    "Win32RegistryAppSource",
    "build_application_identity",
    "canonicalize_executable_path",
    "compare_identities",
    "discover_installed_applications",
    "extract_exe_from_display_icon",
    "is_unc_path",
    "normalize_canonical_key",
    "parse_lnk_bytes",
    "parse_lnk_file",
    "resolve_final_path_win32",
    "select_manual_executable",
    "verify_application_identity",
    "verify_authenticode_signature",
]
