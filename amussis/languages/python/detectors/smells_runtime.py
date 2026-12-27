"""Heavy runtime helpers for Python regex/AST smell scanning."""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files
from amussis.languages._framework.base.pattern_smells import (
    SEVERITY_ORDER,
    build_sorted_entries,
)
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import parse_python_ast
from amussis.languages.python.detectors.smells_ast._dispatch import (
    detect_ast_smells,
)
from amussis.languages.python.detectors.smells_ast._source_detectors import (
    collect_module_constants,
    detect_duplicate_constants,
    detect_star_import_no_all,
    detect_vestigial_parameter,
)

from .smells_runtime_helpers import (
    _advance_inside_string,
    _advance_outside_string,
    _closes_multiline_fence,
    _imported_provider_target_filepath,
    _module_dataclass_callable_providers,
    _open_multiline_fence,
    _record_imported_provider_bindings,
    _star_import_targets_for_file,
    _top_level_function_names,
)

logger = logging.getLogger(__name__)

CallableDefaultProvider = tuple[str, str]
LoadedSmellSource = tuple[str, str, list[str]]

_CONST_ASSIGN_RE = re.compile(r"^[A-Z_][A-Z0-9_]*\s*=")
_EXCEPT_START_RE = re.compile(r"except\s*(?:\w|\(|:)")
_EXCEPT_NAME_RE = re.compile(r"except\s+(\w+)")


def build_string_line_set(lines: list[str]) -> set[int]:
    """Build 0-indexed line numbers that are inside multi-line strings."""
    in_multiline: str | None = None
    string_lines: set[int] = set()

    for i, line in enumerate(lines):
        if in_multiline is not None:
            string_lines.add(i)
            if _closes_multiline_fence(line, in_multiline):
                in_multiline = None
            continue
        in_multiline = _open_multiline_fence(line)

    return string_lines


def match_is_in_string(line: str, match_start: int) -> bool:
    """Return True when a regex match location is inside a string/comment."""
    i = 0
    in_string: str | None = None
    while i < len(line):
        if i == match_start:
            return in_string is not None
        if in_string is None:
            if line[i] == "#":
                return True
            i, in_string = _advance_outside_string(line, i)
        else:
            i, in_string = _advance_inside_string(line, i, in_string)
    return in_string is not None


def _walk_except_blocks(lines: list[str]):
    """Yield ``(line_index, except_clause, body_lines)`` for except blocks."""
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not _EXCEPT_START_RE.match(stripped) and stripped != "except:":
            continue
        if not stripped.endswith(":"):
            continue
        indent = len(line) - len(line.lstrip())
        j = i + 1
        body_lines = []
        while j < len(lines):
            next_line = lines[j]
            next_stripped = next_line.strip()
            if next_stripped == "":
                j += 1
                continue
            if len(next_line) - len(next_line.lstrip()) <= indent:
                break
            body_lines.append(next_stripped)
            j += 1
        yield i, stripped, body_lines


def _is_broad_except(stripped: str) -> bool:
    """Check if except clause catches broadly (bare, Exception, BaseException)."""
    if stripped == "except:":
        return True
    match = _EXCEPT_NAME_RE.match(stripped)
    return bool(match and match.group(1) in ("Exception", "BaseException"))


def _detect_empty_except(filepath: str, lines: list[str], smell_counts: dict[str, list]) -> None:
    """Find broad except blocks that just pass or have empty body."""
    for i, stripped, body_lines in _walk_except_blocks(lines):
        if (not body_lines or body_lines == ["pass"]) and _is_broad_except(stripped):
            smell_counts["empty_except"].append(
                {
                    "file": filepath,
                    "line": i + 1,
                    "content": stripped[:100],
                }
            )


def _detect_swallowed_errors(
    filepath: str,
    lines: list[str],
    smell_counts: dict[str, list],
) -> None:
    """Find except blocks that only print/log the error."""
    log_re = r"(?:print|logging\.\w+|logger\.\w+|log\.\w+)\s*\("
    for i, stripped, body_lines in _walk_except_blocks(lines):
        if body_lines and all(re.match(log_re, statement) for statement in body_lines):
            smell_counts["swallowed_error"].append(
                {
                    "file": filepath,
                    "line": i + 1,
                    "content": stripped[:100],
                }
            )


def _read_smell_source_file(
    filepath: str,
    *,
    logger,
) -> tuple[str, list[str]] | None:
    """Load one source file for smell detection."""
    content = read_python_source(filepath)
    if content is None:
        logger.debug("Skipping unreadable Python file for smell scan %s", filepath)
        return None
    return content, content.splitlines()


def collect_star_import_targets(files: list[str], scan_root: Path) -> list[str]:
    """Return in-project files read by star-import ``__all__`` checks.

    The smell phase reads these targets directly even when discovery excludes
    them (for example a gitignored or configured-excluded module), so they
    must participate in the cache fingerprint.
    """
    targets: set[str] = set()
    for filepath in files:
        targets.update(_star_import_targets_for_file(filepath, scan_root))
    return sorted(targets)


def _resolve_smell_source_path(filepath: str) -> Path:
    """Resolve a smell-scanner filepath against the active project root."""
    source_path = Path(filepath)
    if source_path.is_absolute():
        return source_path.resolve()
    return (get_project_root() / source_path).resolve()


def _imported_callable_provider_bindings(
    tree: ast.Module,
    *,
    source_path: Path,
    scan_root: Path,
    source_filepaths: dict[Path, str],
    function_names_by_file: dict[str, set[str]],
) -> dict[str, CallableDefaultProvider]:
    """Map direct local-project function imports to their defining files."""
    bindings: dict[str, CallableDefaultProvider] = {}
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        target_filepath = _imported_provider_target_filepath(
            node,
            source_path=source_path,
            scan_root=scan_root,
            source_filepaths=source_filepaths,
        )
        if target_filepath is None:
            continue
        _record_imported_provider_bindings(
            node.names,
            target_filepath,
            function_names_by_file[target_filepath],
            bindings,
        )
    return bindings


def _collect_callable_default_return_none_providers(
    loaded_files: list[LoadedSmellSource],
    project_path: Path,
) -> frozenset[CallableDefaultProvider]:
    """Find exact provider functions used as typed dataclass callable defaults.

    This deliberately recognizes only direct ``Name`` defaults on top-level
    dataclasses and resolvable local-project imports.  It is evidence of a
    provider contract, not a general exemption for exports or imports.
    """
    parsed_files: dict[str, ast.Module] = {}
    source_filepaths: dict[Path, str] = {}
    for filepath, content, _lines in loaded_files:
        try:
            parsed_files[filepath] = parse_python_ast(content, filename=filepath)
        except SyntaxError as exc:
            logger.debug(
                "Skipping unparseable python file %s in callable-default provider scan: %s",
                filepath,
                exc,
            )
            continue
        source_filepaths[_resolve_smell_source_path(filepath)] = filepath

    function_names_by_file = {
        filepath: _top_level_function_names(tree)
        for filepath, tree in parsed_files.items()
    }
    scan_root = _resolve_smell_source_path(str(project_path))
    imported_bindings_by_file = {
        filepath: _imported_callable_provider_bindings(
            tree,
            source_path=_resolve_smell_source_path(filepath),
            scan_root=scan_root,
            source_filepaths=source_filepaths,
            function_names_by_file=function_names_by_file,
        )
        for filepath, tree in parsed_files.items()
    }

    providers: set[CallableDefaultProvider] = set()
    for filepath, tree in parsed_files.items():
        providers.update(
            _module_dataclass_callable_providers(
                filepath,
                tree,
                function_names_by_file,
                imported_bindings_by_file,
            )
        )
    return frozenset(providers)


def _smell_match_on_line(
    line: str,
    compiled: re.Pattern[str],
    is_hardcoded_url: bool,
) -> bool:
    """Return whether ``line`` has a non-string match for a smell pattern."""
    match = compiled.search(line)
    if not match or match_is_in_string(line, match.start()):
        return False
    return not (is_hardcoded_url and _CONST_ASSIGN_RE.match(line.strip()))


def _scan_check_pattern(
    *,
    filepath: str,
    lines: list[str],
    multiline_string_lines: set[int],
    check: dict,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Run one regex smell check over one file."""
    pattern = check.get("pattern")
    if pattern is None:
        return
    compiled = re.compile(pattern)
    check_id = check["id"]
    is_hardcoded_url = check_id == "hardcoded_url"
    for i, line in enumerate(lines):
        if i in multiline_string_lines:
            continue
        if not _smell_match_on_line(line, compiled, is_hardcoded_url):
            continue
        smell_counts[check_id].append(
            {
                "file": filepath,
                "line": i + 1,
                "content": line.strip()[:100],
            }
        )


def _scan_file_patterns(
    *,
    filepath: str,
    lines: list[str],
    smell_checks: list[dict],
    smell_counts: dict[str, list[dict]],
) -> None:
    """Run regex-based smell checks for one file."""
    multiline_string_lines = build_string_line_set(lines)
    for check in smell_checks:
        _scan_check_pattern(
            filepath=filepath,
            lines=lines,
            multiline_string_lines=multiline_string_lines,
            check=check,
            smell_counts=smell_counts,
        )


def _run_semantic_detectors(
    *,
    filepath: str,
    content: str,
    lines: list[str],
    project_path: Path,
    smell_counts: dict[str, list[dict]],
    constants_by_key: dict[tuple[str, str], list[tuple[str, int]]],
    return_none_callable_default_providers: frozenset[CallableDefaultProvider],
) -> None:
    """Run semantic smell detectors for one file."""
    _detect_empty_except(filepath, lines, smell_counts)
    _detect_swallowed_errors(filepath, lines, smell_counts)
    detect_ast_smells(
        filepath,
        content,
        smell_counts,
        return_none_callable_default_providers=return_none_callable_default_providers,
    )
    detect_star_import_no_all(filepath, content, project_path, smell_counts)
    detect_vestigial_parameter(filepath, content, lines, smell_counts)
    collect_module_constants(filepath, content, constants_by_key)


def _dedupe_silent_except(smell_counts: dict[str, list[dict]]) -> None:
    """Drop silent_except where empty_except already owns the same line."""
    owned = {(e["file"], e["line"]) for e in smell_counts.get("empty_except", [])}
    silent = smell_counts.get("silent_except")
    if silent and owned:
        smell_counts["silent_except"] = [
            e for e in silent if (e["file"], e["line"]) not in owned
        ]


def detect_smells_runtime(
    path: Path,
    *,
    smell_checks: list[dict],
    is_test_path_fn,
    logger,
) -> tuple[list[dict], int]:
    """Detect Python code smell patterns. Returns (entries, total_files_checked)."""
    smell_counts: dict[str, list[dict]] = {smell["id"]: [] for smell in smell_checks}
    files = find_py_files(path)
    constants_by_key: dict[tuple[str, str], list[tuple[str, int]]] = {}

    loaded_files: list[LoadedSmellSource] = []
    for filepath in files:
        if is_test_path_fn(filepath):
            continue
        loaded = _read_smell_source_file(filepath, logger=logger)
        if loaded is None:
            continue
        content, lines = loaded
        loaded_files.append((filepath, content, lines))

    return_none_callable_default_providers = (
        _collect_callable_default_return_none_providers(loaded_files, path)
    )
    for filepath, content, lines in loaded_files:
        _scan_file_patterns(
            filepath=filepath,
            lines=lines,
            smell_checks=smell_checks,
            smell_counts=smell_counts,
        )
        _run_semantic_detectors(
            filepath=filepath,
            content=content,
            lines=lines,
            project_path=path,
            smell_counts=smell_counts,
            constants_by_key=constants_by_key,
            return_none_callable_default_providers=(
                return_none_callable_default_providers
            ),
        )

    detect_duplicate_constants(constants_by_key, smell_counts)
    _dedupe_silent_except(smell_counts)
    entries = build_sorted_entries(smell_checks, smell_counts, SEVERITY_ORDER)
    return entries, len(files)


__all__ = ["detect_smells_runtime"]
