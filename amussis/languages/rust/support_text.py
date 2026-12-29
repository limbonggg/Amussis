"""Rust source text normalization and import/declaration extraction."""

from __future__ import annotations

import re

from amussis.languages.rust.support_strip import (  # noqa: F401
    _char_literal_end as _char_literal_end,
    _raw_string_prefix_length as _raw_string_prefix_length,
    _strip_rust_comments_impl as _strip_rust_comments_impl,
    mask_rust_string_literals_preserve_lines as mask_rust_string_literals_preserve_lines,
    strip_rust_comments as strip_rust_comments,
)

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


def _consume_mod_attr_line(line: str, attrs: list[str]) -> tuple[list[str], str]:
    inline_attrs = _ATTR_RE.findall(line)
    if not inline_attrs:
        return [], ""
    attrs.extend(inline_attrs)
    return attrs, _ATTR_RE.sub("", line).strip()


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
            attrs, line = _consume_mod_attr_line(line, attrs)
            if not line:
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


def _normalized_single_use_spec(spec: str) -> list[str]:
    normalized = _normalize_use_spec(spec)
    return [normalized] if normalized else []


def _expand_leaf_use_spec(spec: str) -> list[str]:
    leaf = re.split(r"\s+as\s+", spec, maxsplit=1)[0].strip()
    if not leaf:
        return []
    return _normalized_single_use_spec(leaf)


def _combine_use_part(prefix: str, part: str, suffix: str) -> str:
    combined = part if not prefix else f"{prefix}::{part}"
    if suffix:
        combined = f"{combined}{suffix}"
    return combined


def _expand_braced_use_spec(
    spec: str, open_index: int, close_index: int
) -> list[str]:
    prefix = spec[:open_index].rstrip(":")
    suffix = spec[close_index + 1 :].strip()
    inner = spec[open_index + 1 : close_index]
    expanded: list[str] = []
    for part in _split_top_level(inner):
        combined = _combine_use_part(prefix, part, suffix)
        expanded.extend(_expand_use_tree(combined))
    return expanded


def _expand_use_tree(spec: str) -> list[str]:
    spec = spec.strip()
    if not spec:
        return []

    # Aliases bind per brace item (`use foo::{bar as baz, qux};`), so the
    # `as` split must run inside the brace recursion, not before it: splitting
    # the whole spec first truncates `foo::{bar` and loses every later item.
    open_index = spec.find("{")
    if open_index != -1:
        close_index = _find_matching_brace(spec, open_index)
        if close_index is not None:
            return _expand_braced_use_spec(spec, open_index, close_index)
        return _normalized_single_use_spec(spec)
    return _expand_leaf_use_spec(spec)


def _split_top_level(text: str, delimiter: str = ",") -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(text):
        if text.startswith(("->", "=>"), index):
            current.extend(text[index : index + 2])
            index += 2
            continue
        char = text[index]
        index += 1
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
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
