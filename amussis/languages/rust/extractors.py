"""Rust extraction: function parsing and file discovery."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    body_digest,
    make_function_info,
)
from amussis.languages._framework.treesitter import (
    RUST_SPEC,
    GrammarUnavailable,
    is_available,
)
from amussis.languages._framework.treesitter.analysis.extractors import (
    ts_extract_functions,
)
from amussis.languages.rust._source_cache import read_rust_text
from amussis.languages.rust.support import (
    RUST_FILE_EXCLUSIONS,
    find_rust_files,
    normalize_rust_body,
)
from amussis.languages.rust.support_text import (
    _char_literal_end,
    _raw_string_prefix_length,
)


logger = logging.getLogger(__name__)
_FUNC_DECL_RE = re.compile(
    r"(?m)^[^\S\n]*"
    r"(?:(?:#\[[^\]]+\]\s*)*)"
    r"(?:(?:pub(?:\([^)]*\))?|async|const|unsafe|extern\s+\"[^\"]+\")\s+)*"
    r"fn\s+([A-Za-z_]\w*)"
    r"(?:<[^>{}]+>)?\s*\("
)


_DELIMITER_KINDS = {
    "(": (0, 1),
    ")": (0, -1),
    "[": (1, 1),
    "]": (1, -1),
    "{": (2, 1),
    "}": (2, -1),
    "<": (3, 1),
    ">": (3, -1),
}


def _split_top_level_commas(text: str) -> list[str]:
    """Split on commas that are not nested in (), [], {} or <>."""
    parts: list[str] = []
    current: list[str] = []
    depths = [0, 0, 0, 0]
    for char in text:
        update = _DELIMITER_KINDS.get(char)
        if update is not None:
            index, delta = update
            depths[index] = max(0, depths[index] + delta)
        if char == "," and not any(depths):
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def _top_level_colon(token: str) -> int:
    depth = 0
    for index, char in enumerate(token):
        if char in "([<{":
            depth += 1
        elif char in ")]>}":
            depth = max(0, depth - 1)
        elif char == ":" and depth == 0:
            return index
    return -1


def _normalize_param_token(token: str) -> str:
    # Parameter name precedes the first top-level colon (`y` in
    # `y: (i32, i32)`, `f` in `f: fn(i32) -> i32`); depth-aware splitting
    # above keeps commas inside tuple/fn-pointer/generic types intact.
    colon = _top_level_colon(token)
    if colon != -1:
        token = token[:colon].strip()
    return token.lstrip("&").removeprefix("mut ").strip()


def _is_param_name(token: str) -> bool:
    return token == "self" or bool(re.fullmatch(r"[A-Za-z_]\w*", token))


def _extract_params(raw_params: str) -> list[str]:
    names: list[str] = []
    for chunk in _split_top_level_commas(raw_params):
        token = chunk.strip()
        if not token:
            continue
        token = _normalize_param_token(token)
        if _is_param_name(token):
            names.append(token)
    return names


def _skip_line_comment(content: str, index: int) -> int:
    newline = content.find("\n", index)
    return len(content) if newline == -1 else newline


def _skip_block_comment(content: str, index: int) -> int:
    length = len(content)
    depth = 1
    cursor = index + 2
    while cursor + 1 < length and depth:
        if content.startswith("/*", cursor):
            depth += 1
            cursor += 2
            continue
        if content.startswith("*/", cursor):
            depth -= 1
            cursor += 2
            continue
        cursor += 1
    return cursor + 1 if depth == 0 else length


def _skip_comment(content: str, index: int) -> int | None:
    """Return index past a comment starting at ``index`` (nested blocks ok)."""
    if content.startswith("//", index):
        return _skip_line_comment(content, index)
    if content.startswith("/*", index):
        return _skip_block_comment(content, index)
    return None


def _skip_string_or_char(content: str, index: int) -> int | None:
    """Return index past a string/char literal at ``index``, or None.

    Char literals go through the lifetime-aware recognizer in
    ``support_text`` so a lifetime apostrophe (`&'static str`) never opens
    a phantom literal that swallows braces up to the next real quote.
    """
    length = len(content)
    char = content[index]
    if char == "'":
        end = _char_literal_end(content, index)
        return end
    raw = _raw_string_prefix_length(content, index)  # type: ignore[arg-type]
    if raw is not None:
        prefix_len, hash_count = raw
        cursor = index + prefix_len
        closing = '"' + "#" * hash_count
        found = content.find(closing, cursor)
        return length if found == -1 else found + len(closing)
    if char == '"':
        cursor = index + 1
        while cursor < length:
            if content[cursor] == "\\":
                cursor += 2
                continue
            if content[cursor] == '"':
                return cursor + 1
            cursor += 1
        return length
    return None


def _matching_delimiter(content: str, open_pos: int, opening: str, closing: str) -> int | None:
    depth = 0
    cursor = open_pos
    length = len(content)
    while cursor < length:
        skipped = _skip_comment(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        skipped = _skip_string_or_char(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        char = content[cursor]
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return cursor
        cursor += 1
    return None


def _find_body_start(content: str, position: int) -> int | None:
    """Return the first top-level `{` at/after ``position`` (body opener).

    ``position`` is just past the parameter list's closing ``)``, so depth
    starts at 0. Strings, chars (lifetime-aware), raw strings and comments
    are skipped, so a brace inside an attribute or a string in a signature
    cannot be mistaken for the body. A top-level `;` (trait declaration,
    no body) returns None.
    """
    depth = 0
    cursor = position
    length = len(content)
    while cursor < length:
        skipped = _skip_comment(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        skipped = _skip_string_or_char(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        char = content[cursor]
        if char in ("(", "["):
            depth += 1
        elif char in (")", "]"):
            depth = max(0, depth - 1)
        elif char == "{" and depth == 0:
            return cursor
        elif char == ";" and depth == 0:
            return None
        cursor += 1
    return None


def _find_matching_brace(content: str, open_pos: int) -> int | None:
    return _matching_delimiter(content, open_pos, "{", "}")


def extract_rust_functions(filepath: str) -> list[FunctionInfo]:
    """Extract Rust functions from one file using a regex fallback."""
    content = read_rust_text(filepath)
    if content is None:
        return []

    functions: list[FunctionInfo] = []
    for match in _FUNC_DECL_RE.finditer(content):
        params_open = match.end() - 1
        params_close = _matching_delimiter(content, params_open, "(", ")")
        if params_close is None:
            continue
        body_start = _find_body_start(content, params_close + 1)
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue

        start = match.start()
        start_line = content.count("\n", 0, start) + 1
        end_line = content.count("\n", 0, body_end) + 1
        body = content[start : body_end + 1]
        normalized = normalize_rust_body(body)
        # Short-function contract (see extract_functions): bodies under 3
        # normalized lines are excluded from duplicate hashing only. They
        # must still reach signature analysis via extract_all_rust_functions.
        if len(normalized.splitlines()) < 3:
            continue

        functions.append(
            make_function_info(
                name=match.group(1),
                file=resolve_path(filepath),
                start_line=start_line,
                end_line=end_line,
                body=body,
                normalized=normalized,
                body_hash=body_digest(normalized, size=12),
                params=_extract_params(content[params_open + 1 : params_close]),
            )
        )
    return functions


def extract_all_rust_functions(filepath: str) -> list[FunctionInfo]:
    """Extract every function in one file, including 1-2 line bodies.

    ``extract_rust_functions`` drops normalized bodies under 3 lines because
    duplicate detection must not hash trivial bodies. Signature analysis,
    however, needs short accessors (the most signature-sensitive Rust code).
    This variant keeps them: callers that feed signatures use it, callers
    that feed duplicate hashing keep the filtered contract above.
    """
    content = read_rust_text(filepath)
    if content is None:
        return []
    functions: list[FunctionInfo] = []
    for match in _FUNC_DECL_RE.finditer(content):
        params_open = match.end() - 1
        params_close = _matching_delimiter(content, params_open, "(", ")")
        if params_close is None:
            continue
        body_start = _find_body_start(content, params_close + 1)
        if body_start is None:
            continue
        body_end = _find_matching_brace(content, body_start)
        if body_end is None:
            continue
        start = match.start()
        body = content[start : body_end + 1]
        normalized = normalize_rust_body(body)
        functions.append(
            make_function_info(
                name=match.group(1),
                file=resolve_path(filepath),
                start_line=content.count("\n", 0, start) + 1,
                end_line=content.count("\n", 0, body_end) + 1,
                body=body,
                normalized=normalized,
                body_hash=body_digest(normalized, size=12),
                params=_extract_params(content[params_open + 1 : params_close]),
            )
        )
    return functions


def extract_signature_functions(path: Path) -> list[FunctionInfo]:
    """Path-level extractor for signature analysis (includes short bodies).

    Registered as ``extract_signature_functions`` on ``RustConfig`` so
    ``phase_signature`` prefers this over the duplicate-filtered
    ``extract_functions``: 1-2 line accessors are the most
    signature-sensitive Rust code and must not be invisible there.

    Scope (honest limitation): the tree-sitter extractor
    (``ts_extract_functions``) drops <3-line bodies for every consumer,
    so on tree-sitter installs this function returns the TS view
    unchanged — short accessors reach signatures only via the regex
    fallback (no-extras installs). Fixing the shared TS extractor is
    framework scope, outside this packet; documented in the w7 report.
    """
    file_list = find_rust_files(path)
    if not file_list:
        return []
    tree_sitter_functions = _extract_with_tree_sitter(path, file_list)
    if tree_sitter_functions is not None:
        return tree_sitter_functions
    functions: list[FunctionInfo] = []
    for filepath in file_list:
        functions.extend(extract_all_rust_functions(filepath))
    return functions


def extract_functions(path: Path) -> list[FunctionInfo]:
    """Extract all Rust functions below a directory path.

    Duplicate-detection contract: normalized bodies under 3 lines are
    excluded (see ``extract_rust_functions``). Signature analysis uses
    :func:`extract_signature_functions` instead, which keeps short bodies.
    """
    file_list = find_rust_files(path)
    if not file_list:
        return []

    tree_sitter_functions = _extract_with_tree_sitter(path, file_list)
    if tree_sitter_functions is not None:
        return tree_sitter_functions

    functions: list[FunctionInfo] = []
    for filepath in file_list:
        functions.extend(extract_rust_functions(filepath))
    return functions


def _extract_with_tree_sitter(
    path: Path,
    file_list: list[str],
) -> list[FunctionInfo] | None:
    """Attempt Tree-sitter extraction when the parser runtime is available.

    Returns None when the extras are absent or when the grammar cannot be
    initialised, both of which select the regex fallback. The grammar case is
    logged at warning: the fallback is a weaker view, and the difference must
    be visible rather than silently substituted. Any other error propagates --
    it is a bug inside extraction, not a degraded host.
    """
    if not is_available():
        return None
    try:
        return ts_extract_functions(path, RUST_SPEC, file_list)
    except GrammarUnavailable as error:
        logger.warning(
            "tree-sitter Rust extraction unavailable for grammar %s (%s); "
            "falling back to regex extraction",
            error.grammar,
            error.cause,
        )
        return None


__all__ = [
    "RUST_FILE_EXCLUSIONS",
    "extract_all_rust_functions",
    "extract_functions",
    "extract_rust_functions",
    "extract_signature_functions",
    "find_rust_files",
]
