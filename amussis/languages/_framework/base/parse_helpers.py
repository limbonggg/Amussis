"""Shared text-parsing and function-record helpers for language plugins."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

from amussis.engine.detectors.base import FunctionInfo


def find_matching_brace(content: str, open_pos: int) -> int | None:
    """Return index of matching '}' for a '{' at ``open_pos``."""
    depth = 0
    in_string: str | None = None
    escape = False
    i = open_pos
    length = len(content)
    while i < length:
        ch = content[i]
        if in_string:
            if escape:
                escape = False
                i += 1
                continue
            if ch == "\\":
                escape = True
                i += 1
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_string = ch
            i += 1
            continue
        if ch == "/" and i + 1 < length and content[i + 1] == "*":
            i += 2
            while i + 1 < length:
                if content[i] == "*" and content[i + 1] == "/":
                    i += 2
                    break
                i += 1
            continue
        if ch == "/" and i + 1 < length and content[i + 1] == "/":
            i += 2
            while i < length and content[i] != "\n":
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def collapse_body_lines(text: str) -> str:
    """Strip indentation from every line and drop blank lines."""
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def iter_param_tokens(raw_params: str) -> Iterator[str]:
    """Yield comma-separated parameter chunks with default values removed."""
    for chunk in raw_params.split(","):
        token = chunk.strip().split("=")[0].strip()
        if token:
            yield token


def body_digest(normalized: str, size: int | None) -> str:
    """Return the md5 hex digest of a normalized body, truncated to ``size`` chars.

    ``size=None`` keeps the full 32-character digest.
    """
    digest = hashlib.md5(
        normalized.encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    return digest if size is None else digest[:size]


def make_function_info(
    *,
    name: str,
    file: str,
    start_line: int,
    end_line: int,
    body: str,
    normalized: str,
    body_hash: str,
    params: list[str],
) -> FunctionInfo:
    """Build a FunctionInfo whose loc spans the start and end lines."""
    return FunctionInfo(
        name=name,
        file=file,
        line=start_line,
        end_line=end_line,
        loc=max(1, end_line - start_line + 1),
        body=body,
        normalized=normalized,
        body_hash=body_hash,
        params=params,
    )


__all__ = [
    "body_digest",
    "collapse_body_lines",
    "find_matching_brace",
    "iter_param_tokens",
    "make_function_info",
]
