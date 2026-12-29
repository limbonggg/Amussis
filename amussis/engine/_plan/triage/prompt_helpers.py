"""Rendering and tally helpers kept beside :mod:`amussis.engine._plan.triage.prompt`.

Split out so the prompt module stays within its size ratchet while its
mechanical-backlog renderer stays below the complexity limits.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.prompt_text import fence_lines


def append_backlog_header(
    parts: list[str],
    *,
    total: int,
    clustered_count: int,
    auto_cluster_count: int,
    unclustered_count: int,
) -> None:
    parts.append(
        "## Auto-cluster candidates "
        f"({total} items: {clustered_count} in "
        f"{auto_cluster_count} auto-clusters, {unclustered_count} unclustered)"
    )
    parts.append(
        "These are detector-created findings grouped by rule type. Each auto-cluster "
        "is a first-class triage candidate — decide its fate just like review issues."
    )


def append_backlog_guidance(parts: list[str], include_guidance: bool) -> None:
    if not include_guidance:
        return
    parts.append(
        "You MUST make an explicit decision for each auto-cluster listed below. "
        "Include every auto-cluster in your `auto_cluster_decisions` output with one of: "
        "promote (add to active queue with a priority position), "
        "skip (with a specific reason — e.g. 'mostly false positives per sampling'), "
        "defer (keep in backlog — revisit after higher-impact work is done), or "
        "break_up (split into smaller sub-clusters with a reason).\n\n"
        "IMPORTANT: Prioritize code quality fixes (dead code, naming, smells, duplication, "
        "structural issues) BEFORE test coverage. Writing tests for sloppy code locks in the "
        "slop. Clean up the code first, then add tests to protect the clean version. "
        "Defer test_coverage clusters unless code quality dimensions are already above 80%."
    )


def append_auto_cluster_heading(parts: list[str], include_guidance: bool) -> None:
    if include_guidance:
        parts.append("### Auto-clusters (decision required for each)")
        parts.append(
            "Each cluster below includes a statistical summary with severity breakdown "
            "and sample issues. Decide for each: promote, skip (with reason), or break_up."
        )
        return
    parts.append("### Auto-clusters")
    parts.append(
        "Each cluster below includes a statistical summary with severity breakdown "
        "and sample issues."
    )


def append_more_clusters_note(
    parts: list[str],
    rendered_clusters: list[tuple[str, dict, int]],
    visible_clusters: list[tuple[str, dict, int]],
) -> None:
    if len(rendered_clusters) <= len(visible_clusters):
        return
    remaining = rendered_clusters[len(visible_clusters) :]
    remaining_issues = sum(item[2] for item in remaining)
    parts.append(
        f"- ... and {len(remaining)} more clusters ({remaining_issues} issues)"
    )


def cluster_stats_counts(
    members: Sequence[Mapping[str, Any]],
) -> tuple[Counter[str], Counter[str], Counter[str]]:
    severities: Counter[str] = Counter()
    confidences: Counter[str] = Counter()
    rules: Counter[str] = Counter()
    for member in members:
        detail = coerce_mapping(member.get("detail"))
        severities[detail.get("severity", "unknown")] += 1
        rules[detail.get("kind", detail.get("test_name", "unknown"))] += 1
        confidences[str(member.get("confidence", "medium"))] += 1
    return severities, confidences, rules


def cluster_stats_samples(members: Sequence[Mapping[str, Any]]) -> list[str]:
    sample_strs: list[str] = []
    for member in members:
        file_path = member.get("file", "")
        summary = str(member.get("summary", ""))[:80]
        sample_strs.append(f"{file_path}: {summary}")
    return sample_strs


def clustered_backlog_ids(
    objective_backlog_issues: dict[str, dict],
    auto_clusters: dict[str, dict],
) -> set[str]:
    clustered_ids: set[str] = set()
    for cluster in auto_clusters.values():
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        clustered_ids.update(
            issue_id
            for issue_id in issue_ids
            if isinstance(issue_id, str) and issue_id in objective_backlog_issues
        )
    return clustered_ids


def unclustered_backlog(
    objective_backlog_issues: dict[str, dict], clustered_ids: set[str]
) -> dict[str, dict]:
    return {
        issue_id: issue
        for issue_id, issue in objective_backlog_issues.items()
        if issue_id not in clustered_ids
    }


def auto_cluster_count(
    auto_clusters: dict[str, dict], objective_backlog_issues: dict[str, dict]
) -> int:
    return sum(
        1 for cluster in auto_clusters.values()
        if any(
            isinstance(issue_id, str) and issue_id in objective_backlog_issues
            for issue_id in coerce_sequence(cluster.get("issue_ids"))
        )
    )


def rendered_auto_clusters(
    auto_clusters: dict[str, dict], objective_backlog_issues: dict[str, dict]
) -> list[tuple[str, dict, int]]:
    rendered_clusters: list[tuple[str, dict, int]] = []
    for name, cluster in auto_clusters.items():
        raw_issue_ids = coerce_sequence(cluster.get("issue_ids"))
        member_count = sum(
            1 for issue_id in raw_issue_ids
            if isinstance(issue_id, str) and issue_id in objective_backlog_issues
        )
        if member_count > 0:
            rendered_clusters.append((name, cluster, member_count))
    return rendered_clusters


def confidence_sort_key(issue: Mapping[str, Any]) -> int:
    confidence = str(issue.get("confidence", "medium")).lower()
    order = {"high": 0, "medium": 1, "low": 2}
    return order.get(confidence, 1)


def append_unclustered_backlog(
    parts: list[str], unclustered: dict[str, dict]
) -> None:
    if not unclustered:
        return
    parts.append(
        f"### Unclustered items ({len(unclustered)} items — needs human judgment or isolated findings)"
    )
    parts.append(
        "Promote individually with `amussis plan promote <issue-id>`, or group related items into a manual cluster."
    )
    sample_ids = sorted(
        unclustered,
        key=lambda issue_id: (
            confidence_sort_key(unclustered[issue_id]),
            issue_id,
        ),
    )[:10]
    unclustered_entries: list[str] = []
    for issue_id in sample_ids:
        issue = unclustered[issue_id]
        confidence = str(issue.get("confidence", "medium"))
        summary = str(issue.get("summary", "(no summary)"))
        unclustered_entries.append(f"- [{confidence}] {issue_id} — {summary}")
    parts.append(fence_lines(unclustered_entries, origin="unclustered_issues"))
    if len(unclustered) > len(sample_ids):
        parts.append(
            f"- ... and {len(unclustered) - len(sample_ids)} more unclustered items"
        )
