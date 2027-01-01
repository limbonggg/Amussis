"""Control-flow and function-shape TypeScript smell detectors."""

from __future__ import annotations

import os
import re

from .detector_core import (
    _ARROW_RE,
    _ELSE_CONT,
    _ERROR_HANDLER_BASENAMES,
    _FUNC_RE,
    _HANDLED_RE,
    _HIGH_CYCLOMATIC_THRESHOLD,
    _IF_START,
    _MONSTER_FUNCTION_LOC,
    _MULTI_ELSE_IF_OPEN,
    _MULTI_ELSE_OPEN,
    _MULTI_IF_OPEN,
    _NESTED_CLOSURE_THRESHOLD,
    _PRECEDING_SKIP_PATTERNS,
    _SINGLE_EMPTY_ELSE,
    _SINGLE_EMPTY_ELSE_IF,
    _SINGLE_EMPTY_IF,
    _count_pattern_in_body,
    _compute_ts_cyclomatic_complexity,
    _emit,
    _extract_function_body,
    _find_function_start,
    _find_opening_brace_line,
)
from .helpers import (
    _code_text,
    _extract_block_body,
    _strip_ts_comments,
    _track_brace_body,
)


def _find_matching_paren(code: str, opening: int) -> int | None:
    depth = 0
    for cursor in range(opening, len(code)):
        char = code[cursor]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return cursor
    return None


def _skip_whitespace(code: str, cursor: int) -> int:
    while cursor < len(code) and code[cursor].isspace():
        cursor += 1
    return cursor


def _async_return_cursor(code: str, cursor: int) -> tuple[int, bool]:
    cursor = _skip_whitespace(code, cursor)
    has_return_type = cursor < len(code) and code[cursor] == ":"
    if has_return_type:
        cursor = _skip_whitespace(code, cursor + 1)
    direct_object_return = (
        has_return_type and cursor < len(code) and code[cursor] == "{"
    )
    return cursor, direct_object_return


class _AsyncBodyScanner:
    """Track angle/square/type-brace nesting to locate the declaration body."""

    def __init__(
        self,
        code: str,
        fragment: str,
        cursor: int,
        direct_object_return: bool,
    ) -> None:
        self.code = code
        self.fragment = fragment
        self.cursor = cursor
        self.angle_depth = 0
        self.square_depth = 0
        self.type_brace_depth = 0
        self.direct_object_return = direct_object_return
        self.body_opener: int | None = None

    def _handle_angle(self, char: str) -> bool:
        if self.type_brace_depth != 0:
            return False
        if char == "<":
            self.angle_depth += 1
            return True
        if char == ">" and self.angle_depth > 0:
            self.angle_depth -= 1
            return True
        return False

    def _handle_square(self, char: str) -> bool:
        if self.type_brace_depth != 0:
            return False
        if char == "[":
            self.square_depth += 1
            return True
        if char == "]" and self.square_depth > 0:
            self.square_depth -= 1
            return True
        return False

    def _open_brace(self, body_cursor: int) -> str | None:
        if self.angle_depth > 0 or self.square_depth > 0:
            return None
        if self.direct_object_return or self.type_brace_depth > 0:
            self.type_brace_depth += 1
            self.direct_object_return = False
            return None
        self.body_opener = body_cursor
        return _extract_block_body(
            self.fragment,
            body_cursor,
            max_scan=len(self.fragment) - body_cursor,
        )

    def _handle_brace(self, body_cursor: int, char: str) -> str | None:
        if char == "{":
            return self._open_brace(body_cursor)
        if char == "}" and self.type_brace_depth > 0:
            self.type_brace_depth -= 1
        return None

    def _scan_char(self, body_cursor: int) -> str | None:
        char = self.code[body_cursor]
        if self._handle_angle(char):
            return None
        if self._handle_square(char):
            return None
        return self._handle_brace(body_cursor, char)

    def find_body(self) -> str | None:
        for body_cursor in range(self.cursor, len(self.code)):
            found = self._scan_char(body_cursor)
            if found is not None:
                return found
            if self.body_opener is not None:
                return None
        return None


def _extract_async_declaration_body(lines: list[str], index: int) -> str | None:
    """Extract an async declaration body without mistaking typed parameter braces for it."""
    fragment = "\n".join(lines[index : index + 2000])
    code = _code_text(fragment)
    opening_paren = code.find("(")
    if opening_paren == -1:
        return None
    closing_paren = _find_matching_paren(code, opening_paren)
    if closing_paren is None:
        return None
    cursor, direct_object_return = _async_return_cursor(code, closing_paren + 1)
    return _AsyncBodyScanner(
        code, fragment, cursor, direct_object_return
    ).find_body()


def _detect_async_no_await(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find async functions that do not use await."""
    async_re = re.compile(r"(?:async\s+function\s+(\w+)|(\w+)\s*=\s*async)")
    for index, line in enumerate(ctx.lines):
        match = async_re.search(line)
        if not match:
            continue
        name = match.group(1) or match.group(2)
        body = (
            _extract_async_declaration_body(ctx.lines, index)
            if match.group(1)
            else _extract_function_body(ctx.lines, index)
        )
        if body is not None and not re.search(r"\bawait\b", _code_text(body)):
            _emit(
                smell_counts,
                "async_no_await",
                ctx,
                index + 1,
                f"async {name or '(anonymous)'} has no await",
            )


def _scan_single_line_chain(ctx, index: int, smell_counts: dict[str, list[dict]]) -> int:
    """Consume a single-line empty if/else-if chain and return next index."""
    cursor = index + 1
    while cursor < len(ctx.lines):
        stripped = ctx.lines[cursor].strip()
        if _SINGLE_EMPTY_ELSE_IF.match(stripped):
            cursor += 1
            continue
        if _SINGLE_EMPTY_ELSE.match(stripped):
            cursor += 1
            continue
        break
    _emit(smell_counts, "empty_if_chain", ctx, index + 1, ctx.lines[index].strip()[:100])
    return cursor


def _is_ignorable_chain_line(current: str) -> bool:
    if current == "":
        return True
    return bool(
        _MULTI_ELSE_IF_OPEN.match(current) or _MULTI_ELSE_OPEN.match(current)
    )


class _MultiLineChainScanner:
    """Consume a multi-line empty if/else chain and track its extent."""

    def __init__(self, lines: list[str], index: int) -> None:
        self.lines = lines
        self.index = index
        self.cursor = index
        self.chain_all_empty = True

    def _after_closing_brace(self) -> bool:
        tail = self.cursor + 1
        while tail < len(self.lines) and self.lines[tail].strip() == "":
            tail += 1
        if tail < len(self.lines) and _ELSE_CONT.match(self.lines[tail].strip()):
            self.cursor = tail
            return True
        self.cursor += 1
        return False

    def run(self) -> int:
        if self.cursor >= len(self.lines):
            return self.index + 1
        if not _MULTI_IF_OPEN.match(self.lines[self.cursor].strip()):
            return self.index + 1
        self.cursor += 1
        while self.cursor < len(self.lines):
            current = self.lines[self.cursor].strip()
            if _is_ignorable_chain_line(current):
                self.cursor += 1
                continue
            if current == "}":
                if self._after_closing_brace():
                    continue
                break
            self.chain_all_empty = False
            break
        return max(self.index + 1, self.cursor)


def _scan_multi_line_chain(ctx, index: int, smell_counts: dict[str, list[dict]]) -> int:
    """Consume a multi-line empty if/else chain and return next index."""
    scanner = _MultiLineChainScanner(ctx.lines, index)
    cursor = scanner.run()
    if scanner.chain_all_empty and cursor > index + 1:
        _emit(smell_counts, "empty_if_chain", ctx, index + 1, ctx.lines[index].strip()[:100])
    return cursor


def _detect_empty_if_chains(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find if/else chains where all branches are empty."""
    index = 0
    while index < len(ctx.lines):
        stripped = ctx.lines[index].strip()
        if not _IF_START.match(stripped):
            index += 1
            continue
        if _SINGLE_EMPTY_IF.match(stripped):
            index = _scan_single_line_chain(ctx, index, smell_counts)
            continue
        if _MULTI_IF_OPEN.match(stripped):
            index = _scan_multi_line_chain(ctx, index, smell_counts)
            continue
        index += 1


def _detect_error_no_throw(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find console.error calls not followed by throw/return or handling."""
    basename = os.path.basename(ctx.filepath).lower()
    basename_no_ext = os.path.splitext(basename)[0]
    if any(tag in basename_no_ext for tag in _ERROR_HANDLER_BASENAMES):
        return

    for index, line in enumerate(ctx.lines):
        if "console.error" not in line:
            continue
        preceding = "\n".join(ctx.lines[max(0, index - 10) : index])
        if _PRECEDING_SKIP_PATTERNS.search(preceding):
            continue
        following = "\n".join(ctx.lines[index + 1 : index + 4])
        if not _HANDLED_RE.search(following):
            _emit(smell_counts, "console_error_no_throw", ctx, index + 1, line.strip()[:100])


def _detect_high_cyclomatic_complexity(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Flag functions with cyclomatic complexity > 15."""
    for index, line in enumerate(ctx.lines):
        name = _find_function_start(line, ctx.lines[index + 1 : index + 3])
        if not name:
            continue
        body = _extract_function_body(ctx.lines, index)
        if body is None:
            continue
        complexity = _compute_ts_cyclomatic_complexity(body)
        if complexity > _HIGH_CYCLOMATIC_THRESHOLD:
            _emit(
                smell_counts,
                "high_cyclomatic_complexity",
                ctx,
                index + 1,
                f"{name}() — cyclomatic complexity {complexity}",
            )


def _detect_monster_functions(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find functions/components exceeding 150 LOC via brace tracking."""
    for index, line in enumerate(ctx.lines):
        name = _find_function_start(line, ctx.lines[index + 1 : index + 3])
        if not name:
            continue
        brace_line = _find_opening_brace_line(ctx.lines, index, window=5)
        if brace_line is None:
            continue
        end_line = _track_brace_body(ctx.lines, brace_line, max_scan=2000)
        if end_line is None:
            continue
        loc = end_line - index + 1
        if loc > _MONSTER_FUNCTION_LOC:
            _emit(smell_counts, "monster_function", ctx, index + 1, f"{name}() — {loc} LOC")


def _detect_nested_closures(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find functions with many nested closure definitions."""
    for index, line in enumerate(ctx.lines):
        name = _find_function_start(line, ctx.lines[index + 1 : index + 3])
        if not name:
            continue
        body = _extract_function_body(ctx.lines, index)
        if body is None:
            continue
        closure_count = _count_pattern_in_body(body, _FUNC_RE) + _count_pattern_in_body(
            body,
            _ARROW_RE,
        )
        if closure_count >= _NESTED_CLOSURE_THRESHOLD:
            _emit(
                smell_counts,
                "nested_closure",
                ctx,
                index + 1,
                f"{name}() — {closure_count} nested closures",
            )


def _detect_stub_functions(ctx, smell_counts: dict[str, list[dict]]) -> None:
    """Find functions with empty or return-only bodies."""
    for index, line in enumerate(ctx.lines):
        if index > 0 and ctx.lines[index - 1].strip().startswith("@"):
            continue
        name = _find_function_start(line, ctx.lines[index + 1 : index + 3])
        if not name:
            continue
        body = _extract_function_body(ctx.lines, index, max_scan=30)
        if body is None:
            continue
        body_clean = _strip_ts_comments(body).strip().rstrip(";")
        if body_clean in ("", "return", "return null", "return undefined"):
            label = body_clean or "empty"
            _emit(smell_counts, "stub_function", ctx, index + 1, f"{name}() — body is {label}")


__all__ = [
    "_detect_async_no_await",
    "_detect_empty_if_chains",
    "_detect_error_no_throw",
    "_detect_high_cyclomatic_complexity",
    "_detect_monster_functions",
    "_detect_nested_closures",
    "_detect_stub_functions",
    "_scan_multi_line_chain",
    "_scan_single_line_chain",
]
