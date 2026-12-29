"""Dart-specific test coverage heuristics and mappings."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.paths import get_project_root

from amussis.base.text_utils import strip_c_style_comments
from amussis.languages.dart._import_candidates import import_candidates
from amussis.languages.dart.pubspec import read_package_name

_DART_LOGIC_RE = re.compile(
    r"(?m)^\s*(?:class|enum|mixin|extension|typedef)\s+\w+|"
    r"^\s*(?:[A-Za-z_]\w*(?:<[^>{}]+>)?\??\s+)?[A-Za-z_]\w*\s*\([^)]*\)\s*(?:async\s*)?(?:\{|=>)"
)
_DART_IMPORT_RE = re.compile(r"""(?m)^\s*import\s+['"]([^'"]+)['"]""")
_DART_EXPORT_RE = re.compile(r"""(?m)^\s*export\s+['"]([^'"]+)['"]""")

ASSERT_PATTERNS = [re.compile(p) for p in [r"\bexpect\(", r"\bexpectLater\("]]
MOCK_PATTERNS = [
    re.compile(p)
    for p in [r"\bwhen\(", r"\bmocktail\.", r"\bmockito\.", r"\bMock[A-Za-z_]\w*\("]
]
SNAPSHOT_PATTERNS: list[re.Pattern[str]] = []
TEST_FUNCTION_RE = re.compile(r"""(?:test|testWidgets)\s*\(\s*['"]""")
BARREL_BASENAMES: set[str] = {"index.dart"}


def _anchored_path(path: str | Path) -> Path:
    """Anchor a project-relative path at the configured project root."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = get_project_root() / candidate
    return candidate


def _find_pubspec_root(path: Path) -> Path:
    cursor = path if path.is_dir() else path.parent
    for candidate in (cursor, *cursor.parents):
        if (candidate / "pubspec.yaml").is_file():
            return candidate
    return get_project_root()


def _candidate_matches(candidate: Path, production_files: set[str]) -> str | None:
    probes = [candidate]
    if not candidate.suffix:
        probes.append(candidate.with_suffix(".dart"))
    for probe in probes:
        probe_str = str(probe)
        if probe_str in production_files:
            return probe_str
        try:
            rel_probe = probe.relative_to(get_project_root()).as_posix()
        except ValueError:
            rel_probe = None
        if rel_probe and rel_probe in production_files:
            return rel_probe
    return None


def has_testable_logic(filepath: str, content: str) -> bool:
    """Return True if Dart file has runtime logic worth testing."""
    if filepath.endswith((".g.dart", ".freezed.dart", ".mocks.dart")):
        return False
    return bool(_DART_LOGIC_RE.search(content))


def _resolve_cleaned_import(
    cleaned: str,
    *,
    source_file: Path,
    project_root: Path,
    package_name: str | None,
    production_files: set[str],
) -> str | None:
    """Resolve one stripped, non-SDK import spec to a production file."""
    candidates = import_candidates(
        cleaned,
        source_file=source_file,
        project_root=project_root,
        package_name=package_name,
    )
    for candidate in candidates:
        matched = _candidate_matches(candidate, production_files)
        if matched:
            return matched
    return None


def resolve_import_spec(
    spec: str, test_path: str, production_files: set[str]
) -> str | None:
    """Resolve Dart test imports to production files."""
    cleaned = (spec or "").strip()
    if not cleaned or cleaned.startswith("dart:"):
        return None

    test_file = _anchored_path(test_path)
    project_root = _find_pubspec_root(test_file)
    package_name = read_package_name(project_root)
    return _resolve_cleaned_import(
        cleaned,
        source_file=test_file,
        project_root=project_root,
        package_name=package_name,
        production_files=production_files,
    )


def resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve exported modules from Dart barrel files."""
    source_file = _anchored_path(filepath)
    if read_text_fn is not None:
        content = read_text_fn(filepath)
        if content is None:
            return set()
    else:
        try:
            content = source_file.read_text(errors="replace")
        except OSError:
            return set()
    project_root = _find_pubspec_root(source_file)
    package_name = read_package_name(project_root)
    out: set[str] = set()
    for match in _DART_EXPORT_RE.finditer(content):
        cleaned = match.group(1).strip()
        if not cleaned or cleaned.startswith("dart:"):
            continue
        resolved = _resolve_cleaned_import(
            cleaned,
            source_file=source_file,
            project_root=project_root,
            package_name=package_name,
            production_files=production_files,
        )
        if resolved:
            out.add(resolved)
    return out


def parse_test_import_specs(content: str, test_path: str = "") -> list[str]:
    """Extract import specs from Dart test content."""
    return [match.group(1) for match in _DART_IMPORT_RE.finditer(content)]


def map_test_to_source(test_path: str, production_set: set[str]) -> str | None:
    """Map Dart *_test.dart file to its source counterpart."""
    basename = os.path.basename(test_path)
    if not basename.endswith("_test.dart"):
        return None

    src_name = f"{basename[:-10]}.dart"
    test_file = _anchored_path(test_path).resolve()
    dirname = test_file.parent
    candidates: list[Path] = [dirname / src_name]

    project_root = _find_pubspec_root(test_file).resolve()
    try:
        rel_test = test_file.relative_to(project_root)
    except ValueError:
        rel_test = None
    if (
        rel_test is not None
        and len(rel_test.parts) >= 2
        and rel_test.parts[0] in ("test", "integration_test")
    ):
        rel_tail = Path(*rel_test.parts[1:-1])
        candidates.append(project_root / "lib" / rel_tail / src_name)

    for candidate in candidates:
        matched = _candidate_matches(candidate, production_set)
        if matched:
            return matched
    return None


def strip_test_markers(basename: str) -> str | None:
    """Strip Dart test marker suffix."""
    if basename.endswith("_test.dart"):
        return f"{basename[:-10]}.dart"
    return None


def strip_comments(content: str) -> str:
    """Strip Dart comments while preserving strings."""
    return strip_c_style_comments(content)
