"""C/C++-specific test coverage heuristics and mappings."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path

from amussis.base.text_utils import strip_c_style_comments
from amussis.languages._framework.base.test_source_mapping import (
    match_production_by_basename,
)

ASSERT_PATTERNS = [
    re.compile(r"\bASSERT_[A-Z_]+\b"),
    re.compile(r"\bEXPECT_[A-Z_]+\b"),
    re.compile(r"\b(?:STATIC_)?(?:REQUIRE|CHECK)(?:_[A-Z_]+)?\s*\("),
    re.compile(r"\b(?:SUCCEED|FAIL|FAIL_CHECK)\s*\("),
]
MOCK_PATTERNS = [re.compile(r"\bMOCK_METHOD\b"), re.compile(r"\bFakeIt\b")]
SNAPSHOT_PATTERNS: list[re.Pattern[str]] = []
TEST_FUNCTION_RE = re.compile(
    r"\b(?:TEST(?:_F|_P)?|"
    r"(?:TEMPLATE_(?:PRODUCT_)?|TEMPLATE_LIST_)?TEST_CASE(?:_METHOD|_SIG)?|"
    r"SCENARIO(?:_METHOD)?)\s*\("
)
BARREL_BASENAMES: set[str] = set()
_INCLUDE_RE = re.compile(r'(?m)^\s*#include\s*[<"]([^>"]+)[>"]')
_SOURCE_EXTENSIONS = (".c", ".cc", ".cpp", ".cxx")
_HEADER_EXTENSIONS = (".h", ".hh", ".hpp")
_CMAKE_COMMENT_RE = re.compile(r"(?m)#.*$")
_CMAKE_COMMAND_RE = re.compile(
    r"\b(?:(?:qt6?_)?add_executable|(?:qt6?_)?add_library|target_sources)\s*\(",
    re.IGNORECASE,
)
_CMAKE_SOURCE_SPEC_RE = re.compile(
    r'"([^"\n]+\.(?:cpp|cxx|cc|c|hpp|hh|h))"|([^\s()"]+\.(?:cpp|cxx|cc|c|hpp|hh|h))',
    re.IGNORECASE,
)
_TYPE_DECLARATION_RE = re.compile(
    r"\b(?:class|struct|union|enum(?:\s+class)?)\s+([A-Za-z_]\w*)"
)
_CALLABLE_IDENTIFIER_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_IDENTIFIER_RE = re.compile(r"\b[A-Za-z_]\w*\b")
_NON_SYMBOL_CALLABLES = frozenset(
    {
        "alignof",
        "catch",
        "decltype",
        "for",
        "if",
        "noexcept",
        "requires",
        "sizeof",
        "static_assert",
        "switch",
        "while",
    }
)
_TYPE_OR_NAMESPACE_RE = re.compile(r"\b(?:class|struct|enum|namespace)\b")
_FUNCTION_NAME_AT_END_RE = re.compile(
    r"(?:operator\s*[^\s]+|~?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)$"
)
_NON_FUNCTION_PREFIXES = (
    "#",
    "case ",
    "co_return ",
    "for ",
    "if ",
    "return ",
    "static_assert ",
    "switch ",
    "throw ",
    "while ",
)


def _is_test_path(filepath: str, basename: str) -> bool:
    if filepath.endswith(("_test.c", "_test.cc", "_test.cpp", "_test.cxx")):
        return True
    return basename.startswith("test_") and basename.endswith(_SOURCE_EXTENSIONS)


def _line_declares_callable(raw_line: str) -> bool:
    line = raw_line.strip()
    if "(" not in line or line.startswith(_NON_FUNCTION_PREFIXES):
        return False
    prefix = line.partition("(")[0].rstrip()
    return bool(
        _FUNCTION_NAME_AT_END_RE.search(prefix)
        and ("::" in prefix or any(character.isspace() for character in prefix))
    )


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True when a file looks like it contains runtime logic."""
    basename = os.path.basename(filepath)
    if _is_test_path(filepath, basename):
        return False
    if _TYPE_OR_NAMESPACE_RE.search(content):
        return True
    return any(_line_declares_callable(line) for line in content.splitlines())


class _ProductionIndex:
    """Per-run lookup tables over one immutable production-file scope.

    Coverage mapping resolves every test candidate against the same production
    set, so rescanning that set per candidate is quadratic in the number of
    production files. The index is keyed by value (the set contents), so a
    caller mutating or rebuilding the scope simply builds a fresh index.
    """

    __slots__ = ("by_import_basename", "by_name", "by_normcase_abspath", "by_stem")

    def __init__(self, production_files: frozenset[str]) -> None:
        by_normcase_abspath: dict[str, list[str]] = {}
        by_name: dict[str, list[str]] = {}
        by_import_basename: dict[str, list[str]] = {}
        by_stem: dict[str, list[str]] = {}
        for production in production_files:
            key = os.path.normcase(os.path.abspath(production))
            by_normcase_abspath.setdefault(key, []).append(production)
            by_name.setdefault(Path(production).name, []).append(production)
            normalized = production.replace("\\", "/")
            by_import_basename.setdefault(normalized.rsplit("/", 1)[-1], []).append(
                production
            )
            by_stem.setdefault(Path(production).stem, []).append(production)
        self.by_normcase_abspath = by_normcase_abspath
        self.by_name = by_name
        self.by_import_basename = by_import_basename
        self.by_stem = by_stem


@lru_cache(maxsize=8)
def _production_index_for(production_files: frozenset[str]) -> _ProductionIndex:
    """Build the production index once per production scope, bounded per run."""
    return _ProductionIndex(production_files)


def _match_candidate(
    candidate: Path,
    production_files: set[str],
    *,
    production_index: _ProductionIndex | None = None,
) -> str | None:
    absolute = os.path.abspath(candidate)
    if absolute in production_files:
        return absolute

    normalized_candidate = os.path.normcase(absolute)
    if production_index is None:
        production_index = _production_index_for(frozenset(production_files))
    matches = production_index.by_normcase_abspath.get(normalized_candidate, [])
    if len(matches) == 1:
        return matches[0]
    return None



def _matches_suffix_spec(production: str, normalized_spec: str) -> bool:
    normalized = production.replace("\\", "/")
    return normalized == normalized_spec or normalized.endswith(f"/{normalized_spec}")


def _single_suffix_match(
    candidates: Iterable[str], normalized_spec: str
) -> str | None:
    matches = [
        production
        for production in candidates
        if _matches_suffix_spec(production, normalized_spec)
    ]
    return matches[0] if len(matches) == 1 else None


def _unique_suffix_match(
    spec: str,
    production_files: set[str],
    *,
    production_index: _ProductionIndex | None = None,
) -> str | None:
    normalized_spec = spec.replace("\\", "/").lstrip("./")
    basename = normalized_spec.rsplit("/", 1)[-1]
    if not basename:
        # Degenerate specs (empty or trailing slash) cannot narrow by basename;
        # fall back to the original full scan so exotic matches stay exact.
        return _single_suffix_match(production_files, normalized_spec)

    if production_index is None:
        production_index = _production_index_for(frozenset(production_files))
    return _single_suffix_match(
        production_index.by_import_basename.get(basename, []),
        normalized_spec,
    )



def _build_declared_header_symbols(
    header_path: str,
    read_text_fn: Callable[[str], str | None] | None,
) -> frozenset[str]:
    try:
        content = (
            read_text_fn(header_path)
            if read_text_fn is not None
            else Path(header_path).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError):
        return frozenset()
    if content is None:
        return frozenset()
    header = strip_c_style_comments(content)
    symbols = set(_TYPE_DECLARATION_RE.findall(header))
    symbols.update(_CALLABLE_IDENTIFIER_RE.findall(header))
    return frozenset(symbols - _NON_SYMBOL_CALLABLES)

@lru_cache(maxsize=512)
def _scoped_declared_header_symbols(
    read_text_fn: Callable[[str], str | None],
    header_path: str,
) -> frozenset[str]:
    """``_build_declared_header_symbols`` memoized per injected reader.

    The reader stands for one detector pass, so entries die with the pass and
    a header rewritten between sequential passes is re-parsed by the next one.
    """
    return _build_declared_header_symbols(header_path, read_text_fn)

def _declared_header_symbols(
    header_path: str,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> frozenset[str]:
    if read_text_fn is None:
        return _build_declared_header_symbols(header_path, None)
    return _scoped_declared_header_symbols(read_text_fn, header_path)


def _build_test_body_identifiers(
    test_path: str,
    read_text_fn: Callable[[str], str | None] | None,
) -> frozenset[str]:
    try:
        content = (
            read_text_fn(test_path)
            if read_text_fn is not None
            else Path(test_path).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError):
        return frozenset()
    if content is None:
        return frozenset()
    test = strip_c_style_comments(content)
    return frozenset(_IDENTIFIER_RE.findall(_INCLUDE_RE.sub("", test)))

@lru_cache(maxsize=512)
def _scoped_test_body_identifiers(
    read_text_fn: Callable[[str], str | None],
    test_path: str,
) -> frozenset[str]:
    """``_build_test_body_identifiers`` memoized per injected reader (one pass)."""
    return _build_test_body_identifiers(test_path, read_text_fn)

def _test_body_identifiers(
    test_path: str,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> frozenset[str]:
    if read_text_fn is None:
        return _build_test_body_identifiers(test_path, None)
    return _scoped_test_body_identifiers(read_text_fn, test_path)


def _test_references_declared_symbol(
    header_path: str,
    test_path: str,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> bool:
    return bool(
        _declared_header_symbols(header_path, read_text_fn)
        & _test_body_identifiers(test_path, read_text_fn)
    )


def _unique_source_companion(
    header_path: str,
    test_path: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
    production_index: _ProductionIndex | None = None,
) -> str | None:
    header = Path(header_path)
    if header.suffix.lower() not in _HEADER_EXTENSIONS:
        return None
    if not _test_references_declared_symbol(header_path, test_path, read_text_fn):
        return None
    if production_index is None:
        production_index = _production_index_for(frozenset(production_files))
    matches = [
        production
        for production in production_index.by_stem.get(header.stem, [])
        if Path(production).suffix.lower() in _SOURCE_EXTENSIONS
    ]
    return matches[0] if len(matches) == 1 else None



def resolve_import_spec(
    spec: str,
    test_path: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> str | None:
    """Resolve include-like specs used in C/C++ tests."""
    cleaned = (spec or "").strip().strip("\"'")
    if not cleaned:
        return None

    test_file = Path(os.path.abspath(test_path))
    candidate = test_file.parent / cleaned
    production_index = _production_index_for(frozenset(production_files))
    matched = _match_candidate(
        candidate, production_files, production_index=production_index
    )
    if matched:
        return (
            _unique_source_companion(
                matched,
                test_path,
                production_files,
                read_text_fn=read_text_fn,
                production_index=production_index,
            )
            or matched
        )

    matched = _unique_suffix_match(
        cleaned, production_files, production_index=production_index
    )
    if matched:
        return (
            _unique_source_companion(
                matched,
                test_path,
                production_files,
                read_text_fn=read_text_fn,
                production_index=production_index,
            )
            or matched
        )
    return None



def resolve_barrel_reexports(filepath: str, production_files: set[str]) -> set[str]:
    """C/C++ has no barrel-file re-export expansion."""
    del filepath, production_files
    return set()


def _unique_preserving_order(specs: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for spec in specs:
        cleaned = (spec or "").strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return ordered


def _parse_cmake_source_specs(content: str) -> list[str]:
    if not _CMAKE_COMMAND_RE.search(content):
        return []
    stripped = _CMAKE_COMMENT_RE.sub("", content)
    specs: list[str] = []
    for quoted, bare in _CMAKE_SOURCE_SPEC_RE.findall(stripped):
        spec = quoted or bare
        if spec:
            specs.append(spec)
    return _unique_preserving_order(specs)


def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
    """Return include-like specs from test content and test build files."""
    include_specs = [match.group(1).strip() for match in _INCLUDE_RE.finditer(content)]
    cmake_specs = _parse_cmake_source_specs(content)
    return _unique_preserving_order(include_specs + cmake_specs)


def _iter_test_tree_ancestors(test_file: Path) -> list[Path]:
    ancestors = [test_file.parent, *test_file.parents]
    stop_at: int | None = None
    for index, ancestor in enumerate(ancestors):
        if ancestor.name.lower() in {"tests", "test"}:
            stop_at = index
            break
    if stop_at is None:
        return []
    return ancestors[: stop_at + 1]


def _discover_build_files_for_ancestor(ancestor: Path) -> set[str]:
    found: set[str] = set()
    for build_file in ("CMakeLists.txt", "Makefile"):
        candidate = ancestor / build_file
        if candidate.is_file():
            found.add(str(candidate.resolve()))
    return found


def discover_test_mapping_files(
    test_files: set[str], production_files: set[str]
) -> set[str]:
    """Find CMake/Make build files that define test target sources within test trees."""
    del production_files
    discovered: set[str] = set()
    for test_path in sorted(test_files):
        test_file = Path(test_path).resolve()
        for ancestor in _iter_test_tree_ancestors(test_file):
            discovered.update(_discover_build_files_for_ancestor(ancestor))
    return discovered


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a C/C++ test file to its likely source counterpart."""
    basename = os.path.basename(test_path)
    src_name = strip_test_markers(basename)
    if not src_name:
        return None

    test_file = Path(test_path).resolve()
    candidates = [
        test_file.with_name(src_name),
        test_file.parent.parent / src_name,
        test_file.parent.parent / "src" / src_name,
        test_file.parent.parent / "source" / src_name,
        test_file.parent.parent / "lib" / src_name,
    ]
    production_index = _production_index_for(frozenset(production_set))
    for candidate in candidates:
        matched = _match_candidate(
            candidate, production_set, production_index=production_index
        )
        if matched:
            return matched

    non_test_candidates = {
        production
        for production in production_index.by_name.get(src_name, [])
        if not re.search(r"(?:^|[\\/])tests?(?:[\\/]|$)", production)
    }
    return match_production_by_basename(test_path, non_test_candidates, {src_name})


def strip_test_markers(basename: str) -> str | None:
    """Strip common C/C++ test-name markers to derive source basename."""
    stem, ext = os.path.splitext(basename)
    if ext.lower() not in _SOURCE_EXTENSIONS:
        return None
    if stem.endswith("_test"):
        return f"{stem[:-5]}{ext}"
    if stem.startswith("test_"):
        return f"{stem[5:]}{ext}"
    if stem.endswith("Tests"):
        return f"{stem[:-5]}{ext}"
    if stem.endswith("Test"):
        return f"{stem[:-4]}{ext}"
    return None


def strip_comments(content: str) -> str:
    """Strip C-style comments while preserving string literals."""
    return strip_c_style_comments(content)
