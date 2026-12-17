"""R code smell detection."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.source import find_source_files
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
_R_FUNCTION_DECL_RE = re.compile(r"\bfunction\s*\(")
_R_RETURN_STMT_RE = re.compile(r"return\s*\(.*\)\s*;?$")
_LIBRARY_IN_FN_RE = re.compile(
    r"(?<!\w)(?:library|require)\s*\(",
)
_LIBRARY_IN_FN_CHECK_ID = "library_in_function"
_LOWERCASE_EXT_CHECK_ID = "lowercase_r_extension"
_UNNECESSARY_RETURN_CHECK_ID = "unnecessary_return"

_TS_AVAILABLE = False
try:
    from amussis.languages._framework.treesitter import R_SPEC, is_available
    from amussis.languages._framework.treesitter.analysis.extractors import _get_parser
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
        _detect_library_in_function(filepath, content, stripped, smell_counts)
        _detect_lowercase_extension(filepath, content, stripped, smell_counts)
        _detect_unnecessary_return(filepath, content, stripped, smell_counts)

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

        seen_lines: set[int] = set()

        for _pattern_idx, captures in fn_matches:
            body_node = captures.get("body")
            if not body_node:
                continue
            body_node = body_node[0] if isinstance(body_node, list) else body_node

            _find_library_calls_in_node(body_node, source, filepath, raw_content, smell_counts, seen_lines)

    except Exception as exc:
        logger.debug("tree-sitter parse failed for %s: %s", filepath, exc)
        _detect_library_in_function_fallback(filepath, raw_content, stripped_content, smell_counts)


def _find_library_calls_in_node(node, source: bytes, filepath: str, raw_content: str, smell_counts: dict[str, list[dict]], seen_lines: set[int]) -> None:
    """Recursively find library()/require() calls inside a node."""
    stack = [node]
    while stack:
        current = stack.pop()
        
        if current.type == "call":
            fn_child = current.child_by_field_name("function")
            if fn_child and fn_child.type == "identifier":
                fn_name = source[fn_child.start_byte:fn_child.end_byte].decode(
                    "utf-8", errors="replace"
                )
                if fn_name in ("library", "require"):
                    line = current.start_point[0] + 1
                    if line not in seen_lines:
                        seen_lines.add(line)
                        smell_counts[_LIBRARY_IN_FN_CHECK_ID].append(
                            {
                                "file": filepath,
                                "line": line,
                                "content": line_preview(raw_content, line),
                            }
                        )
        
        for child in current.children:
            stack.append(child)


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
    
    fn_ranges: list[tuple[int, int]] = []
    
    for match in _FUNCTION_DEF_RE.finditer(content):
        start = match.start()
        brace_start = content.find("{", start)
        if brace_start == -1:
            continue
        
        depth = 1
        pos = brace_start + 1
        while pos < len(content) and depth > 0:
            if content[pos] == "{":
                depth += 1
            elif content[pos] == "}":
                depth -= 1
            pos += 1
        
        fn_ranges.append((brace_start, pos))
    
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
    """Detect lowercase .r file extension (CRAN requires .R)."""
    if _LOWERCASE_EXT_CHECK_ID not in smell_counts:
        return

    if filepath.endswith(".r"):
        smell_counts[_LOWERCASE_EXT_CHECK_ID].append(
            {
                "file": filepath,
                "line": 0,
                "content": filepath,
            }
        )


def _mask_r_strings(content: str) -> str:
    """Blank quoted R string contents while preserving offsets and newlines."""
    return _R_STRING_RE.sub(
        lambda match: re.sub(r"[^\n]", " ", match.group(0)),
        content,
    )


def _r_function_body_ranges(code: str) -> list[tuple[int, int]]:
    """Return brace spans for R function bodies in string-masked code."""
    ranges: list[tuple[int, int]] = []
    for match in _R_FUNCTION_DECL_RE.finditer(code):
        paren_pos = code.find("(", match.start())
        depth = 0
        pos = paren_pos
        while pos < len(code):
            if code[pos] == "(":
                depth += 1
            elif code[pos] == ")":
                depth -= 1
                if depth == 0:
                    break
            pos += 1
        if depth != 0:
            continue
        pos += 1
        while pos < len(code) and code[pos].isspace():
            pos += 1
        if pos >= len(code) or code[pos] != "{":
            continue
        open_pos = pos
        depth = 0
        while pos < len(code):
            if code[pos] == "{":
                depth += 1
            elif code[pos] == "}":
                depth -= 1
                if depth == 0:
                    ranges.append((open_pos, pos))
                    break
            pos += 1
    return ranges


def _detect_unnecessary_return(
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Detect unnecessary return() as the last statement of a function."""
    if _UNNECESSARY_RETURN_CHECK_ID not in smell_counts:
        return

    code = _mask_r_strings(stripped_content)
    lines = stripped_content.splitlines()
    for open_pos, close_pos in _r_function_body_ranges(code):
        open_line = code.count("\n", 0, open_pos)
        close_line = code.count("\n", 0, close_pos)
        last_candidate = close_line
        if close_line > open_line and lines[close_line].strip().startswith("}"):
            last_candidate = close_line - 1
        last_line: int | None = None
        for line_index in range(last_candidate, open_line, -1):
            if lines[line_index].strip():
                last_line = line_index
                break
        if last_line is None:
            continue
        if _R_RETURN_STMT_RE.match(lines[last_line].strip()):
            smell_counts[_UNNECESSARY_RETURN_CHECK_ID].append(
                {
                    "file": filepath,
                    "line": last_line + 1,
                    "content": line_preview(raw_content, last_line + 1),
                }
            )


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
