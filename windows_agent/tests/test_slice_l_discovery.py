"""Comprehensive unit and real-Windows integration tests for Slice L (discovery & identity)."""

from __future__ import annotations

import os
from pathlib import Path
import struct
import subprocess
import sys
from uuid import uuid4

import pytest

from tymora_agent.discovery import (
    APPLICATION_IDENTITY_SCHEMA_VERSION,
    LnkParseError,
    RawRegistryApp,
    SignatureVerificationResult,
    build_application_identity,
    canonicalize_executable_path,
    discover_installed_applications,
    extract_exe_from_display_icon,
    parse_lnk_bytes,
    select_manual_executable,
    verify_application_identity,
    verify_authenticode_signature,
)
from tymora_agent.discovery.paths import ExecutablePathError


class _FakeVerifier:
    def __init__(self, mapping: dict[str, SignatureVerificationResult] | None = None, default: SignatureVerificationResult | None = None) -> None:
        self._mapping = mapping or {}
        self._default = default or SignatureVerificationResult(
            status="verified",
            signer_subject="Trusted Publisher Inc.",
            signer_thumbprint_sha256="a" * 64,
            win32_status=0,
            detail="ok",
        )

    def verify(self, canonical_path: str) -> SignatureVerificationResult:
        return self._mapping.get(canonical_path, self._default)


class _FakeRegistrySource:
    def __init__(self, apps: list[RawRegistryApp]) -> None:
        self._apps = apps

    def iter_apps(self, *, max_entries: int) -> list[RawRegistryApp]:
        return self._apps[:max_entries]


def _build_synthetic_lnk(target_path: str) -> bytes:
    """Build a minimal spec-compliant MS-SHLLINK binary with VolumeID + LocalBasePathUnicode."""
    header = bytearray(0x4C)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = bytes.fromhex("0114020000000000c000000000000046")
    struct.pack_into("<I", header, 0x14, 0x0002 | 0x0080)  # HasLinkInfo | IsUnicode

    vol_id = bytearray(0x11)
    struct.pack_into("<I", vol_id, 0x00, len(vol_id))  # VolumeIDSize >= 0x10
    struct.pack_into("<I", vol_id, 0x04, 3)  # DRIVE_FIXED
    struct.pack_into("<I", vol_id, 0x0C, 0x10)  # VolumeLabelOffset (points to trailing NUL)

    target_ansi = target_path.encode("ascii", errors="replace") + b"\x00"
    target_u16 = target_path.encode("utf-16-le") + b"\x00\x00"
    # LinkInfo header size 0x24
    vol_off = 0x24
    lbp_off = vol_off + len(vol_id)
    common_off = lbp_off + len(target_ansi)
    lbp_u_off = common_off + 1
    if lbp_u_off % 2 != 0:
        lbp_u_off += 1
    common_u_off = lbp_u_off + len(target_u16)
    total_size = common_u_off + 2

    li = bytearray(total_size)
    struct.pack_into("<I", li, 0x00, total_size)
    struct.pack_into("<I", li, 0x04, 0x24)
    struct.pack_into("<I", li, 0x08, 0x0001)  # VolumeIDAndLocalBasePath
    struct.pack_into("<I", li, 0x0C, vol_off)
    struct.pack_into("<I", li, 0x10, lbp_off)
    struct.pack_into("<I", li, 0x18, common_off)
    struct.pack_into("<I", li, 0x1C, lbp_u_off)
    struct.pack_into("<I", li, 0x20, common_u_off)
    li[vol_off : vol_off + len(vol_id)] = vol_id
    li[lbp_off : lbp_off + len(target_ansi)] = target_ansi
    li[lbp_u_off : lbp_u_off + len(target_u16)] = target_u16
    return bytes(header) + bytes(li)


def test_lnk_parser_valid_and_malformed() -> None:
    raw = _build_synthetic_lnk(r"C:\Program Files\MyApp\myapp.exe")
    parsed = parse_lnk_bytes(raw)
    assert parsed.target_path == r"C:\Program Files\MyApp\myapp.exe"

    for bad in (b"", b"short", b"\x00" * 0x4C):
        with pytest.raises(LnkParseError):
            parse_lnk_bytes(bad)
    # Oversized .lnk rejected.
    with pytest.raises(LnkParseError) as exc_info:
        parse_lnk_bytes(b"A" * (256 * 1024 + 1))
    assert exc_info.value.reason_code == "LNK_TOO_LARGE"


def test_canonicalize_executable_path_rejections_and_normalization(tmp_path: Path) -> None:
    app_exe = tmp_path / "GameDir" / "Game.EXE"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"MZfake")

    res = canonicalize_executable_path(str(app_exe))
    assert res.executable_name == "game.exe"
    assert res.canonical_path == os.path.normcase(os.path.realpath(app_exe))

    # Reject empty, relative, UNC, directory, missing, non-.exe, wildcards.
    for bad_path, expected_code in (
        ("", "INVALID_PATH"),
        ("relative\\app.exe", "RELATIVE_PATH"),
        (r"\\server\share\app.exe", "UNC_NOT_ALLOWED"),
        (r"\\?\UNC\server\share\app.exe", "UNC_NOT_ALLOWED"),
        (str(app_exe.parent), "IS_DIRECTORY"),
        (str(tmp_path / "missing.exe"), "PATH_NOT_FOUND"),
        (str(tmp_path / "bad*.exe"), "INVALID_PATH"),
    ):
        with pytest.raises(ExecutablePathError) as exc_info:
            canonicalize_executable_path(bad_path)
        assert exc_info.value.reason_code == expected_code

    txt = tmp_path / "notes.txt"
    txt.write_text("hi", encoding="utf-8")
    with pytest.raises(ExecutablePathError) as exc_info:
        canonicalize_executable_path(str(txt))
    assert exc_info.value.reason_code == "UNSUPPORTED_EXTENSION"

    # Symlink/junction target resolving to UNC is rejected.
    with pytest.raises(ExecutablePathError) as exc_info:
        canonicalize_executable_path(
            str(app_exe),
            path_resolver=lambda _p: r"\\evil-server\share\app.exe",
        )
    assert exc_info.value.reason_code == "UNC_NOT_ALLOWED"


def test_display_icon_extraction_and_catalogue_dedup_stale_ambiguous(tmp_path: Path) -> None:
    assert extract_exe_from_display_icon(r'"C:\Program Files\App\app.exe",0') == r"C:\Program Files\App\app.exe"
    assert extract_exe_from_display_icon(r"C:\Tools\tool.exe,-101") == r"C:\Tools\tool.exe"
    assert extract_exe_from_display_icon(r"C:\Tools\icon.ico") is None
    assert extract_exe_from_display_icon(None) is None

    app_exe = tmp_path / "Apps" / "FunGame.exe"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"MZgame")

    cmd_exe = tmp_path / "Sys" / "cmd.exe"
    cmd_exe.parent.mkdir(parents=True)
    cmd_exe.write_bytes(b"MZcmd")

    menu_user = tmp_path / "menu_user"
    menu_common = tmp_path / "menu_common"
    menu_user.mkdir()
    menu_common.mkdir()
    # Two shortcuts pointing to the exact same executable (should deduplicate).
    (menu_user / "Fun Game.lnk").write_bytes(_build_synthetic_lnk(str(app_exe)))
    (menu_common / "Fun Game Alias.lnk").write_bytes(_build_synthetic_lnk(str(app_exe)))
    # Stale shortcut pointing to missing executable.
    (menu_user / "Stale App.lnk").write_bytes(_build_synthetic_lnk(str(tmp_path / "gone.exe")))
    # Malformed .lnk.
    (menu_user / "Corrupt.lnk").write_bytes(b"not-a-shortcut")

    reg = _FakeRegistrySource(
        [
            RawRegistryApp(
                install_identity="registry_hklm:FunGame",
                display_name="Fun Game Official",
                display_icon=f'"{app_exe}",0',
                install_location=str(app_exe.parent),
                registry_publisher="Untrusted Reg Publisher String",
                display_version="1.2.3",
                source="registry_hklm",
            ),
            RawRegistryApp(
                install_identity="registry_hklm:Launcher",
                display_name="Generic Shell",
                display_icon=str(cmd_exe),
                install_location=str(cmd_exe.parent),
                registry_publisher="OS",
                display_version="1.0",
                source="registry_hklm",
            ),
            RawRegistryApp(
                install_identity="registry_hklm:NoExe",
                display_name="Web Shortcut App",
                display_icon=r"C:\Apps\icon.ico",
                install_location=None,
                registry_publisher="Someone",
                display_version=None,
                source="registry_hklm",
            ),
            RawRegistryApp(
                install_identity="registry_hklm:HiddenSys",
                display_name="Hidden System Component",
                display_icon=str(app_exe),
                install_location=None,
                registry_publisher="OS",
                display_version=None,
                system_component=True,
                source="registry_hklm",
            ),
        ]
    )

    # Unsigned verifier: signer_subject MUST stay None even though registry_publisher is populated!
    unsigned_verifier = _FakeVerifier(
        default=SignatureVerificationResult("unsigned", "Fake Name", "f" * 64, 0x800B0100, "unsigned")
    )
    entries = discover_installed_applications(
        start_menu_dirs=(("start_menu_user", menu_user), ("start_menu_common", menu_common)),
        registry_source=reg,
        verifier=unsigned_verifier,
    )
    available = [e for e in entries if e.status == "available"]
    assert len(available) == 1
    game = available[0]
    assert game.display_name == "Fun Game Official"
    assert game.source_count == 3  # 2 shortcuts + 1 registry entry merged
    assert game.identity is not None
    assert game.identity.signature_status == "unsigned"
    assert game.identity.signer_subject is None  # NEVER trust unsigned/registry publisher
    assert game.identity.signer_thumbprint_sha256 is None
    assert game.identity.install_identity == "registry_hklm:FunGame"
    assert game.registry_publisher == "Untrusted Reg Publisher String"

    by_name = {e.display_name: e for e in entries}
    assert by_name["Stale App"].status == "unavailable"
    assert by_name["Stale App"].reason_code == "PATH_NOT_FOUND"
    assert by_name["Corrupt"].status == "unavailable"
    assert by_name["Corrupt"].reason_code == "MALFORMED_LNK"
    assert by_name["Generic Shell"].status == "ambiguous"
    assert by_name["Generic Shell"].reason_code == "UNSUPPORTED_LAUNCHER"
    assert by_name["Web Shortcut App"].status == "unavailable"
    assert by_name["Web Shortcut App"].reason_code == "NO_EXECUTABLE_PATH"
    assert "Hidden System Component" not in by_name

    # Manual fallback selection works and rejects invalid paths.
    manual_ok = select_manual_executable(str(app_exe), display_name="Manual Game", verifier=unsigned_verifier)
    assert manual_ok.status == "available" and manual_ok.identity is not None
    manual_bad = select_manual_executable(r"\\bad\share\x.exe", verifier=unsigned_verifier)
    assert manual_bad.status == "unavailable" and manual_bad.reason_code == "UNC_NOT_ALLOWED"


def test_identity_detects_replacement_signer_change_and_rejects_filename_only(tmp_path: Path) -> None:
    exe1 = tmp_path / "DirA" / "app.exe"
    exe2 = tmp_path / "DirB" / "app.exe"
    exe1.parent.mkdir()
    exe2.parent.mkdir()
    exe1.write_bytes(b"MZversion1")
    exe2.write_bytes(b"MZversion1")

    v1 = _FakeVerifier()
    ident = build_application_identity(
        str(exe1),
        install_identity="reg:App1",
        target_id=str(uuid4()),
        target_snapshot_version=2,
        target_snapshot_hash="b" * 64,
        verifier=v1,
    )
    assert ident.schema_version == APPLICATION_IDENTITY_SCHEMA_VERSION
    assert verify_application_identity(ident, install_identity="reg:App1", verifier=v1).matched is True

    # Same filename in different directory MUST fail (never filename-only matching!).
    other_res = verify_application_identity(ident, observed_path=str(exe2), install_identity="reg:App1", verifier=v1)
    assert other_res.matched is False and other_res.reason_code == "CANONICAL_PATH_MISMATCH"

    # Signer change detected even when file bytes stay identical.
    changed_signer = _FakeVerifier(
        default=SignatureVerificationResult("verified", "Other Corp", "c" * 64, 0, "ok")
    )
    sig_res = verify_application_identity(ident, install_identity="reg:App1", verifier=changed_signer)
    assert sig_res.matched is False and sig_res.reason_code == "SIGNER_CHANGED"

    # Signature loss (verified -> unsigned) detected.
    unsigned = _FakeVerifier(default=SignatureVerificationResult("unsigned", None, None, 0x800B0100, "unsigned"))
    loss_res = verify_application_identity(ident, install_identity="reg:App1", verifier=unsigned)
    assert loss_res.matched is False and loss_res.reason_code == "SIGNATURE_NO_LONGER_VERIFIED"

    # Binary replacement detected via SHA-256 content change.
    exe1.write_bytes(b"MZversion2_tampered")
    repl_res = verify_application_identity(ident, install_identity="reg:App1", verifier=v1)
    assert repl_res.matched is False and repl_res.reason_code == "EXECUTABLE_CONTENT_CHANGED"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native Authenticode & junction test")
def test_windows_real_authenticode_and_junction_canonicalization(tmp_path: Path) -> None:
    # 1. Real signed Windows binary (notepad.exe / kernel-shipped system exe).
    notepad = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"
    if not notepad.exists():
        pytest.skip("System32\\notepad.exe not found.")
    sig = verify_authenticode_signature(str(notepad))
    assert sig.status in ("verified", "verified_no_signer_id", "unsigned")  # Catalog-signed or embedded on Windows 10/11
    assert sig.win32_status is not None

    # 2. Unsigned dummy .exe reports status="unsigned" (never trusted).
    fake_exe = tmp_path / "real_dir" / "unsigned_dummy.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"MZ" + b"\x00" * 128)
    fake_sig = verify_authenticode_signature(str(fake_exe))
    assert fake_sig.status in ("unsigned", "invalid")
    assert fake_sig.signer_subject is None
    assert fake_sig.signer_thumbprint_sha256 is None

    # 3. Real NTFS junction canonicalizes to identical target path.
    junction_dir = tmp_path / "junction_dir"
    res = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_dir), str(fake_exe.parent)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        pytest.skip(f"Could not create NTFS junction: {res.stderr.strip()}")
    c_direct = canonicalize_executable_path(str(fake_exe))
    c_junction = canonicalize_executable_path(str(junction_dir / "unsigned_dummy.exe"))
    assert c_direct.canonical_path == c_junction.canonical_path


def test_lnk_link_info_adversarial_validation() -> None:
    """PR #39 finding #4: reject invalid LinkInfoHeaderSize, header-pointing, overlapping, and truncated offsets."""
    base = bytearray(_build_synthetic_lnk(r"C:\Apps\game.exe"))
    li_start = 0x4C

    # 1. Invalid LinkInfoHeaderSize (0x20 is neither 0x1C nor >= 0x24).
    bad_hdr = bytearray(base)
    struct.pack_into("<I", bad_hdr, li_start + 0x04, 0x20)
    with pytest.raises(LnkParseError) as exc_info:
        parse_lnk_bytes(bytes(bad_hdr))
    assert exc_info.value.reason_code == "MALFORMED_LNK"

    # 2. LocalBasePathOffset pointing into LinkInfo header.
    hdr_ptr = bytearray(base)
    struct.pack_into("<I", hdr_ptr, li_start + 0x10, 0x04)
    with pytest.raises(LnkParseError):
        parse_lnk_bytes(bytes(hdr_ptr))

    # 3. Overlapping LocalBasePathUnicode and VolumeID.
    overlap = bytearray(base)
    vol_off = struct.unpack_from("<I", overlap, li_start + 0x0C)[0]
    struct.pack_into("<I", overlap, li_start + 0x1C, vol_off)
    with pytest.raises(LnkParseError):
        parse_lnk_bytes(bytes(overlap))

    # 4. Unaligned UTF-16 offset (odd offset).
    unaligned = bytearray(base)
    struct.pack_into("<I", unaligned, li_start + 0x1C, vol_off + 0x11)
    with pytest.raises(LnkParseError):
        parse_lnk_bytes(bytes(unaligned))

    # 5. Truncated ANSI/UTF-16 string (overwrite trailing NUL terminators).
    no_nul = bytearray(base)
    lbp_u_off = struct.unpack_from("<I", no_nul, li_start + 0x1C)[0]
    for i in range(li_start + lbp_u_off, len(no_nul)):
        no_nul[i] = 0x41
    with pytest.raises(LnkParseError):
        parse_lnk_bytes(bytes(no_nul))

    # 6. Flag VolumeIDAndLocalBasePath cleared -> do not read local path offsets.
    no_flag = bytearray(base)
    struct.pack_into("<I", no_flag, li_start + 0x08, 0)
    with pytest.raises(LnkParseError) as exc_info:
        parse_lnk_bytes(bytes(no_flag))
    assert exc_info.value.reason_code == "NO_LOCAL_TARGET"


def test_verified_no_signer_id_requires_content_hash_and_bound_thumbprint(tmp_path: Path) -> None:
    """PR #39 finding #2: verified-without-thumbprint never satisfies publisher-bound trust silently."""
    exe = tmp_path / "catalog_app.exe"
    exe.write_bytes(b"MZcatalog_v1")

    no_thumb = _FakeVerifier(
        default=SignatureVerificationResult("verified", "Some Name", None, 0, "no embedded thumbprint")
    )
    ident = build_application_identity(str(exe), verifier=no_thumb, compute_hash=True)
    # Downgraded explicitly to verified_no_signer_id with None signer fields!
    assert ident.signature_status == "verified_no_signer_id"
    assert ident.signer_subject is None
    assert ident.signer_thumbprint_sha256 is None

    # Same content hash matches; modified content fails; missing hash fails closed!
    assert verify_application_identity(ident, verifier=no_thumb, compute_hash=True).matched is True
    missing_hash = verify_application_identity(ident, verifier=no_thumb, compute_hash=False)
    assert missing_hash.matched is False and missing_hash.reason_code == "MISSING_SIGNER_AND_CONTENT_HASH"

    exe.write_bytes(b"MZcatalog_v2")
    changed = verify_application_identity(ident, verifier=no_thumb, compute_hash=True)
    assert changed.matched is False and changed.reason_code == "EXECUTABLE_CONTENT_CHANGED"

    # Legacy/corrupt verified identity lacking thumbprint MUST fail closed with MISSING_SIGNER_IDENTITY!
    from dataclasses import replace

    bad_verified = replace(ident, signature_status="verified", signer_thumbprint_sha256=None)
    res_bad = verify_application_identity(bad_verified, verifier=_FakeVerifier(), compute_hash=True)
    assert res_bad.matched is False and res_bad.reason_code == "MISSING_SIGNER_IDENTITY"
