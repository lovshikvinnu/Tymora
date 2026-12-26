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


def _read_c_string_ansi(buf: bytes, offset: int, *, min_offset: int) -> tuple[str, int]:
    """Read a NUL-terminated ANSI string starting at >= min_offset; return (text, end_exclusive)."""
    if offset < min_offset or offset >= len(buf):
        raise LnkParseError("MALFORMED_LNK", "ANSI string offset out of valid LinkInfo data range.")
    end = buf.find(b"\x00", offset)
    if end == -1:
        raise LnkParseError("MALFORMED_LNK", "Unterminated ANSI string in LinkInfo.")
    return _decode_ansi(buf[offset:end]), end + 1


def _read_c_string_utf16(buf: bytes, offset: int, *, min_offset: int) -> tuple[str, int]:
    """Read a double-NUL-terminated UTF-16LE string at >= min_offset; return (text, end_exclusive)."""
    if offset < min_offset or offset + 2 > len(buf):
        raise LnkParseError("MALFORMED_LNK", "Unicode string offset out of valid LinkInfo data range.")
    if (offset % 2) != 0:
        raise LnkParseError("MALFORMED_LNK", "Unicode string offset is not 2-byte aligned.")
    pos = offset
    while pos + 1 < len(buf):
        if buf[pos] == 0 and buf[pos + 1] == 0:
            return buf[offset:pos].decode("utf-16-le", errors="strict"), pos + 2
        pos += 2
    raise LnkParseError("MALFORMED_LNK", "Unterminated UTF-16 string in LinkInfo.")


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _parse_link_info(li: bytes) -> str | None:
    """Strictly validate MS-SHLLINK LinkInfo header, flags, offsets, alignment, and non-overlap."""
    li_size = len(li)
    if li_size < 0x1C:
        raise LnkParseError("MALFORMED_LNK", "LinkInfo block smaller than minimum header size (0x1C).")

    li_header_size = struct.unpack_from("<I", li, 0x04)[0]
    if li_header_size != 0x1C and li_header_size < 0x24:
        raise LnkParseError(
            "MALFORMED_LNK",
            f"Invalid LinkInfoHeaderSize 0x{li_header_size:X}; expected 0x1C or >= 0x24.",
        )
    if li_header_size > li_size:
        raise LnkParseError("MALFORMED_LNK", "LinkInfoHeaderSize exceeds LinkInfoSize.")

    li_flags = struct.unpack_from("<I", li, 0x08)[0]
    volume_id_off = struct.unpack_from("<I", li, 0x0C)[0]
    local_base_off = struct.unpack_from("<I", li, 0x10)[0]
    common_suffix_off = struct.unpack_from("<I", li, 0x18)[0]

    # Do not interpret local-path fields unless VolumeIDAndLocalBasePath is explicitly set.
    if not (li_flags & _VOLUME_ID_AND_LOCAL_BASE_PATH):
        return None

    spans: list[tuple[int, int]] = []

    # Validate VolumeID bounds if present (minimum VolumeID structure is 0x10 bytes).
    if volume_id_off < li_header_size or volume_id_off + 0x10 > li_size:
        raise LnkParseError("MALFORMED_LNK", "VolumeIDOffset out of valid LinkInfo range.")
    volume_id_size = struct.unpack_from("<I", li, volume_id_off)[0]
    if volume_id_size < 0x10 or volume_id_off + volume_id_size > li_size:
        raise LnkParseError("MALFORMED_LNK", "VolumeIDSize out of valid LinkInfo range.")
    vol_span = (volume_id_off, volume_id_off + volume_id_size)
    spans.append(vol_span)

    # Validate ANSI LocalBasePath (required when VolumeIDAndLocalBasePath is set).
    if local_base_off < li_header_size or local_base_off >= li_size:
        raise LnkParseError("MALFORMED_LNK", "LocalBasePathOffset out of valid LinkInfo range.")
    base_ansi, base_ansi_end = _read_c_string_ansi(li, local_base_off, min_offset=li_header_size)
    base_ansi_span = (local_base_off, base_ansi_end)
    if _spans_overlap(base_ansi_span, vol_span):
        raise LnkParseError("MALFORMED_LNK", "LocalBasePath overlaps VolumeID in LinkInfo.")
    spans.append(base_ansi_span)

    # Validate CommonPathSuffixOffset (ANSI) if non-zero.
    suffix_ansi = ""
    if common_suffix_off != 0:
        if common_suffix_off < li_header_size or common_suffix_off >= li_size:
            raise LnkParseError("MALFORMED_LNK", "CommonPathSuffixOffset out of valid LinkInfo range.")
        suffix_ansi, suf_ansi_end = _read_c_string_ansi(li, common_suffix_off, min_offset=li_header_size)
        suf_ansi_span = (common_suffix_off, suf_ansi_end)
        for prev in spans:
            if _spans_overlap(suf_ansi_span, prev):
                raise LnkParseError("MALFORMED_LNK", "CommonPathSuffix overlaps another LinkInfo field.")
        spans.append(suf_ansi_span)

    # Optional Unicode extensions when LinkInfoHeaderSize >= 0x24.
    base_u16: str | None = None
    suffix_u16: str | None = None
    if li_header_size >= 0x24:
        lbp_u_off = struct.unpack_from("<I", li, 0x1C)[0]
        cps_u_off = struct.unpack_from("<I", li, 0x20)[0]
        if lbp_u_off != 0:
            try:
                base_u16, base_u_end = _read_c_string_utf16(li, lbp_u_off, min_offset=li_header_size)
            except UnicodeDecodeError as exc:
                raise LnkParseError("MALFORMED_LNK", "Invalid UTF-16 LocalBasePathUnicode.") from exc
            u_span = (lbp_u_off, base_u_end)
            for prev in spans:
                if _spans_overlap(u_span, prev):
                    raise LnkParseError("MALFORMED_LNK", "LocalBasePathUnicode overlaps another LinkInfo field.")
            spans.append(u_span)
        if cps_u_off != 0:
            try:
                suffix_u16, suf_u_end = _read_c_string_utf16(li, cps_u_off, min_offset=li_header_size)
            except UnicodeDecodeError as exc:
                raise LnkParseError("MALFORMED_LNK", "Invalid UTF-16 CommonPathSuffixUnicode.") from exc
            su_span = (cps_u_off, suf_u_end)
            for prev in spans:
                if _spans_overlap(su_span, prev):
                    raise LnkParseError("MALFORMED_LNK", "CommonPathSuffixUnicode overlaps another LinkInfo field.")
            spans.append(su_span)

    base = base_u16 if base_u16 else base_ansi
    suffix = suffix_u16 if (suffix_u16 is not None and suffix_u16 != "") else suffix_ansi
    combined = (base + suffix).strip()
    if not combined:
        return None
    if any(ord(ch) < 32 for ch in combined):
        raise LnkParseError("MALFORMED_LNK", "Shortcut target contains control characters.")
    return combined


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
        target_from_info = _parse_link_info(li)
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
