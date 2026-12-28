"""R code smell detection."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from amussis.base.discovery.source import find_source_files
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.languages._framework.base.pattern_smells import (
    SEVERITY_ORDER,
    build_sorted_entries,
    line_preview,
    scan_pattern_smells,
)
from .smells_catalog import R_SMELL_CHECKS

logger = logging.getLogger(__name__)

_R_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')
_R_COMMENT_RE = re.compile(r"#[^\n]*")
_FUNCTION_DEF_RE = re.compile(
    r"(?m)^\s*\w+\s*<-\s*function\s*\(",
)
_LIBRARY_IN_FN_RE = re.compile(
    r"(?<!\w)(?:library|require)\s*\(",
)
_LIBRARY_IN_FN_CHECK_ID = "library_in_function"
_LOWERCASE_EXT_CHECK_ID = "lowercase_r_extension"
_UNNECESSARY_RETURN_CHECK_ID = "unnecessary_return"

_TS_AVAILABLE = False
try:
    from amussis.languages._framework.treesitter import R_SPEC, is_available
    from amussis.languages._framework.treesitter.analysis.extractors import (
        GRAMMAR_INIT_ERRORS,
        _get_parser,
    )
    from amussis.languages._framework.treesitter.imports.cache import get_or_parse_tree
    _TS_AVAILABLE = is_available()
except ImportError:
    pass


def _strip_r_comments(content: str) -> str:
    """Remove R comments while preserving string literals.
    
    Replaces string contents with placeholders, strips comments, then restores strings.
    """
    strings: list[str] = []
    
    def replace_string(match: re.Match) -> str:
        strings.append(match.group(0))
        return f"__STRING_{len(strings) - 1}__"
    
    content = _R_STRING_RE.sub(replace_string, content)
    content = _R_COMMENT_RE.sub("", content)
    
    for i, s in enumerate(strings):
        content = content.replace(f"__STRING_{i}__", s)
    
    return content


def detect_smells(path: Path) -> tuple[list[dict], int]:
    """Detect R-specific code smell patterns across source files.

    Returns (entries, total_files_checked).
    """
    smell_counts: dict[str, list[dict]] = {
        check["id"]: [] for check in R_SMELL_CHECKS
    }
    total_files = 0

    for filepath in _find_r_files(path):
        total_files += 1
        content = _read_file(filepath)
        if content is None:
            continue

        stripped = _strip_r_comments(content)
        scan_pattern_smells(R_SMELL_CHECKS, filepath, content, stripped, smell_counts)
        for detector in (
            _detect_library_in_function,
            _detect_lowercase_extension,
            _detect_unnecessary_return,
        ):
            detector(filepath, content, stripped, smell_counts)

    entries = build_sorted_entries(R_SMELL_CHECKS, smell_counts, SEVERITY_ORDER)
    return entries, total_files


def _detect_library_in_function(
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Detect library()/require() calls inside function bodies using tree-sitter."""
    if _LIBRARY_IN_FN_CHECK_ID not in smell_counts:
        return

    if not _TS_AVAILABLE:
        _detect_library_in_function_fallback(filepath, raw_content, stripped_content, smell_counts)
        return

    try:
        parser, language = _get_parser(R_SPEC.grammar)
        cached = get_or_parse_tree(filepath, parser, R_SPEC.grammar)
        if cached is None:
            return
        source, tree = cached

        from tree_sitter import Query, QueryCursor
        fn_query = Query(language, R_SPEC.function_query)
        cursor = QueryCursor(fn_query)
        fn_matches = cursor.matches(tree.root_node)

        scan = _LibraryTreeScan(source, filepath, raw_content, smell_counts)
        for _pattern_idx, captures in fn_matches:
            body_node = captures.get("body")
            if not body_node:
                continue
            body_node = body_node[0] if isinstance(body_node, list) else body_node
            scan.visit(body_node)

    except GRAMMAR_INIT_ERRORS as exc:
        log_best_effort_failure(
            logger, "parse R library()/require() calls with tree-sitter", exc
        )
        _detect_library_in_function_fallback(
            filepath, raw_content, stripped_content, smell_counts
        )


@dataclass
class _LibraryTreeScan:
    source: bytes
    filepath: str
    raw_content: str
    smell_counts: dict[str, list[dict]]
    seen_lines: set[int] = field(default_factory=set)

    def visit(self, node) -> None:
        """Walk ``node`` and record library()/require() calls inside it."""
        stack = [node]
        while stack:
            current = stack.pop()
            self._record_call(current)
            stack.extend(current.children)

    def _record_call(self, current) -> None:
        if current.type != "call":
            return
        fn_child = current.child_by_field_name("function")
        if not fn_child or fn_child.type != "identifier":
            return
        fn_name = self.source[fn_child.start_byte : fn_child.end_byte].decode(
            "utf-8", errors="replace"
        )
        if fn_name not in ("library", "require"):
            return
        line = current.start_point[0] + 1
        if line in self.seen_lines:
            return
        self.seen_lines.add(line)
        self.smell_counts[_LIBRARY_IN_FN_CHECK_ID].append(
            {
                "file": self.filepath,
                "line": line,
                "content": line_preview(self.raw_content, line),
            }
        )


def _scan_function_body_end(content: str, brace_start: int) -> int:
    depth = 1
    pos = brace_start + 1
    while pos < len(content) and depth > 0:
        if content[pos] == "{":
            depth += 1
        elif content[pos] == "}":
            depth -= 1
        pos += 1
    return pos


def _function_body_ranges(content: str) -> list[tuple[int, int]]:
    fn_ranges: list[tuple[int, int]] = []
    for match in _FUNCTION_DEF_RE.finditer(content):
        start = match.start()
        brace_start = content.find("{", start)
        if brace_start == -1:
            continue
        fn_ranges.append((brace_start, _scan_function_body_end(content, brace_start)))
    return fn_ranges


def _detect_library_in_function_fallback(
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Fallback regex-based detection when tree-sitter is unavailable.
    
    Uses a simple heuristic: track function definitions and their brace depth.
    Only braces that appear after 'function(' on the same line or shortly after
    are considered function body braces.
    """
    content = stripped_content
    fn_ranges = _function_body_ranges(content)
    for match in _LIBRARY_IN_FN_RE.finditer(content):
        pos = match.start()
        for start, end in fn_ranges:
            if start < pos < end:
                line = content[:pos].count("\n") + 1
                smell_counts[_LIBRARY_IN_FN_CHECK_ID].append(
                    {
                        "file": filepath,
                        "line": line,
                        "content": line_preview(raw_content, line),
                    }
                )
                break


def _detect_lowercase_extension(
    filepath: str,
    _raw_content: str,
    _stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Detect .r or .q file extensions (CRAN requires .R)."""
    if _LOWERCASE_EXT_CHECK_ID not in smell_counts:
        return

    if filepath.endswith(".r") or filepath.endswith(".q"):
        smell_counts[_LOWERCASE_EXT_CHECK_ID].append(
            {
                "file": filepath,
                "line": 0,
                "content": filepath,
            }
        )


@dataclass
class _ReturnScan:
    filepath: str
    raw_content: str
    lines: list[str]
    smell_counts: dict[str, list[dict]]
    fn_depth: int = 0
    last_non_empty: dict[int, int] = field(default_factory=dict)

    def open_scopes(self, count: int) -> None:
        for _ in range(count):
            self.fn_depth += 1
            self.last_non_empty[self.fn_depth] = -1

    def close_scopes(self, count: int) -> None:
        for _ in range(count):
            if self.fn_depth <= 0:
                self.fn_depth = 0
                continue
            last_line = self.last_non_empty.get(self.fn_depth, -1)
            self._emit_unnecessary_return(last_line)
            del self.last_non_empty[self.fn_depth]
            self.fn_depth -= 1

    def _emit_unnecessary_return(self, last_line: int) -> None:
        if last_line < 0:
            return
        last_stripped = self.lines[last_line].strip()
        if not (last_stripped.startswith("return(") and last_stripped.endswith(")")):
            return
        self.smell_counts[_UNNECESSARY_RETURN_CHECK_ID].append(
            {
                "file": self.filepath,
                "line": last_line + 1,
                "content": line_preview(self.raw_content, last_line + 1),
            }
        )


def _detect_unnecessary_return(
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Detect unnecessary return() at end of functions."""
    if _UNNECESSARY_RETURN_CHECK_ID not in smell_counts:
        return

    scan = _ReturnScan(
        filepath=filepath,
        raw_content=raw_content,
        lines=stripped_content.splitlines(),
        smell_counts=smell_counts,
    )
    for i, line in enumerate(scan.lines):
        opens = line.count("{") - line.count("}")
        if opens > 0:
            scan.open_scopes(opens)
        elif opens < 0:
            scan.close_scopes(-opens)
        if line.strip() and scan.fn_depth > 0:
            scan.last_non_empty[scan.fn_depth] = i


def _find_r_files(path: Path) -> list[str]:
    """Find R source files using the framework's discovery system.
    
    Respects project-configured exclusion patterns.
    """
    return find_source_files(str(path), [".R", ".r"])


def _read_file(filepath: str) -> str | None:
    """Read file content, returning None on error."""
    try:
        return Path(filepath).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


__all__ = ["detect_smells"]
