"""Shared heuristics for JavaScript-family test coverage plugins."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from .test_source_mapping import match_production_by_basename

ReadTextFn = Callable[[str], str | None]

JS_ASSERT_PATTERN_SOURCES: tuple[str, ...] = (
    r"expect\(",
    r"assert\.",
    r"\bassert(?:[A-Z]\w*)?\(",
    r"\.should\.",
    r"\b(?:getBy|findBy|getAllBy|findAllBy)\w+\(",
    r"\bwaitFor\(",
    r"\.toBeInTheDocument\(",
    r"\.toBeVisible\(",
    r"\.toHaveTextContent\(",
    r"\.toHaveAttribute\(",
)
TS_ASSERT_PATTERN_SOURCES: tuple[str, ...] = (
    JS_ASSERT_PATTERN_SOURCES[0],
    r"\bexpectTypeOf(?:\s*<[^;()]+>)?\s*\(",
    *JS_ASSERT_PATTERN_SOURCES[1:],
)
MOCK_PATTERN_SOURCES: tuple[str, ...] = (
    r"jest\.mock\(",
    r"jest\.spyOn\(",
    r"vi\.mock\(",
    r"vi\.spyOn\(",
    r"sinon\.",
)
SNAPSHOT_PATTERN_SOURCES: tuple[str, ...] = (
    r"toMatchSnapshot",
    r"toMatchInlineSnapshot",
)


def compile_patterns(sources: tuple[str, ...]) -> list[re.Pattern[str]]:
    """Compile a pattern-source tuple once for a coverage hook module."""
    return [re.compile(source) for source in sources]


def relative_if_under_root(path_str: str, project_root: Callable[[], Path]) -> str:
    """Return project-relative path when possible; else return original."""
    try:
        return str(Path(path_str).resolve().relative_to(project_root())).replace("\\", "/")
    except (OSError, ValueError):
        return path_str


def match_resolved_source(
    resolved: str,
    production_files: set[str],
    project_root: Callable[[], Path],
) -> str | None:
    """Match a resolved path directly or by its project-relative spelling."""
    if resolved in production_files:
        return resolved
    rel_resolved = relative_if_under_root(resolved, project_root)
    if rel_resolved in production_files:
        return rel_resolved
    return None


def first_resolved_candidate(
    extensions: Iterable[str],
    resolve: Callable[[str], str | None],
) -> str | None:
    """Return the first non-``None`` candidate across *extensions*."""
    return next(
        (candidate for ext in extensions if (candidate := resolve(ext)) is not None),
        None,
    )


def make_import_spec_parser(pattern: re.Pattern[str]) -> Callable[[str, str], list[str]]:
    """Build the hook extracting import specifiers with a plugin regex."""

    def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
        del test_path
        return [m.group(1) for m in pattern.finditer(content) if m.group(1)]

    return parse_test_import_specs


def match_source_candidate(
    test_path: str,
    production_set: set[str],
    candidates: list[str],
) -> str | None:
    """Return the exact candidate, or a unique basename fallback match."""
    for candidate in candidates:
        if candidate in production_set:
            return candidate
    return match_production_by_basename(
        test_path,
        production_set,
        {os.path.basename(c) for c in candidates},
    )


def strip_js_test_markers(basename: str) -> str | None:
    """Strip JS/TS test naming markers to derive a source basename."""
    for marker in (".test.", ".spec."):
        if marker in basename:
            return basename.replace(marker, ".")
    return None


__all__ = [
    "JS_ASSERT_PATTERN_SOURCES",
    "MOCK_PATTERN_SOURCES",
    "SNAPSHOT_PATTERN_SOURCES",
    "TS_ASSERT_PATTERN_SOURCES",
    "ReadTextFn",
    "compile_patterns",
    "first_resolved_candidate",
    "make_import_spec_parser",
    "match_resolved_source",
    "match_source_candidate",
    "relative_if_under_root",
    "strip_js_test_markers",
]
