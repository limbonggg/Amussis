"""Enrichment and cluster-level validation helpers for triage stages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.base.coercions import coerce_mapping
from .enrich_checks_paths import _detail_paths

_LINE_SUFFIX_RE = re.compile(r":\d+(?:[-:]\d+)?$")
_EXT_SWAPS = {".ts": ".tsx", ".tsx": ".ts", ".js": ".jsx", ".jsx": ".js"}
_VALID_EFFORTS = {"trivial", "small", "medium", "large"}


def strip_line_suffix(path_str: str) -> str:
    """Remove trailing :N, :N-M, :N:M line-number suffixes from a path."""
    return _LINE_SUFFIX_RE.sub("", path_str)


def _manual_clusters_with_issues(plan: PlanModel):
    """Yield manual clusters that still carry issue IDs."""
    for name, cluster in coerce_mapping(plan.get("clusters")).items():
        if cluster.get("auto") or not cluster_issue_ids(cluster):
            continue
        yield name, cluster


def _cluster_steps(cluster: dict) -> list[dict]:
    """Return structured action steps for one cluster."""
    return [
        step
        for step in (cluster.get("action_steps") or [])
        if isinstance(step, dict)
    ]


def _path_exists_or_alt_exists(repo_root: Path, path_str: str) -> bool:
    """Return whether an in-repository path or ts/js sibling exists."""
    try:
        root = repo_root.resolve()
    except (OSError, RuntimeError, ValueError):
        return False

    candidate = root / strip_line_suffix(path_str).replace("\\", "/")
    alt_ext = _EXT_SWAPS.get(candidate.suffix)
    candidates = [candidate]
    if alt_ext:
        candidates.append(candidate.with_suffix(alt_ext))

    for item in candidates:
        try:
            resolved = item.resolve()
            if resolved.is_relative_to(root) and resolved.exists():
                return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False


def underspecified_steps(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, bare_count, total_count) for steps missing detail or issue_refs."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        bare = sum(
            1
            for step in steps
            if isinstance(step, dict) and (not step.get("detail") or not step.get("issue_refs"))
        )
        if bare > 0:
            results.append((name, bare, len(steps)))
    return results


def steps_with_bad_paths(plan: PlanModel, repo_root: Path) -> list[tuple[str, int, list[str]]]:
    """Return steps referencing file paths that don't exist on disk."""
    results: list[tuple[str, int, list[str]]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        for i, step in enumerate(_cluster_steps(cluster)):
            detail = step.get("detail", "")
            if not detail:
                continue
            bad = [
                path_str
                for path_str in _detail_paths(detail)
                if not _path_exists_or_alt_exists(repo_root, path_str)
            ]
            if bad:
                results.append((name, i + 1, bad))
    return results


def steps_without_effort(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, missing_count, total) for steps without effort tags."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        missing = sum(
            1 for step in steps if isinstance(step, dict) and step.get("effort") not in _VALID_EFFORTS
        )
        if missing:
            results.append((name, missing, len(steps)))
    return results


def cluster_file_overlaps(plan: PlanModel) -> list[tuple[str, str, list[str]]]:
    """Return pairs of clusters with overlapping file references in step details."""
    cluster_files: dict[str, set[str]] = {}
    for name, cluster in _manual_clusters_with_issues(plan):
        paths: set[str] = set()
        for step in _cluster_steps(cluster):
            paths.update(_detail_paths(step.get("detail", "")))
        if paths:
            cluster_files[name] = paths

    overlaps: list[tuple[str, str, list[str]]] = []
    names = sorted(cluster_files.keys())
    for i, left in enumerate(names):
        for right in names[i + 1 :]:
            shared = cluster_files[left] & cluster_files[right]
            if shared:
                overlaps.append((left, right, sorted(shared)))
    return overlaps


def _directory_prefix(path_str: str) -> str | None:
    """Return the two- or three-component directory prefix of a path."""
    parts = path_str.split("/")
    if len(parts) >= 3:
        return "/".join(parts[:3])
    if len(parts) >= 2:
        return "/".join(parts[:2])
    return None


def _cluster_directories(cluster: dict) -> set[str]:
    """Return directory prefixes referenced by a cluster's step details."""
    dirs: set[str] = set()
    for step in _cluster_steps(cluster):
        for path_str in _detail_paths(step.get("detail", "")):
            prefix = _directory_prefix(path_str)
            if prefix is not None:
                dirs.add(prefix)
    return dirs


def clusters_with_directory_scatter(
    plan: PlanModel,
    *,
    threshold: int = 5,
) -> list[tuple[str, int, list[str]]]:
    """Return clusters whose issues span too many unrelated directories."""
    results: list[tuple[str, int, list[str]]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        dirs = _cluster_directories(cluster)
        if len(dirs) >= threshold:
            results.append((name, len(dirs), sorted(dirs)[:6]))
    return results


def clusters_with_high_step_ratio(
    plan: PlanModel,
    *,
    max_ratio: float = 1.0,
) -> list[tuple[str, int, int, float]]:
    """Return clusters where step count exceeds issue count."""
    results: list[tuple[str, int, int, float]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = len(_cluster_steps(cluster))
        issues = len(cluster_issue_ids(cluster))
        if issues >= 3 and steps > 0:
            ratio = steps / issues
            if ratio > max_ratio:
                results.append((name, steps, issues, ratio))
    return results


def steps_missing_issue_refs(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, missing_count, total) for steps without issue_refs."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        missing = sum(1 for step in steps if not step.get("issue_refs"))
        if missing:
            results.append((name, missing, len(steps)))
    return results


def steps_with_vague_detail(plan: PlanModel, repo_root: Path) -> list[tuple[str, int, str]]:
    """Return steps with detail too vague to be executor-ready."""
    del repo_root
    results: list[tuple[str, int, str]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        for i, step in enumerate(_cluster_steps(cluster)):
            detail = step.get("detail", "")
            if not detail or not _detail_paths(detail):
                results.append((name, i + 1, step.get("title", "(no title)")))
    return results


def _wontfixed_ids(plan: dict) -> set[str]:
    """Return issue IDs marked wontfixed or skipped in a plan."""
    wontfixed: set[str] = set()
    for fid, issue in coerce_mapping(plan.get("issues")).items():
        if isinstance(issue, dict) and issue.get("status") in (Status.WONTFIX, "skipped"):
            wontfixed.add(fid)
    for fid in coerce_mapping(plan.get("wontfix")):
        wontfixed.add(fid)
    return wontfixed


def _stale_issue_refs(step: dict, wontfixed: set[str]) -> list[str]:
    """Return a step's issue refs that point at wontfixed/skipped issues."""
    return [ref for ref in (step.get("issue_refs") or []) if ref in wontfixed]


def steps_referencing_skipped_issues(plan: dict) -> list[tuple[str, int, list[str]]]:
    """Return steps whose issue_refs include wontfixed/skipped issues."""
    wontfixed = _wontfixed_ids(plan)
    if not wontfixed:
        return []
    results: list[tuple[str, int, list[str]]] = []
    view = cast(PlanModel, plan)
    for name, cluster in _manual_clusters_with_issues(view):
        for i, step in enumerate(_cluster_steps(cluster)):
            stale = _stale_issue_refs(step, wontfixed)
            if stale:
                results.append((name, i + 1, stale))
    return results


__all__ = [
    "cluster_file_overlaps",
    "clusters_with_directory_scatter",
    "clusters_with_high_step_ratio",
    "steps_missing_issue_refs",
    "steps_referencing_skipped_issues",
    "steps_with_bad_paths",
    "steps_with_vague_detail",
    "steps_without_effort",
    "strip_line_suffix",
    "underspecified_steps",
]
