"""Context section builders extracted from holistic selection module."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import rel_to_project, resolve_path
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.intelligence.review._context.patterns import (
    ERROR_PATTERNS as _ERROR_PATTERNS,
)
from amussis.intelligence.review._context.patterns import (
    FUNC_NAME_RE as _FUNC_NAME_RE,
)
from amussis.intelligence.review._context.patterns import (
    extract_imported_names as _extract_imported_names,
)
from amussis.intelligence.review.context import dep_graph_lookup, file_excerpt, importer_count

if TYPE_CHECKING:
    from amussis.languages.framework import LangRuntimeContract


def architecture_context(lang: LangRuntimeContract, file_contents: dict[str, str]) -> dict[str, Any]:
    arch: dict[str, Any] = {}
    if not lang.dep_graph:
        return arch

    importer_counts = {}
    for filepath, entry in lang.dep_graph.items():
        entry_importer_count = importer_count(entry)
        if entry_importer_count > 0:
            importer_counts[rel_to_project(filepath)] = entry_importer_count
    top_imported = sorted(importer_counts.items(), key=lambda item: -item[1])[:10]
    arch["god_modules"] = [
        {"file": filepath, "importers": count, "excerpt": file_excerpt(filepath) or ""}
        for filepath, count in top_imported
        if count >= 5
    ]
    arch["top_imported"] = dict(top_imported)
    return arch


def coupling_context(file_contents: dict[str, str]) -> dict[str, Any]:
    coupling: dict[str, Any] = {}
    module_level_io = []
    for filepath, content in file_contents.items():
        for idx, raw_line in enumerate(content.splitlines()[:50]):
            stripped = raw_line.strip()
            if stripped.startswith(
                ("def ", "class ", "async def ", "if ", "#", "@", "import ", "from ")
            ):
                continue
            if re.search(
                r"\b(?:open|connect|requests?\.|urllib|subprocess|os\.system)\b",
                stripped,
            ):
                module_level_io.append(
                    {
                        "file": rel_to_project(filepath),
                        "line": idx + 1,
                        "code": stripped[:100],
                    }
                )
    if module_level_io:
        coupling["module_level_io"] = module_level_io[:20]
    return coupling


def _canonical_directory(filepath: str) -> str | None:
    """Return the file's project-relative parent directory with a trailing slash."""
    parent = PurePosixPath(rel_to_project(filepath)).parent
    if parent.as_posix() == ".":
        return None
    return f"{parent.as_posix()}/"


def naming_conventions_context(file_contents: dict[str, str]) -> dict[str, Any]:
    dir_styles: dict[str, Counter] = {}
    for filepath, content in file_contents.items():
        dir_name = _canonical_directory(filepath)
        if dir_name is None:
            continue
        counter = dir_styles.setdefault(dir_name, Counter())
        for name in _FUNC_NAME_RE.findall(content):
            if "_" in name and name.islower():
                counter["snake_case"] += 1
            elif name[0].islower() and any(ch.isupper() for ch in name):
                counter["camelCase"] += 1
            elif name[0].isupper():
                counter["PascalCase"] += 1
    return {
        name: dict(counter.most_common(3))
        for name, counter in dir_styles.items()
        if sum(counter.values()) >= 3
    }


def sibling_behavior_context(file_contents: dict[str, str], hook=None) -> dict[str, Any]:
    """Sibling import-pattern outliers per directory.

    *hook*, when provided, maps file paths to imported names contributed by
    the language (e.g. Rust ``crate::``/``super::`` uses); its names union
    with the generic python-shaped extraction per file.
    """
    hook_imports: dict[str, set[str]] = {}
    if callable(hook):
        computed = hook(file_contents)
        if isinstance(computed, dict):
            for path, names in computed.items():
                if isinstance(names, (list, tuple, set, frozenset)):
                    hook_imports[str(path)] = {str(name) for name in names}
    boilerplate_names = frozenset({"__init__.py", "conftest.py", "setup.py", "__main__.py"})
    dir_imports: dict[str, dict[str, set[str]]] = {}
    for filepath, content in file_contents.items():
        file_rel = rel_to_project(filepath)
        canonical = PurePosixPath(file_rel)
        if canonical.name in boilerplate_names:
            continue
        if canonical.parent.as_posix() == ".":
            continue
        dir_name = f"{canonical.parent.as_posix()}/"
        dir_imports.setdefault(dir_name, {})[file_rel] = _extract_imported_names(content)
        if hook_imports:
            dir_imports[dir_name][file_rel] |= hook_imports.get(
                filepath, set()
            ) | hook_imports.get(file_rel, set())

    sibling_behavior: dict[str, Any] = {}
    for dir_name, file_names_map in dir_imports.items():
        total = len(file_names_map)
        if total < 3:
            continue
        name_counts: Counter = Counter()
        for names in file_names_map.values():
            for name in names:
                name_counts[name] += 1
        threshold = total * 0.6
        shared = {name: count for name, count in name_counts.items() if count >= threshold}
        if not shared:
            continue
        outliers = []
        for file_rel, names in file_names_map.items():
            missing = [name for name in shared if name not in names]
            if missing:
                outliers.append({"file": file_rel, "missing": sorted(missing)})
        if not outliers:
            continue
        sibling_behavior[dir_name] = {
            "shared_patterns": {
                name: {"count": count, "total": total}
                for name, count in sorted(shared.items(), key=lambda item: -item[1])
            },
            "outliers": sorted(outliers, key=lambda item: len(item["missing"]), reverse=True),
        }
    return sibling_behavior


def error_strategy_context(file_contents: dict[str, str]) -> dict[str, Any]:
    dir_errors: dict[str, Counter] = {}
    for filepath, content in file_contents.items():
        dir_name = _canonical_directory(filepath)
        if dir_name is None:
            continue
        counter = dir_errors.setdefault(dir_name, Counter())
        for pattern_name, pattern in _ERROR_PATTERNS.items():
            matches = pattern.findall(content)
            if matches:
                counter[pattern_name] += len(matches)
    return {
        name: dict(counter.most_common(5))
        for name, counter in dir_errors.items()
        if sum(counter.values()) >= 2
    }


def in_allowed_files(filepath: str, allowed_files: set[str] | None) -> bool:
    if allowed_files is None:
        return True
    return rel_to_project(filepath) in allowed_files


def dependencies_context(
    state: StateModel,
    *,
    allowed_files: set[str] | None = None,
) -> dict[str, Any]:
    cycle_issues = []
    raw_issues: object = work_items_of(state) or coerce_mapping(state.get("issues"))
    issues = raw_issues if isinstance(raw_issues, dict) else {}
    for issue in issues.values():
        if not isinstance(issue, dict):
            continue
        if issue.get("detector") != "cycles" or issue.get("status") != "open":
            continue
        if not in_allowed_files(issue.get("file", ""), allowed_files):
            continue
        cycle_issues.append(issue)
    if not cycle_issues:
        return {}
    return {
        "existing_cycles": len(cycle_issues),
        "cycle_summaries": [issue["summary"][:120] for issue in cycle_issues[:10]],
    }


_TEST_FILES_LIMIT = 20


def _representative_test_files(lang: LangRuntimeContract) -> list[str]:
    """Rank TEST-zone files from the lang zone map by size, then path.

    ``file_contents`` at review-prepare time is production-scoped (test-zone
    files are filtered out by ``select_holistic_files``), so the only route
    to representative test files here is ``lang.zone_map`` -- rebuilt by
    ``setup_lang`` from the same discovery pass at prepare time. Sizes come
    from a cheap ``stat``; a missing file ranks as size 0 and the path
    tiebreak keeps the selection deterministic either way. Larger test
    files carry more coupling/fragility/snapshot signal for the rubric.
    """
    zone_map = getattr(lang, "zone_map", None)
    if zone_map is None:
        return []
    items_fn = getattr(zone_map, "items", None)
    if callable(items_fn):
        pairs = list(items_fn())
    else:
        all_files_fn = getattr(zone_map, "all_files", None)
        get_fn = getattr(zone_map, "get", None)
        if not callable(all_files_fn) or not callable(get_fn):
            return []
        pairs = [(filepath, get_fn(filepath)) for filepath in all_files_fn()]

    ranked: list[tuple[int, str]] = []
    seen: set[str] = set()
    for filepath, zone in pairs:
        if getattr(zone, "value", zone) != "test":
            continue
        rel_path = rel_to_project(filepath)
        if not rel_path or rel_path == "." or rel_path.startswith(".."):
            continue
        if rel_path in seen:
            continue
        seen.add(rel_path)
        try:
            size = Path(resolve_path(rel_path)).stat().st_size
        except OSError:
            # A zone entry with no file on disk is phantom evidence: the
            # reviewer would burn a reading slot on a guaranteed failure.
            continue
        ranked.append((-size, rel_path))
    ranked.sort()
    return [rel_path for _, rel_path in ranked[:_TEST_FILES_LIMIT]]


def testing_context(
    lang: LangRuntimeContract,
    state: StateModel,
    file_contents: dict[str, str],
    *,
    allowed_files: set[str] | None = None,
) -> dict[str, Any]:
    testing: dict[str, Any] = {"total_files": len(file_contents)}
    test_files = _representative_test_files(lang)
    if test_files:
        testing["test_files"] = test_files
    if not lang.dep_graph:
        return testing

    tc_issues = {
        rel_to_project(issue["file"])
        for issue in (work_items_of(state) or coerce_mapping(state.get("issues"))).values()
        if issue.get("detector") == "test_coverage"
        and issue.get("status") == "open"
        and in_allowed_files(issue.get("file", ""), allowed_files)
    }
    if not tc_issues:
        return testing

    critical_untested: list[dict[str, Any]] = []
    for filepath in tc_issues:
        entry = dep_graph_lookup(lang.dep_graph, filepath)
        entry_importer_count = importer_count(entry)
        if entry_importer_count >= 3:
            critical_untested.append(
                {"file": filepath, "importers": entry_importer_count}
            )
    # ``tc_issues`` is a set: its iteration order changes with the process hash
    # seed, so the sort must decide every tie on its own or the ten-file cutoff
    # keeps different files in different processes.  The path is already the
    # canonical project-relative spelling, which makes the tiebreak total.
    testing["critical_untested"] = sorted(
        critical_untested,
        key=lambda item: (-item["importers"], item["file"]),
    )[:10]
    return testing


def api_surface_context(lang: LangRuntimeContract, file_contents: dict[str, str]) -> dict[str, Any]:
    api_surface_fn = getattr(lang, "review_api_surface_fn", None)
    if not callable(api_surface_fn):
        return {}
    computed = api_surface_fn(file_contents)
    return computed if isinstance(computed, dict) else {}


__all__ = [
    "api_surface_context",
    "architecture_context",
    "coupling_context",
    "dependencies_context",
    "error_strategy_context",
    "in_allowed_files",
    "naming_conventions_context",
    "sibling_behavior_context",
    "testing_context",
]
