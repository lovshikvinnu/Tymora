"""Strict RFC 8785 JSON Canonicalization Scheme (JCS) serializer.

Implements the exact Stage 3.3 D5 contract without external JCS dependencies:
- Object properties sorted strictly by UTF-16 code-unit order.
- Rejects unpaired UTF-16 surrogates in both keys and string values.
- Emits canonical string escaping and raw unescaped UTF-8 for valid Unicode.
- Does not escape forward slash ('/').
- Emits no insignificant whitespace.
- Rejects float, Decimal, NaN, and positive/negative infinity.
- Restricts integers strictly to -(2^53 - 1) through +(2^53 - 1).
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

JCS_INT_MAX = (2**53) - 1   #  9007199254740991
JCS_INT_MIN = -((2**53) - 1)  # -9007199254740991

_ESCAPES: dict[int, str] = {
    0x08: r"\b",
    0x09: r"\t",
    0x0A: r"\n",
    0x0C: r"\f",
    0x0D: r"\r",
    0x22: r"\"",
    0x5C: r"\\",
}


class JCSSerializationError(ValueError):
    """Raised when a value cannot be serialized under strict RFC 8785 JCS."""


def _encode_jcs_string(value: str) -> bytes:
    """Validate and serialize a Python str as an RFC 8785 canonical JSON string."""
    parts: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise JCSSerializationError(
                f"Unpaired UTF-16 surrogate U+{code:04X} is forbidden in RFC 8785 JCS."
            )
        escaped = _ESCAPES.get(code)
        if escaped is not None:
            parts.append(escaped)
        elif code < 0x20:
            parts.append(f"\\u{code:04x}")
        else:
            # Includes '/' (0x2F), which must NOT be escaped, and all valid Unicode.
            parts.append(ch)
    parts.append('"')
    try:
        return "".join(parts).encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise JCSSerializationError("String contains invalid Unicode sequence.") from exc


def _utf16_sort_key(key: str) -> bytes:
    """Return a byte key whose unsigned comparison equals UTF-16 code-unit ordering.

    Rejects unpaired UTF-16 surrogates before sorting so malformed keys always fail closed.
    """
    for ch in key:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise JCSSerializationError(
                f"Unpaired UTF-16 surrogate U+{code:04X} is forbidden in object key."
            )
    try:
        return key.encode("utf-16-be", errors="strict")
    except UnicodeEncodeError as exc:
        raise JCSSerializationError("Object key contains invalid Unicode sequence.") from exc


def _serialize(value: Any, out: list[bytes]) -> None:
    if value is None:
        out.append(b"null")
        return
    if isinstance(value, bool):
        out.append(b"true" if value else b"false")
        return
    if isinstance(value, int):
        if value < JCS_INT_MIN or value > JCS_INT_MAX:
            raise JCSSerializationError(
                f"Integer {value} is outside RFC 8785 safe bounds [{JCS_INT_MIN}, {JCS_INT_MAX}]."
            )
        out.append(str(value).encode("ascii"))
        return
    if isinstance(value, (float, Decimal)):
        raise JCSSerializationError(
            f"Type {type(value).__name__} is forbidden in Tymora RFC 8785 JCS signed payloads."
        )
    if isinstance(value, str):
        out.append(_encode_jcs_string(value))
        return
    if isinstance(value, (list, tuple)):
        out.append(b"[")
        for idx, item in enumerate(value):
            if idx:
                out.append(b",")
            _serialize(item, out)
        out.append(b"]")
        return
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value.keys()):
            raise JCSSerializationError("All JSON object keys must be strings.")
        sorted_items = sorted(value.items(), key=lambda item: _utf16_sort_key(item[0]))
        out.append(b"{")
        for idx, (k, v) in enumerate(sorted_items):
            if idx:
                out.append(b",")
            out.append(_encode_jcs_string(k))
            out.append(b":")
            _serialize(v, out)
        out.append(b"}")
        return
    raise JCSSerializationError(
        f"Unsupported type {type(value).__name__} for RFC 8785 JCS serialization."
    )


def canonicalize_jcs(value: Any) -> bytes:
    """Serialize *value* into canonical UTF-8 bytes per Tymora's RFC 8785 JCS profile."""
    out: list[bytes] = []
    _serialize(value, out)
    return b"".join(out)
