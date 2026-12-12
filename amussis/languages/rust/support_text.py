"""Rust source text normalization and import/declaration extraction."""

from __future__ import annotations

import re
from collections.abc import Sequence

USE_STATEMENT_RE = re.compile(r"(?m)^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);")

PUB_USE_STATEMENT_RE = re.compile(r"(?m)^\s*pub(?:\([^)]*\))?\s+use\s+([^;]+);")

_MOD_LINE_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)\s*;")

_ATTR_RE = re.compile(r"#\[[^\]]+\]")

_PATH_ATTR_RE = re.compile(r'#\s*\[\s*path\s*=\s*"([^"\n]+)"\s*\]')

_INCLUDE_FILE_RE = re.compile(
    r'(?m)^\s*include!\s*\(\s*"([^"\n]+\.rs)"\s*\)\s*;'
)

_PUBLIC_ITEM_RE = re.compile(r"(?m)^\s*pub\s+(?:struct|enum|trait|type|fn|mod)\s+")

_RUST_LOG_RE = re.compile(r"^\s*(?:println!|eprintln!|dbg!|tracing::)", re.MULTILINE)


def strip_rust_comments(content: str, *, preserve_lines: bool = False) -> str:
    """Strip Rust line/block comments while preserving literals best-effort."""
    return _strip_rust_comments_impl(content, preserve_lines=preserve_lines)


def _strip_rust_comments_impl(text: str, *, preserve_lines: bool) -> str:
    """Strip Rust comments without treating Markdown backticks as string delimiters."""
    result: list[str] = []
    i = 0
    in_str: str | None = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < len(text):
                result.append(text[i : i + 2])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            result.append(ch)
            i += 1
            continue


        if ch == "'":
            char_end = _char_literal_end(text, i)
            if char_end is not None:
                result.append(text[i:char_end])
                i = char_end
                continue
        if ch == '"':
            in_str = ch
            result.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < len(text):
            next_char = text[i + 1]
            if next_char == "/":
                if preserve_lines:
                    while i < len(text) and text[i] != "\n":
                        result.append(" ")
                        i += 1
                else:
                    while i < len(text) and text[i] != "\n":
                        i += 1
                continue
            if next_char == "*":
                if preserve_lines:
                    result.extend((" ", " "))
                i += 2
                while i < len(text):
                    if text[i] == "*" and i + 1 < len(text) and text[i + 1] == "/":
                        if preserve_lines:
                            result.extend((" ", " "))
                        i += 2
                        break
                    if preserve_lines:
                        result.append("\n" if text[i] == "\n" else " ")
                    i += 1
                continue

        result.append(ch)
        i += 1
    return "".join(result)


def _shared_stripped(content: str) -> str:
    """Comment-stripped view shared via the content-identity cache."""
    from amussis.languages.rust._source_cache import stripped_of

    return stripped_of(content)


def _shared_masked_views(content: str) -> tuple[str, str]:
    """(stripped_preserve_lines, masked) shared via the content cache."""
    from amussis.languages.rust._source_cache import masked_views_of

    return masked_views_of(content)


def normalize_rust_body(body: str) -> str:
    """Normalize a Rust function body for duplicate detection."""
    stripped = _shared_stripped(body)
    lines = []
    for raw_line in stripped.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _RUST_LOG_RE.match(line):
            continue
        lines.append(line)
    return "\n".join(lines)


def has_public_api_markers(content: str) -> bool:
    """Return True when a file exposes public API surface."""
    return bool(_PUBLIC_ITEM_RE.search(_shared_stripped(content)))


def iter_mod_declarations(content: str) -> list[str]:
    """Return `mod foo;` declarations from a file."""
    return [name for name, _ in iter_mod_targets(content)]


def iter_mod_targets(
    content: str, *, stripped: str | None = None
) -> list[tuple[str, str | None]]:
    """Return `mod foo;` declarations plus optional `#[path = ...]` overrides.

    Pass a precomputed comment-stripped view (``stripped=``) to share one
    strip across the mod/use/include iterators in dep-graph building.
    """
    if stripped is None:
        stripped = _shared_stripped(content)
    declarations: list[tuple[str, str | None]] = []
    attrs: list[str] = []
    for raw_line in stripped.splitlines():
        line = raw_line.strip()
        if not line:
            attrs = []
            continue

        if line.startswith("#["):
            inline_attrs = _ATTR_RE.findall(line)
            if inline_attrs:
                attrs.extend(inline_attrs)
                line = _ATTR_RE.sub("", line).strip()
                if not line:
                    continue
            else:
                attrs = []
                continue

        match = _MOD_LINE_RE.match(line)
        if match:
            declarations.append((match.group(1), _path_override_from_attrs(attrs)))
        attrs = []
    return declarations


def iter_use_specs(
    content: str, *, stripped: str | None = None, masked: str | None = None
) -> list[str]:
    """Return normalized Rust `use` / `pub use` specs from a file."""
    return _iter_use_specs_with_pattern(
        content, USE_STATEMENT_RE, stripped=stripped, masked=masked
    )


def iter_include_files(content: str, *, stripped: str | None = None) -> list[str]:
    """Return literal Rust source files textually owned through ``include!``."""
    if stripped is None:
        stripped = _shared_stripped(content)
    return _INCLUDE_FILE_RE.findall(stripped)


def iter_pub_use_specs(content: str) -> list[str]:
    """Return normalized `pub use` specs from a file."""
    return _iter_use_specs_with_pattern(content, PUB_USE_STATEMENT_RE)


def _iter_use_specs_with_pattern(
    content: str,
    pattern: re.Pattern[str],
    *,
    stripped: str | None = None,
    masked: str | None = None,
) -> list[str]:
    """Extract `use` specs while ignoring string-literal contents.

    Rust files can contain natural-language strings (for example JSON tool
    descriptions) with lines that begin with "use ...". We mask string literal
    content before regex matching so import extraction only sees real code.
    ``stripped``/``masked`` let dep-graph building share one strip+mask
    across all three iterators instead of recomputing per iterator.
    """
    if stripped is None or masked is None:
        shared_stripped, shared_masked = _shared_masked_views(content)
        if stripped is None:
            stripped = shared_stripped
        if masked is None:
            masked = shared_masked
    specs: list[str] = []
    for match in pattern.finditer(masked):
        start, end = match.span(1)
        specs.extend(_expand_use_tree(stripped[start:end]))
    return specs


def mask_rust_string_literals_preserve_lines(content: str) -> str:
    """Replace string/char literal contents with spaces, preserving newlines."""
    chars = list(content)
    result = chars[:]
    length = len(chars)
    i = 0
    in_normal_string = False
    raw_hash_count: int | None = None
    while i < length:
        ch = chars[i]

        if raw_hash_count is not None:
            if ch == '"':
                if raw_hash_count == 0:
                    result[i] = " "
                    raw_hash_count = None
                    i += 1
                    continue
                hash_count = raw_hash_count
                hashes = "#" * hash_count
                if content.startswith(hashes, i + 1):
                    result[i] = " "
                    for j in range(i + 1, i + 1 + hash_count):
                        result[j] = " "
                    raw_hash_count = None
                    i += 1 + hash_count
                    continue
            result[i] = "\n" if ch == "\n" else " "
            i += 1
            continue

        if in_normal_string:
            if ch == "\\" and i + 1 < length:
                result[i] = " "
                result[i + 1] = "\n" if chars[i + 1] == "\n" else " "
                i += 2
                continue
            result[i] = "\n" if ch == "\n" else " "
            if ch == '"':
                in_normal_string = False
            i += 1
            continue

        if ch == "'":
            char_end = _char_literal_end(chars, i)
            if char_end is not None:
                for j in range(i, char_end):
                    result[j] = "\n" if chars[j] == "\n" else " "
                i = char_end
                continue

        if ch == "b" and i + 1 < length and chars[i + 1] == "'":
            char_end = _char_literal_end(chars, i + 1)
            if char_end is not None:
                for j in range(i, char_end):
                    result[j] = "\n" if chars[j] == "\n" else " "
                i = char_end
                continue

        raw_prefix = _raw_string_prefix_length(chars, i)
        if raw_prefix is not None:
            prefix_len, hashes = raw_prefix
            for j in range(i, i + prefix_len):
                result[j] = " "
            raw_hash_count = hashes
            i += prefix_len
            continue

        if ch == '"':
            result[i] = " "
            in_normal_string = True
            i += 1
            continue

        if ch == "b" and i + 1 < length and chars[i + 1] == '"':
            result[i] = " "
            result[i + 1] = " "
            in_normal_string = True
            i += 2
            continue

        i += 1
    return "".join(result)


def _char_literal_end(chars: Sequence[str], start: int) -> int | None:
    """Return the index just past a char literal starting at ``start``.

    ``start`` must point at the opening ``'``. Returns ``None`` when the
    quote does not open a char literal (for example a lifetime such as
    ``'a``), so callers can leave lifetimes untouched. Handles escapes
    including ``\\'``, ``\\xNN``, and ``\\u{...}``.
    """
    hex_digits = "0123456789abcdefABCDEF"
    length = len(chars)
    i = start + 1
    if i >= length:
        return None
    if chars[i] == "\\":
        if i + 1 >= length:
            return None
        escape = chars[i + 1]
        if escape == "u":
            if i + 2 >= length or chars[i + 2] != "{":
                return None
            j = i + 3
            while j < length and chars[j] != "}":
                if chars[j] not in hex_digits:
                    return None
                j += 1
            if j >= length or j == i + 3:
                return None
            return j + 2 if j + 1 < length and chars[j + 1] == "'" else None
        if escape == "x":
            if i + 3 >= length:
                return None
            if chars[i + 2] not in hex_digits or chars[i + 3] not in hex_digits:
                return None
            return i + 5 if i + 4 < length and chars[i + 4] == "'" else None
        return i + 3 if i + 2 < length and chars[i + 2] == "'" else None
    if chars[i] in ("'", "\n"):
        return None
    return i + 2 if i + 1 < length and chars[i + 1] == "'" else None


def _raw_string_prefix_length(chars: list[str], index: int) -> tuple[int, int] | None:
    """Return (prefix_length, hash_count) for raw string prefixes at index."""
    length = len(chars)
    j = index
    if chars[j] == "b":
        j += 1
        if j >= length:
            return None
    if chars[j] != "r":
        return None
    j += 1
    hash_count = 0
    while j < length and chars[j] == "#":
        hash_count += 1
        j += 1
    if j >= length or chars[j] != '"':
        return None
    return (j - index + 1, hash_count)


def _expand_use_tree(spec: str) -> list[str]:
    spec = spec.strip()
    if not spec:
        return []

    # Aliases bind per brace item (`use foo::{bar as baz, qux};`), so the
    # `as` split must run inside the brace recursion, not before it: splitting
    # the whole spec first truncates `foo::{bar` and loses every later item.
    open_index = spec.find("{")
    if open_index == -1:
        spec = re.split(r"\s+as\s+", spec, maxsplit=1)[0].strip()
        if not spec:
            return []
        normalized = _normalize_use_spec(spec)
        return [normalized] if normalized else []

    close_index = _find_matching_brace(spec, open_index)
    if close_index is None:
        normalized = _normalize_use_spec(spec)
        return [normalized] if normalized else []

    prefix = spec[:open_index].rstrip(":")
    suffix = spec[close_index + 1 :].strip()
    inner = spec[open_index + 1 : close_index]
    expanded: list[str] = []
    for part in _split_top_level(inner):
        combined = part if not prefix else f"{prefix}::{part}"
        if suffix:
            combined = f"{combined}{suffix}"
        expanded.extend(_expand_use_tree(combined))
    return expanded


def _split_top_level(text: str, delimiter: str = ",") -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for char in text:
        if char in "{([":
            depth += 1
        elif char in "})]":
            depth = max(0, depth - 1)
        if char == delimiter and depth == 0:
            part = "".join(current).strip()
            if part:
                parts.append(part)
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _find_matching_brace(text: str, start_index: int) -> int | None:
    depth = 0
    for index in range(start_index, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _normalize_use_spec(spec: str) -> str | None:
    normalized = spec.strip().replace(" ", "")
    if not normalized:
        return None
    normalized = normalized.removeprefix("::")
    normalized = normalized.replace("::{self}", "")
    normalized = normalized.replace("::self", "")
    normalized = normalized.replace("::*", "")
    normalized = normalized.strip(":")
    return normalized or None


def _path_override_from_attrs(attrs: list[str]) -> str | None:
    for attr in reversed(attrs):
        match = _PATH_ATTR_RE.search(attr)
        if match:
            value = match.group(1).strip()
            if value:
                return value
    return None
