"""Aggregate mechanical detector issues into structured evidence clusters.

Reads all state issues and produces signal clusters organized for holistic
review context enrichment.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel

from .clusters.complexity import _build_complexity_hotspots
from .clusters.consistency import _build_duplicate_clusters, _build_naming_drift
from .clusters.dependency import (
    _build_boundary_violations,
    _build_dead_code,
    _build_deferred_import_density,
    _build_private_crossings,
)
from .clusters.error_state import _build_error_hotspots, _build_mutable_globals
from .clusters.organization import (
    _build_flat_dir_issues,
    _build_large_file_distribution,
)
from .clusters.security import (
    _build_security_hotspots,
    _build_signal_density,
    _build_systemic_patterns,
)


def _normalize_allowed_files(
    allowed_files: set[str] | list[str] | tuple[str, ...] | None,
) -> set[str] | None:
    """Normalize optional allowed-file scope to slash-normalized relative paths."""
    if allowed_files is None:
        return None
    out: set[str] = set()
    for raw in allowed_files:
        file_path = raw.strip().replace("\\", "/")
        if file_path:
            out.add(file_path)
    return out


def _normalize_issue_file(filepath: Any) -> str:
    if not isinstance(filepath, str):
        return ""
    return filepath.strip().replace("\\", "/")


def _open_issue_file(
    issue: Any, allowed_scope: set[str] | None
) -> str | None:
    if not isinstance(issue, dict):
        return None
    if issue.get("status") != "open":
        return None
    normalized_file = _normalize_issue_file(issue.get("file", ""))
    if allowed_scope is not None and normalized_file not in allowed_scope:
        return None
    return normalized_file


def _record_smell(
    issue: Mapping[str, Any],
    normalized_file: str,
    smell_counter: Counter[str],
    smell_files: dict[str, list[str]],
) -> None:
    detail = coerce_mapping(issue.get("detail"))
    smell_id = detail.get("smell_id", "")
    if smell_id:
        smell_counter[smell_id] += 1
        smell_files[smell_id].append(normalized_file)


def _record_issue(
    issue: Mapping[str, Any],
    normalized_file: str,
    by_detector: dict[str, list[Mapping[str, Any]]],
    by_file: dict[str, list[Mapping[str, Any]]],
    smell_counter: Counter[str],
    smell_files: dict[str, list[str]],
) -> None:
    det = issue.get("detector", "")
    if det:
        by_detector[det].append(issue)
    if normalized_file and normalized_file != ".":
        by_file[normalized_file].append(issue)
    if det == "smells":
        _record_smell(issue, normalized_file, smell_counter, smell_files)


def _collect_issue_groups(
    issues: Mapping[str, Any],
    allowed_scope: set[str] | None,
) -> tuple[
    dict[str, list[Mapping[str, Any]]],
    dict[str, list[Mapping[str, Any]]],
    Counter[str],
    dict[str, list[str]],
]:
    by_detector: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    by_file: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    smell_counter: Counter[str] = Counter()
    smell_files: dict[str, list[str]] = defaultdict(list)

    for issue in issues.values():
        normalized_file = _open_issue_file(issue, allowed_scope)
        if normalized_file is None:
            continue
        _record_issue(
            issue,
            normalized_file,
            by_detector,
            by_file,
            smell_counter,
            smell_files,
        )
    return by_detector, by_file, smell_counter, smell_files


def _add_if_present(evidence: dict[str, Any], key: str, value: Any) -> None:
    if value:
        evidence[key] = value


def gather_mechanical_evidence(
    state: StateModel,
    *,
    allowed_files: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Aggregate open issues into evidence clusters for holistic review."""
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not issues:
        return {}
    allowed_scope = _normalize_allowed_files(allowed_files)
    by_detector, by_file, smell_counter, smell_files = _collect_issue_groups(
        issues, allowed_scope
    )
    if not by_detector:
        return {}

    evidence: dict[str, Any] = {}
    builders = (
        ("complexity_hotspots", _build_complexity_hotspots(by_detector, by_file)),
        ("error_hotspots", _build_error_hotspots(by_detector)),
        ("mutable_globals", _build_mutable_globals(by_detector)),
        ("boundary_violations", _build_boundary_violations(by_detector)),
        ("dead_code", _build_dead_code(by_detector)),
        ("private_crossings", _build_private_crossings(by_detector)),
        ("deferred_import_density", _build_deferred_import_density(by_file)),
        ("duplicate_clusters", _build_duplicate_clusters(by_detector)),
        ("naming_drift", _build_naming_drift(by_detector)),
        ("flat_dir_issues", _build_flat_dir_issues(by_detector)),
        ("large_file_distribution", _build_large_file_distribution(by_detector)),
        ("security_hotspots", _build_security_hotspots(by_detector)),
        ("signal_density", _build_signal_density(by_file)),
        ("systemic_patterns", _build_systemic_patterns(smell_counter, smell_files)),
        ("package_size_census", _build_package_size_census(by_file)),
    )
    for key, value in builders:
        _add_if_present(evidence, key, value)
    return evidence


def _package_name(filepath: str) -> str:
    parts = filepath.replace("\\", "/").split("/")
    return parts[0] if parts else filepath


def _issue_file_loc(issues: list[Mapping[str, Any]]) -> int:
    file_loc = 0
    for issue in issues:
        if issue.get("detector") != "structural":
            continue
        detail = coerce_mapping(issue.get("detail"))
        loc_val = detail.get("loc", 0)
        if isinstance(loc_val, int | float) and loc_val > file_loc:
            file_loc = int(loc_val)
    return file_loc


def _build_package_size_census(
    by_file: dict[str, list[Mapping[str, Any]]],
) -> list[dict]:
    """Compute LOC per top-level package.  Flag packages >15% of codebase."""
    pkg_loc: dict[str, int] = {}
    for filepath, issues in by_file.items():
        pkg = _package_name(filepath)
        file_loc = _issue_file_loc(issues)
        if file_loc == 0:
            file_loc = 1
        pkg_loc[pkg] = pkg_loc.get(pkg, 0) + file_loc

    total_loc = sum(pkg_loc.values())
    if total_loc == 0:
        return []

    results = []
    for pkg, loc in sorted(pkg_loc.items(), key=lambda kv: -kv[1]):
        pct = round(100 * loc / total_loc, 1)
        results.append({
            "package": pkg,
            "loc": loc,
            "pct_of_total": pct,
            "disproportionate": pct > 15,
        })
    return results


__all__ = ["gather_mechanical_evidence"]
