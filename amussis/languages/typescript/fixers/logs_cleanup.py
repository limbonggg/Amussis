"""Cleanup helpers for the TypeScript debug logs fixer."""

from __future__ import annotations

import re
from collections.abc import Callable

from amussis.languages.typescript.fixers.initializer import (
    InitializerDisposition,
    as_expression_statement,
    classify_initializer,
)
from amussis.languages.typescript.fixers.logs_safety import (
    AsiJoinGuard,
    masked_lines as build_masked_lines,
    remaining_neighbors,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    BracelessControlIndex,
    extract_body_between_braces,
    find_balanced_end,
)

_DEBUG_COMMENT_RE = re.compile(
    r"(?:DEBUG|TEMP|LOG|TRACE|TODO\s*.*debug|HACK\s*.*log)", re.IGNORECASE
)

_VAR_DECL_RE = re.compile(r"^\s*(?:const|let|var)\s+(\w+)\s*=")
_IDENT_RE = re.compile(r"\b([a-zA-Z_$]\w*)\b")

_IGNORE_IDENTS = frozenset(
    [
        "console",
        "log",
        "warn",
        "info",
        "debug",
        "error",
        "const",
        "let",
        "var",
        "true",
        "false",
        "null",
        "undefined",
        "if",
        "else",
        "return",
        "function",
        "new",
        "this",
        "typeof",
        "length",
        "toString",
        "JSON",
        "stringify",
        "Date",
        "now",
        "Math",
        "Object",
        "Array",
        "String",
        "Number",
        "Boolean",
        "Map",
        "Set",
        "Promise",
        "Error",
    ]
)

_EMPTY_BLOCK_RE = re.compile(
    r"""
    ^(\s*)
    (?:
        (?:if|else\s+if)\s*\([^)]*\)\s*\{\s*\}
        | else\s*\{\s*\}
        | \}\s*else\s*\{\s*\}
    )
    \s*$
    """,
    re.VERBOSE,
)

_EMPTY_CALLBACK_RE = re.compile(
    r"""
    ^\s*
    (?:
        \.then\s*\(\s*\(?[^)]*\)?\s*=>\s*\{\s*\}\s*\)
        | \.catch\s*\(\s*\(?[^)]*\)?\s*=>\s*\{\s*\}\s*\)
    )
    \s*[;,]?\s*$
    """,
    re.VERBOSE,
)


def mark_orphaned_comments(lines: list[str], log_start: int, lines_to_remove: set[int]) -> None:
    """Mark up to 3 preceding comment lines as orphaned if debug-tagged."""
    for offset in range(1, 4):
        idx = log_start - offset
        if idx < 0:
            break
        if idx in lines_to_remove:
            continue
        prev = lines[idx].strip()
        if not prev.startswith("//"):
            break
        if _DEBUG_COMMENT_RE.search(prev):
            lines_to_remove.add(idx)


def find_dead_log_variables(
    lines: list[str],
    removed_indices: set[int],
    *,
    control_index: BracelessControlIndex | None = None,
    masked: list[str] | None = None,
    asi_guard: AsiJoinGuard | None = None,
) -> set[int]:
    """Find variable declarations that were only used in removed log lines.

    Only declarations whose initializer is a provably side-effect free
    literal are returned for removal.  A declaration whose initializer is a
    call is rewritten in place to a bare expression statement so the call
    survives; any other initializer (member access that may hit a getter,
    ``await``, ``++``/``--``, compound expressions) keeps its declaration.  A
    declaration that is the whole body of a braceless control header is
    also left untouched: removing or rewriting it would detach the guarded
    statement.  *control_index* may be a snapshot built from *lines* before
    any mutation; when omitted, one is built once here.
    """
    control_index, masked, asi_guard = _resolve_analysis_guards(
        lines, control_index, masked, asi_guard
    )

    referenced_in_logs = _referenced_identifiers(lines, removed_indices)
    if not referenced_in_logs:
        return set()

    decl_lines = _candidate_declarations(lines, removed_indices, referenced_in_logs)
    if not decl_lines:
        return set()

    dead, rewrites = _collect_dead_and_rewrites(
        lines, removed_indices, decl_lines, control_index
    )
    dead = _asi_safe_dead_declarations(dead, removed_indices, masked, asi_guard)

    for decl_idx, rewritten in rewrites.items():
        lines[decl_idx] = rewritten
    return dead


def _resolve_analysis_guards(
    lines: list[str],
    control_index: BracelessControlIndex | None,
    masked: list[str] | None,
    asi_guard: AsiJoinGuard | None,
) -> tuple[BracelessControlIndex, list[str], AsiJoinGuard]:
    """Build any analysis inputs that callers did not supply."""
    if control_index is None:
        control_index = BracelessControlIndex(lines)
    if masked is None:
        masked = build_masked_lines(lines)
    if asi_guard is None:
        asi_guard = AsiJoinGuard(lines, masked)
    return control_index, masked, asi_guard


def _line_identifiers(line: str) -> set[str]:
    """Return non-ignored identifiers mentioned on one line."""
    identifiers: set[str] = set()
    for match in _IDENT_RE.finditer(line):
        ident = match.group(1)
        if ident not in _IGNORE_IDENTS:
            identifiers.add(ident)
    return identifiers


def _referenced_identifiers(
    lines: list[str], removed_indices: set[int]
) -> set[str]:
    """Collect non-ignored identifiers mentioned on removed lines."""
    referenced: set[str] = set()
    for idx in removed_indices:
        if idx < len(lines):
            referenced.update(_line_identifiers(lines[idx]))
    return referenced


def _candidate_declarations(
    lines: list[str], removed_indices: set[int], referenced: set[str]
) -> dict[str, int]:
    """Map referenced variable names to their last surviving declaration line."""
    decl_lines: dict[str, int] = {}
    for idx, line in enumerate(lines):
        if idx in removed_indices:
            continue
        match = _VAR_DECL_RE.match(line)
        if match and match.group(1) in referenced:
            decl_lines[match.group(1)] = idx
    return decl_lines


def _identifier_used_elsewhere(
    lines: list[str], removed_indices: set[int], decl_idx: int, ident: str
) -> bool:
    """True when *ident* still appears on a line that will remain."""
    pattern = re.compile(r"\b" + re.escape(ident) + r"\b")
    for idx, line in enumerate(lines):
        if idx == decl_idx or idx in removed_indices:
            continue
        if pattern.search(line):
            return True
    return False


def _collect_dead_and_rewrites(
    lines: list[str],
    removed_indices: set[int],
    decl_lines: dict[str, int],
    control_index: BracelessControlIndex,
) -> tuple[set[int], dict[int, str]]:
    """Classify dead candidate declarations and plan initializer rewrites."""
    dead: set[int] = set()
    rewrites: dict[int, str] = {}
    for ident, decl_idx in decl_lines.items():
        if _identifier_used_elsewhere(lines, removed_indices, decl_idx, ident):
            continue
        if control_index.is_braceless(decl_idx):
            continue
        declaration = lines[decl_idx]
        match = _VAR_DECL_RE.match(declaration)
        if match is None:
            continue
        disposition = classify_initializer(declaration[match.end() :])
        if disposition is InitializerDisposition.REMOVABLE:
            dead.add(decl_idx)
        elif disposition is InitializerDisposition.REWRITE_AS_STATEMENT:
            rewrites[decl_idx] = as_expression_statement(declaration, match.end())
    return dead, rewrites


def _asi_safe_dead_declarations(
    dead: set[int],
    removed_indices: set[int],
    masked: list[str],
    asi_guard: AsiJoinGuard,
) -> set[int]:
    """Keep only dead declarations whose removal cannot trigger ASI joining."""
    kept_dead: set[int] = set()
    for idx in sorted(dead):
        prospective = set(removed_indices) | kept_dead | {idx}
        previous, following = remaining_neighbors(masked, prospective, idx, idx)
        if asi_guard.joins_across_asi(previous, following):
            continue
        kept_dead.add(idx)
    return kept_dead


def _next_nonblank_index(lines: list[str], start: int) -> int:
    """Return the first index at or after *start* with a non-blank line."""
    index = start
    while index < len(lines) and lines[index].strip() == "":
        index += 1
    return index


def _try_remove_empty_use_effect(
    lines: list[str], i: int, new_lines: list[str]
) -> int | None:
    """Remove empty useEffect(() => { }). Returns new index or None."""
    stripped = lines[i].strip()
    if not re.match(r"(?:React\.)?useEffect\s*\(\s*\(\s*\)\s*=>\s*\{", stripped):
        return None
    end = find_balanced_end(lines, i, track="all")
    if end is None:
        return None
    body = "".join(lines[i : end + 1])
    inner = extract_body_between_braces(body, search_after="=>")
    if inner is None or inner.strip() != "":
        return None
    if new_lines and new_lines[-1].strip().startswith("//"):
        new_lines.pop()
    return end + 1


def _try_remove_empty_callback(lines: list[str], i: int) -> int | None:
    """Remove single-line .then(() => { }) / .catch((e) => { })."""
    if _EMPTY_CALLBACK_RE.match(lines[i].strip()):
        return i + 1
    return None


def _try_remove_multiline_callback(lines: list[str], i: int) -> int | None:
    """Remove multi-line empty callback: someFunc(() => {\n})."""
    stripped = lines[i].strip()
    if not re.search(r"=>\s*\{\s*$", stripped):
        return None
    if not re.search(r"\(\s*(?:\([^)]*\))?\s*=>\s*\{\s*$", stripped):
        return None
    j = _next_nonblank_index(lines, i + 1)
    if j < len(lines) and lines[j].strip() in ("});", "},"):
        return j + 1
    return None


def _empty_block_closer_index(lines: list[str], i: int, stripped: str) -> int | None:
    """Return the closing-brace line index for an empty multi-line block."""
    if not stripped.endswith("{"):
        return None
    j = _next_nonblank_index(lines, i + 1)
    if j >= len(lines) or lines[j].strip() not in ("}", "});"):
        return None
    return j


def _followed_by_else(lines: list[str], start: int) -> bool:
    """True when the next non-blank line at or after *start* starts with else."""
    next_line_idx = _next_nonblank_index(lines, start)
    return (
        next_line_idx < len(lines)
        and lines[next_line_idx].strip().startswith("else")
    )


def _try_remove_multiline_block(
    lines: list[str], i: int, new_lines: list[str]
) -> int | None:
    """Remove multi-line empty if/else/else-if blocks."""
    line = lines[i]
    stripped = line.strip()
    j = _empty_block_closer_index(lines, i, stripped)
    if j is None:
        return None

    if re.match(r"\s*else\s*\{", stripped):
        return j + 1
    if re.match(r"\s*\}\s*else\s*\{", stripped):
        indent = line[: len(line) - len(line.lstrip())]
        new_lines.append(f"{indent}}}\n")
        return j + 1
    if re.match(r"\s*(?:if|else\s+if)\s*\(", stripped):
        return None if _followed_by_else(lines, j + 1) else j + 1
    return None


def _try_remove_single_empty_block(lines: list[str], i: int) -> int | None:
    """Remove single-line empty block (if/else/else-if with empty {})."""
    if _EMPTY_BLOCK_RE.match(lines[i].strip()):
        return i + 1
    return None


_BlockHandler = Callable[[list[str], int, list[str]], int | None]


def _empty_block_handlers() -> list[_BlockHandler]:
    """Build the ordered single-line empty-block removal handlers."""
    return [
        lambda src, idx, out: _try_remove_empty_use_effect(src, idx, out),
        lambda src, idx, _out: _try_remove_empty_callback(src, idx),
        lambda src, idx, _out: _try_remove_multiline_callback(src, idx),
        lambda src, idx, out: _try_remove_multiline_block(src, idx, out),
        lambda src, idx, _out: _try_remove_single_empty_block(src, idx),
    ]


def _first_block_removal(
    lines: list[str],
    i: int,
    new_lines: list[str],
    handlers: list[_BlockHandler],
) -> int | None:
    """Apply the first handler that removes a block at line *i*."""
    for handler in handlers:
        new_i = handler(lines, i, new_lines)
        if new_i is not None:
            return new_i
    return None


def _apply_empty_block_pass(
    lines: list[str], handlers: list[_BlockHandler]
) -> tuple[list[str], bool]:
    """Run one left-to-right empty-block removal pass."""
    changed = False
    new_lines: list[str] = []
    i = 0
    while i < len(lines):
        new_i = _first_block_removal(lines, i, new_lines, handlers)
        if new_i is None:
            new_lines.append(lines[i])
            i += 1
            continue
        changed = True
        i = new_i
    return new_lines, changed


def _collapse_consecutive_blank_lines(lines: list[str]) -> list[str]:
    """Drop repeated blank lines, keeping at most one in a row."""
    result: list[str] = []
    prev_blank = False
    for line in lines:
        is_blank = line.strip() == ""
        if is_blank and prev_blank:
            continue
        result.append(line)
        prev_blank = is_blank
    return result


def remove_empty_blocks(lines: list[str]) -> list[str]:
    """Remove empty blocks left behind after log removal."""
    handlers = _empty_block_handlers()
    changed = True
    while changed:
        lines, changed = _apply_empty_block_pass(lines, handlers)
    return _collapse_consecutive_blank_lines(lines)


__all__ = ["find_dead_log_variables", "mark_orphaned_comments", "remove_empty_blocks"]
