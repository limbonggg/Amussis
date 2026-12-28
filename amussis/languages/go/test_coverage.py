"""Go-specific test coverage heuristics and mappings.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
"""

from __future__ import annotations

from amussis.base.text_utils import strip_c_style_comments as strip_comments

import os
import re

ASSERT_PATTERNS = [
    re.compile(p)
    for p in [
        r"\bt\.Error",
        r"\bt\.Fatal",
        r"\bt\.Fail",
        r"\bassert\.",
        r"\brequire\.",
        r"\bExpect\(",
    ]
]
MOCK_PATTERNS = [
    re.compile(p)
    for p in [
        r"\bgomock\.NewController",
        r"\bmock\.",
        r"\.EXPECT\(\)",
    ]
]
SNAPSHOT_PATTERNS: list[re.Pattern[str]] = []
TEST_FUNCTION_RE = re.compile(r"(?m)^func\s+Test\w+\(.*?\*testing\.T\)")
BARREL_BASENAMES: set[str] = set()


def has_testable_logic(_filepath: str, content: str) -> bool:
    """Return True when a Go file contains func declarations."""
    return bool(re.search(r"(?m)^func\s+", content))


def _go_import_candidates(segments: list[str]) -> list[str]:
    candidates: list[str] = []
    for idx in range(len(segments)):
        tail = "/".join(segments[idx:])
        if not tail:
            continue
        leaf = tail.split("/")[-1]
        candidates.append(f"{tail}.go")
        candidates.append(f"{tail}/{leaf}.go")
    return candidates


def _go_test_path_candidates(test_path: str, leaf: str) -> list[str]:
    test_path = test_path.replace("\\", "/").strip()
    if not test_path:
        return []
    test_dir = os.path.dirname(test_path)
    candidates = [f"{test_dir}/{leaf}.go"]
    parent = os.path.dirname(test_dir)
    if parent:
        candidates.append(f"{parent}/{leaf}.go")
    return candidates


def _normalized_go_production(production_files: set[str]) -> dict[str, str]:
    return {
        file_path.replace("\\", "/").strip("/"): file_path
        for file_path in production_files
    }


def _match_go_candidate(
    candidate: str, normalized_production: dict[str, str]
) -> str | None:
    normalized_candidate = candidate.replace("\\", "/").strip("/")
    if normalized_candidate in normalized_production:
        return normalized_production[normalized_candidate]
    suffix = f"/{normalized_candidate}"
    for normalized_path, original in normalized_production.items():
        if normalized_path.endswith(suffix):
            return original
    return None


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Best-effort Go import-path to source-file resolution for direct imports."""
    normalized = spec.strip().strip("\"'`").replace("\\", "/").strip("/")
    if not normalized or normalized in {"C", "unsafe"}:
        return None

    segments = [segment for segment in normalized.split("/") if segment]
    if not segments:
        return None

    candidates = _go_import_candidates(segments)
    candidates.extend(_go_test_path_candidates(test_path, segments[-1]))
    normalized_production = _normalized_go_production(production_files)
    for candidate in candidates:
        matched = _match_go_candidate(candidate, normalized_production)
        if matched is not None:
            return matched
    return None


def resolve_barrel_reexports(_filepath: str, _production_files: set[str]) -> set[str]:
    return set()


def parse_test_import_specs(_content: str, _test_path: str = "") -> list[str]:
    return []


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map a Go test file to its source counterpart by naming convention."""
    if not test_path.endswith("_test.go"):
        return None
    src = test_path[:-8] + ".go"
    if src in production_set:
        return src
    return None


def map_test_to_sources(test_path: str, production_set: set[str]) -> set[str]:
    """Map a Go test file to every production file in its package.

    Go compiles all files of a directory as one package and `go test`
    reports coverage package-wide: a test file can exercise any identifier
    in its package regardless of which file defines it. Name-pairing alone
    (foo_test.go -> foo.go) therefore under-reports Go coverage and flags
    files as untested_module even when the package's test suite covers
    them (e.g. ingest_test.go covering plan.go, verify.go, run.go).
    """
    if not test_path.endswith("_test.go"):
        return set()
    test_dir = os.path.dirname(test_path)
    return {
        p
        for p in production_set
        if os.path.dirname(p) == test_dir and p.endswith(".go")
    }


def strip_test_markers(basename: str) -> str | None:
    """Strip Go test naming marker to derive source basename."""
    if basename.endswith("_test.go"):
        return basename[:-8] + ".go"
    return None
