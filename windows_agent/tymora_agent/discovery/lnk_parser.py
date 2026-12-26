"""Pure-Python, bounds-checked MS-SHLLINK (.lnk) target parser (Slice L).

Never executes the shortcut target and never probes network UNC paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

MAX_LNK_BYTES = 256 * 1024  # 256 KiB bound
_SHELL_LINK_HEADER_SIZE = 0x4C
_SHELL_LINK_CLSID = bytes.fromhex("0114020000000000c000000000000046")

_HAS_LINK_TARGET_ID_LIST = 0x0001
_HAS_LINK_INFO = 0x0002
_HAS_NAME = 0x0004
_HAS_RELATIVE_PATH = 0x0008
_IS_UNICODE = 0x0080

_VOLUME_ID_AND_LOCAL_BASE_PATH = 0x0001


class LnkParseError(ValueError):
    """Raised when a .lnk shortcut file is malformed, oversized, or unsupported."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class ParsedShortcut:
    target_path: str
    description: str | None = None


def _read_c_string_ansi(buf: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(buf):
        raise LnkParseError("MALFORMED_LNK", "ANSI string offset out of bounds.")
    end = buf.find(b"\x00", offset)
    if end == -1:
        raise LnkParseError("MALFORMED_LNK", "Unterminated ANSI string in .lnk.")
    return buf[offset:end].decode("mbcs" if hasattr(bytes, "decode") else "latin-1", errors="replace")


def _read_c_string_utf16(buf: bytes, offset: int) -> str:
    if offset < 0 or offset + 2 > len(buf):
        raise LnkParseError("MALFORMED_LNK", "Unicode string offset out of bounds.")
    pos = offset
    while pos + 1 < len(buf):
        if buf[pos] == 0 and buf[pos + 1] == 0:
            return buf[offset:pos].decode("utf-16-le", errors="replace")
        pos += 2
    raise LnkParseError("MALFORMED_LNK", "Unterminated UTF-16 string in .lnk.")


def _decode_ansi(raw: bytes) -> str:
    try:
        return raw.decode("mbcs", errors="replace")
    except LookupError:
        return raw.decode("latin-1", errors="replace")


def _read_string_data(data: bytes, pos: int, is_unicode: bool) -> tuple[str, int]:
    if pos + 2 > len(data):
        raise LnkParseError("MALFORMED_LNK", "Truncated StringData length in .lnk.")
    char_count = struct.unpack_from("<H", data, pos)[0]
    pos += 2
    byte_len = char_count * (2 if is_unicode else 1)
    if pos + byte_len > len(data):
        raise LnkParseError("MALFORMED_LNK", "Truncated StringData content in .lnk.")
    raw = data[pos : pos + byte_len]
    text = raw.decode("utf-16-le", errors="replace") if is_unicode else _decode_ansi(raw)
    return text, pos + byte_len


def parse_lnk_bytes(data: bytes, *, shortcut_dir: Path | None = None) -> ParsedShortcut:
    """Safely parse target executable path from raw MS-SHLLINK bytes."""
    if not isinstance(data, (bytes, bytearray)):
        raise LnkParseError("MALFORMED_LNK", "Shortcut input must be bytes.")
    raw = bytes(data)
    if len(raw) > MAX_LNK_BYTES:
        raise LnkParseError("LNK_TOO_LARGE", "Shortcut file exceeds maximum allowed size.")
    if len(raw) < _SHELL_LINK_HEADER_SIZE:
        raise LnkParseError("MALFORMED_LNK", "Shortcut file is truncated before header end.")

    header_size = struct.unpack_from("<I", raw, 0)[0]
    if header_size != _SHELL_LINK_HEADER_SIZE:
        raise LnkParseError("MALFORMED_LNK", "Invalid ShellLink header size.")
    clsid = raw[4:20]
    if clsid != _SHELL_LINK_CLSID:
        raise LnkParseError("MALFORMED_LNK", "Invalid ShellLink CLSID.")

    flags = struct.unpack_from("<I", raw, 0x14)[0]
    is_unicode = bool(flags & _IS_UNICODE)
    pos = _SHELL_LINK_HEADER_SIZE

    if flags & _HAS_LINK_TARGET_ID_LIST:
        if pos + 2 > len(raw):
            raise LnkParseError("MALFORMED_LNK", "Truncated LinkTargetIDList size.")
        id_list_size = struct.unpack_from("<H", raw, pos)[0]
        pos += 2 + id_list_size
        if pos > len(raw):
            raise LnkParseError("MALFORMED_LNK", "LinkTargetIDList extends beyond EOF.")

    target_from_info: str | None = None
    if flags & _HAS_LINK_INFO:
        if pos + 4 > len(raw):
            raise LnkParseError("MALFORMED_LNK", "Truncated LinkInfo size.")
        link_info_size = struct.unpack_from("<I", raw, pos)[0]
        if link_info_size < 0x1C or pos + link_info_size > len(raw):
            raise LnkParseError("MALFORMED_LNK", "Invalid LinkInfo block bounds.")
        li = raw[pos : pos + link_info_size]
        li_header_size = struct.unpack_from("<I", li, 0x04)[0]
        li_flags = struct.unpack_from("<I", li, 0x08)[0]
        if li_flags & _VOLUME_ID_AND_LOCAL_BASE_PATH:
            local_base_off = struct.unpack_from("<I", li, 0x10)[0]
            common_suffix_off = struct.unpack_from("<I", li, 0x18)[0]
            base_path: str | None = None
            suffix = ""
            if li_header_size >= 0x24 and len(li) >= 0x24:
                lbp_u_off = struct.unpack_from("<I", li, 0x1C)[0]
                cps_u_off = struct.unpack_from("<I", li, 0x20)[0]
                if lbp_u_off:
                    base_path = _read_c_string_utf16(li, lbp_u_off)
                if cps_u_off:
                    suffix = _read_c_string_utf16(li, cps_u_off)
            if base_path is None and local_base_off:
                base_end = li.find(b"\x00", local_base_off)
                if base_end == -1 or local_base_off >= len(li):
                    raise LnkParseError("MALFORMED_LNK", "Invalid LocalBasePath offset.")
                base_path = _decode_ansi(li[local_base_off:base_end])
            if not suffix and common_suffix_off and common_suffix_off < len(li):
                suf_end = li.find(b"\x00", common_suffix_off)
                if suf_end != -1:
                    suffix = _decode_ansi(li[common_suffix_off:suf_end])
            if base_path:
                target_from_info = base_path + suffix
        pos += link_info_size

    description: str | None = None
    if flags & _HAS_NAME and pos < len(raw):
        description, pos = _read_string_data(raw, pos, is_unicode)
    relative_path: str | None = None
    if flags & _HAS_RELATIVE_PATH and pos < len(raw):
        relative_path, pos = _read_string_data(raw, pos, is_unicode)

    if target_from_info:
        return ParsedShortcut(target_path=target_from_info, description=description)
    if relative_path and shortcut_dir is not None:
        return ParsedShortcut(
            target_path=str((shortcut_dir / relative_path).resolve(strict=False)),
            description=description,
        )
    raise LnkParseError("NO_LOCAL_TARGET", "Shortcut does not expose a supported local executable target.")


def parse_lnk_file(path: Path) -> ParsedShortcut:
    """Read and parse a ``.lnk`` file with bounded size and zero target execution."""
    try:
        st = path.stat()
    except PermissionError as exc:
        raise LnkParseError("ACCESS_DENIED", "Shortcut file is inaccessible.") from exc
    except OSError as exc:
        raise LnkParseError("PATH_NOT_FOUND", "Shortcut file could not be inspected.") from exc
    if st.st_size > MAX_LNK_BYTES:
        raise LnkParseError("LNK_TOO_LARGE", "Shortcut file exceeds maximum allowed size.")
    try:
        data = path.read_bytes()
    except PermissionError as exc:
        raise LnkParseError("ACCESS_DENIED", "Shortcut file could not be read.") from exc
    except OSError as exc:
        raise LnkParseError("MALFORMED_LNK", "Shortcut file read failed.") from exc
    return parse_lnk_bytes(data, shortcut_dir=path.parent)
