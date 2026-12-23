"""Cleanup helpers for the TypeScript debug logs fixer."""

from __future__ import annotations

import re
from enum import Enum

from amussis.languages.typescript.fixers.syntax_scan import (
    _mask_code,
    extract_body_between_braces,
    find_balanced_end,
    is_braceless_control_body,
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

_AWAIT_RE = re.compile(r"\bawait\b")
_NEW_RE = re.compile(r"\bnew\b")
# A `(` that follows an identifier, a closing bracket or a member dot is a
# call; a grouping parenthesis is preceded by an operator or starts the text.
_CALL_RE = re.compile(r"[\w$\].)]\s*\(")
# Initializers starting like these cannot become a bare expression statement:
# they would parse as a block, a declaration or JSX instead.
_NOT_A_STATEMENT_RE = re.compile(r"(?:\{|<|(?:async\s+)?function\b|class\b)")
_NUM_DIGITS = r"[0-9](?:_?[0-9])*"
_DEC_INT = r"(?:0|[1-9](?:_?[0-9])*)"
_NUMERIC_LITERAL_RE = re.compile(
    rf"(?:"
    rf"0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*n?"
    rf"|0[bB][01](?:_?[01])*n?"
    rf"|0[oO][0-7](?:_?[0-7])*n?"
    rf"|{_DEC_INT}n"
    rf"|{_DEC_INT}(?:\.(?:{_NUM_DIGITS})?)?(?:[eE][+-]?{_NUM_DIGITS})?"
    rf"|\.{_NUM_DIGITS}(?:[eE][+-]?{_NUM_DIGITS})?"
    rf")"
)


class InitializerDisposition(Enum):
    """What a fixer may do with a variable declaration's initializer."""

    REMOVABLE = "removable"
    REWRITE_AS_STATEMENT = "rewrite_as_statement"
    KEEP = "keep"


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


def _has_top_level_comma(expr: str) -> bool:
    depth = 0
    for char in expr:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            return True
    return False


def _is_pure_expression(expr: str) -> bool:
    """True only for literals whose evaluation has no observable effect."""
    if expr in {"true", "false", "null", "undefined"} or expr == "_lit":
        return True
    return _NUMERIC_LITERAL_RE.fullmatch(expr) is not None


def classify_initializer(text: str) -> InitializerDisposition:
    """Classify a declaration initializer for safe removal of its declaration.

    ``REMOVABLE`` requires the initializer to be provably side-effect free,
    which is restricted to literals: string/number/template literals and
    the keywords ``true``, ``false``, ``null`` and ``undefined``.  Bare
    identifiers are ``KEEP`` because reading one can invoke a global
    accessor or throw (``ReferenceError``/TDZ).  ``REWRITE_AS_STATEMENT``
    is returned for a call, whose effect must be kept by turning the
    declaration into a bare expression statement.  ``KEEP`` covers
    everything else that cannot be proven safe: member access (a getter may
    run), ``await``, ``++``/``--`` and compound expressions.
    """
    scan = _mask_code(text)
    if scan.open_block_comment:
        # The comment continues onto later lines: dropping the declaration
        # line would orphan the rest of the comment.
        return InitializerDisposition.KEEP
    if scan.tagged_template or scan.template_interpolation:
        return InitializerDisposition.KEEP
    masked = scan.text
    if "/" in masked:
        # Division and regex literals can both run user code.
        return InitializerDisposition.KEEP
    code = masked.rstrip()
    if not code.endswith(";"):
        # Not a complete single-line statement: the initializer continues.
        return InitializerDisposition.KEEP
    expr = code[:-1].strip()
    if not expr:
        return InitializerDisposition.KEEP
    if ";" in expr:
        # Another statement shares the declaration's line: removing or
        # rewriting the declaration would drop that statement or a binding
        # it still reads.
        return InitializerDisposition.KEEP
    if _AWAIT_RE.search(expr) or "++" in expr or "--" in expr:
        return InitializerDisposition.KEEP
    if _has_top_level_comma(expr):
        # Several declarators share the line: rewriting would drop one.
        return InitializerDisposition.KEEP
    if _CALL_RE.search(expr) or _NEW_RE.search(expr):
        if _NOT_A_STATEMENT_RE.match(expr):
            return InitializerDisposition.KEEP
        return InitializerDisposition.REWRITE_AS_STATEMENT
    if _is_pure_expression(expr):
        return InitializerDisposition.REMOVABLE
    return InitializerDisposition.KEEP


def _as_expression_statement(line: str, prefix_end: int) -> str:
    """Drop a declaration prefix, keeping the initializer as a statement."""
    indent = line[: len(line) - len(line.lstrip())]
    ending = line[len(line.rstrip("\r\n")) :]
    statement = line[prefix_end:].rstrip("\r\n").lstrip()
    # A leading `;` keeps ASI from joining the previous no-semicolon line.
    return f"{indent};{statement}{ending}"


def find_dead_log_variables(lines: list[str], removed_indices: set[int]) -> set[int]:
    """Find variable declarations that were only used in removed log lines.

    Only declarations whose initializer is a provably side-effect free
    literal are returned for removal.  A declaration whose initializer is a
    call is rewritten in place to a bare expression statement so the call
    survives; any other initializer (member access that may hit a getter,
    ``await``, ``++``/``--``, compound expressions) keeps its declaration.  A
    declaration that is the whole body of a braceless control header is
    also left untouched: removing or rewriting it would detach the guarded
    statement.
    """
    referenced_in_logs: set[str] = set()
    for idx in removed_indices:
        if idx < len(lines):
            for match in _IDENT_RE.finditer(lines[idx]):
                ident = match.group(1)
                if ident not in _IGNORE_IDENTS:
                    referenced_in_logs.add(ident)

    if not referenced_in_logs:
        return set()

    decl_lines: dict[str, int] = {}
    for idx, line in enumerate(lines):
        if idx in removed_indices:
            continue
        match = _VAR_DECL_RE.match(line)
        if match and match.group(1) in referenced_in_logs:
            decl_lines[match.group(1)] = idx

    if not decl_lines:
        return set()

    dead: set[int] = set()
    rewrites: dict[int, str] = {}
    for ident, decl_idx in decl_lines.items():
        used_elsewhere = False
        pattern = re.compile(r"\b" + re.escape(ident) + r"\b")
        for idx, line in enumerate(lines):
            if idx == decl_idx or idx in removed_indices:
                continue
            if pattern.search(line):
                used_elsewhere = True
                break
        if used_elsewhere:
            continue
        if is_braceless_control_body(lines, decl_idx):
            continue
        declaration = lines[decl_idx]
        match = _VAR_DECL_RE.match(declaration)
        if match is None:
            continue
        disposition = classify_initializer(declaration[match.end() :])
        if disposition is InitializerDisposition.REMOVABLE:
            dead.add(decl_idx)
        elif disposition is InitializerDisposition.REWRITE_AS_STATEMENT:
            rewrites[decl_idx] = _as_expression_statement(declaration, match.end())

    for decl_idx, rewritten in rewrites.items():
        lines[decl_idx] = rewritten
    return dead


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
    j = i + 1
    while j < len(lines) and lines[j].strip() == "":
        j += 1
    if j < len(lines) and lines[j].strip() in ("});", "},"):
        return j + 1
    return None


def _try_remove_multiline_block(
    lines: list[str], i: int, new_lines: list[str]
) -> int | None:
    """Remove multi-line empty if/else/else-if blocks."""
    line = lines[i]
    stripped = line.strip()
    if not stripped.endswith("{"):
        return None
    j = i + 1
    while j < len(lines) and lines[j].strip() == "":
        j += 1
    if j >= len(lines) or lines[j].strip() not in ("}", "});"):
        return None

    if re.match(r"\s*else\s*\{", stripped):
        return j + 1
    if re.match(r"\s*\}\s*else\s*\{", stripped):
        indent = line[: len(line) - len(line.lstrip())]
        new_lines.append(f"{indent}}}\n")
        return j + 1
    if re.match(r"\s*(?:if|else\s+if)\s*\(", stripped):
        next_line_idx = j + 1
        while next_line_idx < len(lines) and lines[next_line_idx].strip() == "":
            next_line_idx += 1
        if next_line_idx < len(lines) and lines[next_line_idx].strip().startswith("else"):
            return None
        return j + 1
    return None


def _try_remove_single_empty_block(lines: list[str], i: int) -> int | None:
    """Remove single-line empty block (if/else/else-if with empty {})."""
    if _EMPTY_BLOCK_RE.match(lines[i].strip()):
        return i + 1
    return None


def remove_empty_blocks(lines: list[str]) -> list[str]:
    """Remove empty blocks left behind after log removal."""
    handlers = [
        lambda src, idx, out: _try_remove_empty_use_effect(src, idx, out),
        lambda src, idx, _out: _try_remove_empty_callback(src, idx),
        lambda src, idx, _out: _try_remove_multiline_callback(src, idx),
        lambda src, idx, out: _try_remove_multiline_block(src, idx, out),
        lambda src, idx, _out: _try_remove_single_empty_block(src, idx),
    ]
    changed = True
    while changed:
        changed = False
        new_lines: list[str] = []
        i = 0
        while i < len(lines):
            new_i = None
            for handler in handlers:
                new_i = handler(lines, i, new_lines)
                if new_i is not None:
                    break
            if new_i is not None:
                changed = True
                i = new_i
            else:
                new_lines.append(lines[i])
                i += 1
        lines = new_lines

    result = []
    prev_blank = False
    for line in lines:
        is_blank = line.strip() == ""
        if is_blank and prev_blank:
            continue
        result.append(line)
        prev_blank = is_blank
    return result


__all__ = ["find_dead_log_variables", "mark_orphaned_comments", "remove_empty_blocks"]
