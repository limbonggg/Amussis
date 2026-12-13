"""Enrichment and cluster-level validation helpers for triage stages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.base.coercions import coerce_mapping

# Path extraction is one left-to-right scan, not a backtracking pattern:
# _TOKEN_RE matches maximal runs of path characters in a single pass, then
# each token is validated segment by segment exactly once. No position is
# retried with a shorter prefix, so each character is visited a bounded
# number of times and a detail string of length n costs O(n) — including
# hostile slash-heavy text with no extension to match.
_TOKEN_RE = re.compile(r"[\w@+.\-/\\]+")
_URL_RE = re.compile(r"https?://[^\s\"'<>`)\]]+")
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


def _is_ascii_letter(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _is_extension_char(char: str) -> bool:
    return (
        char in "+_"
        or _is_ascii_letter(char)
        or "0" <= char <= "9"
    )


def _segment_extension_end(text: str, seg_start: int, seg_end: int) -> int | None:
    """Return just past the extension in one segment, or None if it has none.

    The extension follows the last dot that is preceded by a non-empty stem
    and followed by a letter; it runs over letters, digits, underscores and
    plus signs (so ``main.c++`` keeps its suffix). Scanning backwards for
    that dot visits each segment character once.
    """
    for dot in range(seg_end - 1, seg_start, -1):
        if text[dot] == "." and dot + 1 < seg_end and _is_ascii_letter(text[dot + 1]):
            end = dot + 1
            while end < seg_end and _is_extension_char(text[end]):
                end += 1
            return end
    return None


def _token_match_end(text: str, start: int, end: int) -> int | None:
    """Return just past the extension of the last filename-like segment in a token.

    A filename segment only counts when a directory part precedes it: at
    least one character plus a separator (so a lone leading ``/`` does not
    qualify ``/file.py``, while ``/outside/src/file.py`` does). Earlier
    segments keep their match when a later segment has no usable
    extension, mirroring the prefix a greedy pattern would return.
    """
    match_end: int | None = None
    seg_start = start
    pos = start
    while pos <= end:
        if pos == end or text[pos] in "/\\":
            seg_end = pos
            if seg_start - start >= 2:
                ext_end = _segment_extension_end(text, seg_start, seg_end)
                if ext_end is not None:
                    match_end = ext_end
            if pos == end:
                break
            seg_start = pos + 1
        pos += 1
    return match_end


def _is_schemeless_url(token: str) -> bool:
    """Return whether a token starts with a dotted host segment.

    ``docs.python.org/3/...`` and ``example.com/src/file.py`` are URLs, not
    in-repository paths: their first segment is a host name made of
    alphanumeric/hyphen labels ending in an alphabetic TLD of length >= 2.
    """
    sep_positions = [pos for pos in (token.find("/"), token.find("\\")) if pos >= 0]
    if not sep_positions:
        return False
    labels = token[: min(sep_positions)].split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not label or any(
            not (char.isascii() and (char.isalnum() or char == "-")) for char in label
        ):
            return False
    tld = labels[-1]
    return len(tld) >= 2 and tld.isascii() and tld.isalpha()


def _line_suffix_end(text: str, start: int) -> int:
    """Return just past an optional ``:N``, ``:N-M`` or ``:N:M`` suffix at ``start``."""
    if start >= len(text) or text[start] != ":":
        return start
    end = start + 1
    while end < len(text) and "0" <= text[end] <= "9":
        end += 1
    if end == start + 1:
        return start
    if end < len(text) and text[end] in "-:":
        extra_end = end + 1
        while extra_end < len(text) and "0" <= text[extra_end] <= "9":
            extra_end += 1
        if extra_end > end + 1:
            return extra_end
    return end


def _detail_paths(detail: str) -> list[str]:
    """Extract file paths from one step detail string.

    Scheme URLs are blanked first; schemeless URLs are skipped per token.
    Backslash separators are normalized to ``/`` so existence checks and
    directory grouping see one spelling on every platform.
    """
    if not detail:
        return []
    cleaned = _URL_RE.sub(" ", detail)
    paths: list[str] = []
    for token_match in _TOKEN_RE.finditer(cleaned):
        start, end = token_match.span()
        if _is_schemeless_url(token_match.group()):
            continue
        match_end = _token_match_end(cleaned, start, end)
        if match_end is None:
            continue
        suffix_end = _line_suffix_end(cleaned, match_end)
        paths.append(cleaned[start:suffix_end].replace("\\", "/"))
    return paths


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


def clusters_with_directory_scatter(
    plan: PlanModel,
    *,
    threshold: int = 5,
) -> list[tuple[str, int, list[str]]]:
    """Return clusters whose issues span too many unrelated directories."""
    results: list[tuple[str, int, list[str]]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        dirs: set[str] = set()
        for step in _cluster_steps(cluster):
            for path_str in _detail_paths(step.get("detail", "")):
                parts = path_str.split("/")
                if len(parts) >= 3:
                    dirs.add("/".join(parts[:3]))
                elif len(parts) >= 2:
                    dirs.add("/".join(parts[:2]))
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
            if not detail:
                results.append((name, i + 1, step.get("title", "(no title)")))
                continue
            has_path = bool(_detail_paths(detail))
            if len(detail) < 80 and not has_path:
                results.append((name, i + 1, step.get("title", "(no title)")))
    return results


def steps_referencing_skipped_issues(plan: dict) -> list[tuple[str, int, list[str]]]:
    """Return steps whose issue_refs include wontfixed/skipped issues."""
    wontfixed = set()
    for fid, issue in coerce_mapping(plan.get("issues")).items():
        if isinstance(issue, dict) and issue.get("status") in (Status.WONTFIX, "skipped"):
            wontfixed.add(fid)
    for fid in coerce_mapping(plan.get("wontfix")):
        wontfixed.add(fid)

    if not wontfixed:
        return []

    results: list[tuple[str, int, list[str]]] = []
    view = cast(PlanModel, plan)
    for name, cluster in _manual_clusters_with_issues(view):
        for i, step in enumerate(_cluster_steps(cluster)):
            refs = step.get("issue_refs") or []
            stale = [ref for ref in refs if ref in wontfixed]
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
