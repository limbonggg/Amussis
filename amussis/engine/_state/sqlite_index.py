"""Surrogate-safe index text encoding and prefix bounds for SQLite state."""

from __future__ import annotations


def encode_index_text(value: str) -> str:
    out: list[str] = []
    for char in value:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif 0xD800 <= code <= 0xDFFF:
            out.append(f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


def _decode_escape(value: str, index: int) -> tuple[str, int] | None:
    length = len(value)
    if index + 1 < length and value[index + 1] == "\\":
        return "\\", index + 2
    if index + 5 < length and value[index + 1] == "u":
        raw = value[index + 2 : index + 6]
        try:
            code = int(raw, 16)
        except ValueError:
            return None
        if 0xD800 <= code <= 0xDFFF:
            return chr(code), index + 6
    return None


def decode_index_text(value: str) -> str:
    if "\\" not in value:
        return value
    out: list[str] = []
    index = 0
    length = len(value)
    while index < length:
        char = value[index]
        if char != "\\":
            out.append(char)
            index += 1
            continue
        decoded = _decode_escape(value, index)
        if decoded is not None:
            text, index = decoded
            out.append(text)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def prefix_upper_bound(prefix: str) -> str | None:
    trimmed = prefix.rstrip("\U0010ffff")
    if not trimmed:
        return None
    next_code = ord(trimmed[-1]) + 1
    if 0xD800 <= next_code <= 0xDFFF:
        next_code = 0xE000
    if next_code > 0x10FFFF:
        return None
    return trimmed[:-1] + chr(next_code)


__all__ = ["decode_index_text", "encode_index_text", "prefix_upper_bound"]
