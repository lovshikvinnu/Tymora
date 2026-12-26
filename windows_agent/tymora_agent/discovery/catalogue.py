"""Installed Windows desktop application catalogue & manual executable fallback (Slice L).

Discovery sources:
- Current-user and all-users Start Menu ``.lnk`` shortcuts (pure-Python parser; zero execution).
- Windows Registry Uninstall keys (``HKCU``, ``HKLM``, ``HKLM\\...\\WOW6432Node``).

Display names and registry publisher strings are strictly discovery metadata only —
never trusted as application identity.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Literal, Protocol

from tymora_agent.discovery.authenticode import AuthenticodeVerifier, Win32AuthenticodeVerifier
from tymora_agent.discovery.identity import ApplicationIdentity, build_application_identity
from tymora_agent.discovery.lnk_parser import LnkParseError, parse_lnk_file
from tymora_agent.discovery.paths import ExecutablePathError, PathResolver

DiscoveryStatus = Literal["available", "unavailable", "ambiguous"]

DEFAULT_MAX_SHORTCUTS = 500
DEFAULT_MAX_REGISTRY_ENTRIES = 1000
DEFAULT_MAX_RESULTS = 1000

# Generic launchers/interpreters are ambiguous as desktop app identities.
_AMBIGUOUS_LAUNCHERS = frozenset(
    {
        "cmd.exe",
        "conhost.exe",
        "cscript.exe",
        "explorer.exe",
        "mmc.exe",
        "msiexec.exe",
        "powershell.exe",
        "pwsh.exe",
        "regsvr32.exe",
        "rundll32.exe",
        "wscript.exe",
    }
)


@dataclass(frozen=True, slots=True)
class RawRegistryApp:
    install_identity: str
    display_name: str
    display_icon: str | None
    install_location: str | None
    registry_publisher: str | None
    display_version: str | None
    system_component: bool = False
    source: str = "registry"


@dataclass(frozen=True, slots=True)
class DiscoveredAppEntry:
    """One discovered desktop app entry distinguishing metadata from verified identity."""

    display_name: str
    status: DiscoveryStatus
    reason_code: str
    identity: ApplicationIdentity | None
    sources: tuple[str, ...]
    source_count: int
    registry_publisher: str | None = None
    display_version: str | None = None
    raw_target_path: str | None = None


class RegistryAppSource(Protocol):
    def iter_apps(self, *, max_entries: int) -> list[RawRegistryApp]: ...


class Win32RegistryAppSource:
    """Standard-library ``winreg`` reader over HKCU/HKLM Uninstall keys (read-only)."""

    def iter_apps(self, *, max_entries: int = DEFAULT_MAX_REGISTRY_ENTRIES) -> list[RawRegistryApp]:
        if sys.platform != "win32":
            return []
        import winreg

        roots = (
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "registry_hkcu"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "registry_hklm"),
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
                "registry_hklm_wow64",
            ),
        )
        results: list[RawRegistryApp] = []
        for hive, subkey_path, source_tag in roots:
            if len(results) >= max_entries:
                break
            try:
                base_key = winreg.OpenKey(hive, subkey_path, 0, winreg.KEY_READ)
            except OSError:
                continue
            with base_key:
                idx = 0
                while len(results) < max_entries:
                    try:
                        child_name = winreg.EnumKey(base_key, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        child = winreg.OpenKey(base_key, child_name, 0, winreg.KEY_READ)
                    except OSError:
                        continue
                    with child:
                        disp_name = _reg_str(winreg, child, "DisplayName")
                        if not disp_name:
                            continue
                        sys_comp = _reg_int(winreg, child, "SystemComponent") == 1
                        results.append(
                            RawRegistryApp(
                                install_identity=f"{source_tag}:{child_name}",
                                display_name=disp_name,
                                display_icon=_reg_str(winreg, child, "DisplayIcon"),
                                install_location=_reg_str(winreg, child, "InstallLocation"),
                                registry_publisher=_reg_str(winreg, child, "Publisher"),
                                display_version=_reg_str(winreg, child, "DisplayVersion"),
                                system_component=sys_comp,
                                source=source_tag,
                            )
                        )
        return results


def _reg_str(winreg_mod, key, value_name: str) -> str | None:
    try:
        val, _typ = winreg_mod.QueryValueEx(key, value_name)
    except OSError:
        return None
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    return cleaned if cleaned else None


def _reg_int(winreg_mod, key, value_name: str) -> int | None:
    try:
        val, _typ = winreg_mod.QueryValueEx(key, value_name)
    except OSError:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val


def extract_exe_from_display_icon(display_icon: str | None) -> str | None:
    """Conservatively extract a quoted or unquoted .exe path from registry DisplayIcon."""
    if not isinstance(display_icon, str) or not display_icon.strip():
        return None
    text = display_icon.strip()
    if text.startswith('"'):
        end_quote = text.find('"', 1)
        if end_quote == -1:
            return None
        candidate = text[1:end_quote].strip()
    else:
        # Strip trailing icon index like ",0" or ",-101".
        comma = text.rfind(",")
        if comma != -1 and text[comma + 1 :].strip().lstrip("-").isdigit():
            candidate = text[:comma].strip()
        else:
            candidate = text
    if not candidate.lower().endswith(".exe"):
        return None
    return candidate


def default_start_menu_dirs() -> tuple[tuple[str, Path], ...]:
    dirs: list[tuple[str, Path]] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(("start_menu_user", Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"))
    programdata = os.environ.get("PROGRAMDATA")
    if programdata:
        dirs.append(("start_menu_common", Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"))
    return tuple(dirs)


def _evaluate_candidate(
    *,
    display_name: str,
    raw_target_path: str,
    source_tag: str,
    install_identity: str | None,
    registry_publisher: str | None,
    display_version: str | None,
    allow_unc: bool,
    path_resolver: PathResolver | None,
    verifier: AuthenticodeVerifier,
    compute_hash: bool,
) -> DiscoveredAppEntry:
    try:
        identity = build_application_identity(
            raw_target_path,
            install_identity=install_identity,
            allow_unc=allow_unc,
            path_resolver=path_resolver,
            verifier=verifier,
            compute_hash=compute_hash,
        )
    except ExecutablePathError as exc:
        return DiscoveredAppEntry(
            display_name=display_name,
            status="unavailable",
            reason_code=exc.reason_code,
            identity=None,
            sources=(source_tag,),
            source_count=1,
            registry_publisher=registry_publisher,
            display_version=display_version,
            raw_target_path=raw_target_path,
        )

    if identity.executable_name.lower() in _AMBIGUOUS_LAUNCHERS:
        return DiscoveredAppEntry(
            display_name=display_name,
            status="ambiguous",
            reason_code="UNSUPPORTED_LAUNCHER",
            identity=None,
            sources=(source_tag,),
            source_count=1,
            registry_publisher=registry_publisher,
            display_version=display_version,
            raw_target_path=raw_target_path,
        )

    return DiscoveredAppEntry(
        display_name=display_name,
        status="available",
        reason_code="OK",
        identity=identity,
        sources=(source_tag,),
        source_count=1,
        registry_publisher=registry_publisher,
        display_version=display_version,
        raw_target_path=raw_target_path,
    )


def select_manual_executable(
    raw_path: str,
    *,
    display_name: str | None = None,
    allow_unc: bool = False,
    path_resolver: PathResolver | None = None,
    verifier: AuthenticodeVerifier | None = None,
    compute_hash: bool = True,
) -> DiscoveredAppEntry:
    """Advanced fallback: validate a user-selected executable path strictly."""
    sig_verifier = verifier if verifier is not None else Win32AuthenticodeVerifier()
    fallback_name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else os.path.basename(str(raw_path).strip()) or "Selected Application"
    return _evaluate_candidate(
        display_name=fallback_name,
        raw_target_path=raw_path,
        source_tag="manual_selection",
        install_identity=None,
        registry_publisher=None,
        display_version=None,
        allow_unc=allow_unc,
        path_resolver=path_resolver,
        verifier=sig_verifier,
        compute_hash=compute_hash,
    )


def discover_installed_applications(
    *,
    start_menu_dirs: tuple[tuple[str, Path], ...] | None = None,
    registry_source: RegistryAppSource | None = None,
    allow_unc: bool = False,
    path_resolver: PathResolver | None = None,
    verifier: AuthenticodeVerifier | None = None,
    compute_hash: bool = False,
    max_shortcuts: int = DEFAULT_MAX_SHORTCUTS,
    max_registry_entries: int = DEFAULT_MAX_REGISTRY_ENTRIES,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> tuple[DiscoveredAppEntry, ...]:
    """Bounded, read-only discovery over Start Menu shortcuts and Uninstall registry keys.

    Deduplicates multiple entries resolving to the same canonical executable path.
    Never executes any discovered application and never trusts display names as identity.
    """
    sig_verifier = verifier if verifier is not None else Win32AuthenticodeVerifier()
    menus = start_menu_dirs if start_menu_dirs is not None else default_start_menu_dirs()
    reg_src = registry_source if registry_source is not None else Win32RegistryAppSource()

    by_canonical: dict[str, DiscoveredAppEntry] = {}
    unavailable_entries: list[DiscoveredAppEntry] = []

    def _record(entry: DiscoveredAppEntry) -> None:
        if entry.identity is None:
            if len(by_canonical) + len(unavailable_entries) < max_results:
                unavailable_entries.append(entry)
            return
        key = entry.identity.canonical_path
        existing = by_canonical.get(key)
        if existing is None:
            if len(by_canonical) + len(unavailable_entries) < max_results:
                by_canonical[key] = entry
            return
        merged_sources = tuple(dict.fromkeys((*existing.sources, *entry.sources)))
        # Prefer registry metadata for install_identity/version/display_name while keeping verified identity.
        existing_is_reg = any(s.startswith("registry") for s in existing.sources)
        entry_is_reg = any(s.startswith("registry") for s in entry.sources)
        chosen = entry if (entry_is_reg and not existing_is_reg) else existing
        chosen_identity = chosen.identity
        if chosen_identity is not None and chosen_identity.install_identity is None:
            other_id = entry.identity.install_identity if chosen is existing else (
                existing.identity.install_identity if existing.identity is not None else None
            )
            if other_id is not None:
                chosen_identity = ApplicationIdentity(
                    schema_version=chosen_identity.schema_version,
                    canonical_path=chosen_identity.canonical_path,
                    executable_name=chosen_identity.executable_name,
                    signature_status=chosen_identity.signature_status,
                    signer_subject=chosen_identity.signer_subject,
                    signer_thumbprint_sha256=chosen_identity.signer_thumbprint_sha256,
                    install_identity=other_id,
                    file_size=chosen_identity.file_size,
                    file_mtime_ns=chosen_identity.file_mtime_ns,
                    file_sha256=chosen_identity.file_sha256,
                    target_id=chosen_identity.target_id,
                    target_snapshot_version=chosen_identity.target_snapshot_version,
                    target_snapshot_hash=chosen_identity.target_snapshot_hash,
                )
        by_canonical[key] = DiscoveredAppEntry(
            display_name=chosen.display_name,
            status=chosen.status,
            reason_code=chosen.reason_code,
            identity=chosen_identity,
            sources=merged_sources,
            source_count=existing.source_count + entry.source_count,
            registry_publisher=chosen.registry_publisher or existing.registry_publisher or entry.registry_publisher,
            display_version=chosen.display_version or existing.display_version or entry.display_version,
            raw_target_path=chosen.raw_target_path,
        )

    # 1. Start Menu .lnk shortcuts (bounded).
    shortcut_count = 0
    for source_tag, menu_dir in menus:
        if shortcut_count >= max_shortcuts or len(by_canonical) + len(unavailable_entries) >= max_results:
            break
        if not menu_dir.exists():
            continue
        try:
            candidates = sorted(menu_dir.rglob("*.lnk"))
        except OSError:
            continue
        for lnk_path in candidates:
            if shortcut_count >= max_shortcuts or len(by_canonical) + len(unavailable_entries) >= max_results:
                break
            shortcut_count += 1
            disp_name = lnk_path.stem.strip() or lnk_path.name
            try:
                parsed = parse_lnk_file(lnk_path)
            except LnkParseError as exc:
                _record(
                    DiscoveredAppEntry(
                        display_name=disp_name,
                        status="unavailable",
                        reason_code=exc.reason_code,
                        identity=None,
                        sources=(source_tag,),
                        source_count=1,
                    )
                )
                continue
            _record(
                _evaluate_candidate(
                    display_name=disp_name,
                    raw_target_path=parsed.target_path,
                    source_tag=source_tag,
                    install_identity=None,
                    registry_publisher=None,
                    display_version=None,
                    allow_unc=allow_unc,
                    path_resolver=path_resolver,
                    verifier=sig_verifier,
                    compute_hash=compute_hash,
                )
            )

    # 2. Registry Uninstall entries (bounded).
    for reg_app in reg_src.iter_apps(max_entries=max_registry_entries):
        if len(by_canonical) + len(unavailable_entries) >= max_results:
            break
        if reg_app.system_component:
            continue
        exe_path = extract_exe_from_display_icon(reg_app.display_icon)
        if exe_path is None:
            _record(
                DiscoveredAppEntry(
                    display_name=reg_app.display_name,
                    status="unavailable",
                    reason_code="NO_EXECUTABLE_PATH",
                    identity=None,
                    sources=(reg_app.source,),
                    source_count=1,
                    registry_publisher=reg_app.registry_publisher,
                    display_version=reg_app.display_version,
                )
            )
            continue
        _record(
            _evaluate_candidate(
                display_name=reg_app.display_name,
                raw_target_path=exe_path,
                source_tag=reg_app.source,
                install_identity=reg_app.install_identity,
                registry_publisher=reg_app.registry_publisher,
                display_version=reg_app.display_version,
                allow_unc=allow_unc,
                path_resolver=path_resolver,
                verifier=sig_verifier,
                compute_hash=compute_hash,
            )
        )

    ordered = sorted(
        (*by_canonical.values(), *unavailable_entries),
        key=lambda e: (e.status != "available", e.display_name.lower()),
    )
    return tuple(ordered)
