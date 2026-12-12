"""Execution-lifecycle computations for the triage strategist stage."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.triage.strategist_trajectories import _dimension_name_for_issue
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


@dataclass(frozen=True)
class CompletedClusterSummary:
    name: str
    thesis: str
    issue_count: int
    completed_at: str


@dataclass(frozen=True)
class ExecutionPatterns:
    total_resolved: int
    total_skipped: int
    total_done: int
    skip_rate: float
    avg_cluster_size: float


@dataclass(frozen=True)
class CommitHistoryInsights:
    total_commits: int
    recent_commits: int
    committed_issue_count: int
    latest_note: str | None
    recent_cluster_names: list[str]


def _parse_iso_datetime(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _count_or_zero(value: object) -> int:
    """Read a persisted count; an unreadable one contributes nothing."""
    count = coerce_count(value)
    return 0 if count is None else count


def completed_cluster_summary_from_progression(
    progression_events: list[dict[str, Any]],
) -> list[CompletedClusterSummary]:
    summaries: list[CompletedClusterSummary] = []
    for event in progression_events:
        if not isinstance(event, dict) or event.get("event_type") != "triage_complete":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        completed_at = str(event.get("timestamp", ""))
        cluster_summaries = payload.get("cluster_summaries")
        if not isinstance(cluster_summaries, list):
            continue
        for cluster in cluster_summaries:
            if not isinstance(cluster, dict):
                continue
            summaries.append(
                CompletedClusterSummary(
                    name=str(cluster.get("name", "")).strip() or "?",
                    thesis=str(cluster.get("thesis", "")).strip(),
                    issue_count=_count_or_zero(cluster.get("issue_count")),
                    completed_at=completed_at,
                )
            )
    return summaries[-10:]


def completed_cluster_summary_from_plan(
    plan: PlanModel,
    meta: dict[str, Any],
) -> list[CompletedClusterSummary]:
    last_completed_at = str(meta.get("last_completed_at", ""))
    completed: object = plan.get("completed_clusters", [])
    summaries: list[CompletedClusterSummary] = []
    if not isinstance(completed, list):
        return summaries
    for cluster in completed:
        if not isinstance(cluster, dict):
            continue
        completed_at = str(cluster.get("completed_at", ""))
        if last_completed_at and completed_at and completed_at <= last_completed_at:
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        summaries.append(
            CompletedClusterSummary(
                name=str(cluster.get("name", "")).strip() or "?",
                thesis=str(cluster.get("thesis") or cluster.get("description") or "").strip(),
                issue_count=len(issue_ids) if isinstance(issue_ids, list) else 0,
                completed_at=completed_at,
            )
        )
    return summaries[-10:]


def execution_pattern_analysis(
    execution_log: Iterable[object],
    window_days: int = 30,
) -> ExecutionPatterns:
    cutoff = datetime.now(UTC) - timedelta(days=window_days)
    relevant: list[dict[str, Any]] = []
    for entry in execution_log:
        if not isinstance(entry, dict):
            continue
        timestamp = _parse_iso_datetime(entry.get("timestamp"))
        if timestamp is not None and timestamp < cutoff:
            continue
        relevant.append(entry)
    total_resolved = sum(
        len(coerce_sequence(entry.get("issue_ids"))) if isinstance(entry.get("issue_ids"), list) else 0
        for entry in relevant
        if entry.get("action") == "resolve"
    )
    total_done = sum(
        len(coerce_sequence(entry.get("issue_ids"))) if isinstance(entry.get("issue_ids"), list) else 0
        for entry in relevant
        if entry.get("action") == "done"
    )
    total_skipped = sum(
        len(coerce_sequence(entry.get("issue_ids"))) if isinstance(entry.get("issue_ids"), list) else 0
        for entry in relevant
        if entry.get("action") == "skip"
    )
    cluster_sizes = [
        len(coerce_sequence(entry.get("issue_ids")))
        for entry in relevant
        if entry.get("action") == "cluster_done" and isinstance(entry.get("issue_ids"), list)
    ]
    denominator = total_resolved + total_done + total_skipped
    skip_rate = round(total_skipped / denominator, 3) if denominator else 0.0
    avg_cluster_size = round(sum(cluster_sizes) / len(cluster_sizes), 2) if cluster_sizes else 0.0
    return ExecutionPatterns(
        total_resolved=total_resolved,
        total_skipped=total_skipped,
        total_done=total_done,
        skip_rate=skip_rate,
        avg_cluster_size=avg_cluster_size,
    )


def commit_history_analysis(
    commit_log: list[dict[str, Any]],
    *,
    window_days: int = 30,
) -> CommitHistoryInsights:
    cutoff = datetime.now(UTC) - timedelta(days=window_days)
    records = [record for record in commit_log if isinstance(record, dict)]
    recent = []
    for record in records:
        recorded_at = _parse_iso_datetime(record.get("recorded_at"))
        if recorded_at is None or recorded_at >= cutoff:
            recent.append(record)
    cluster_names = sorted(
        {
            str(record.get("cluster_name", "")).strip()
            for record in recent
            if str(record.get("cluster_name", "")).strip()
        }
    )
    latest_note = None
    for record in reversed(records):
        note = str(record.get("note", "")).strip()
        if note:
            latest_note = note
            break
    return CommitHistoryInsights(
        total_commits=len(records),
        recent_commits=len(recent),
        committed_issue_count=sum(
            len(coerce_sequence(record.get("issue_ids")))
            for record in records
            if isinstance(record.get("issue_ids"), list)
        ),
        latest_note=latest_note,
        recent_cluster_names=cluster_names[:10],
    )


def lifecycle_inventory(
    state: StateModel,
    plan: PlanModel,
) -> dict[str, Any]:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    queue_order = coerce_sequence(plan.get("queue_order"))
    skipped = coerce_mapping(plan.get("skipped"))
    promoted_ids = coerce_sequence(plan.get("promoted_ids"))
    prioritized_ids = [
        issue_id
        for issue_id in queue_order
        if isinstance(issue_id, str)
        and not issue_id.startswith(("triage::", "workflow::", "subjective::"))
    ]
    backlog_by_dimension: Counter[str] = Counter()
    if isinstance(work_items, dict):
        queued = set(prioritized_ids)
        skipped_ids = set(skipped.keys()) if isinstance(skipped, dict) else set()
        for issue_id, issue in work_items.items():
            if not isinstance(issue, dict) or str(issue.get("status", "")) != Status.OPEN:
                continue
            if issue_id in queued or issue_id in skipped_ids:
                continue
            backlog_by_dimension[_dimension_name_for_issue(issue)] += 1

    skipped_by_reason: Counter[str] = Counter()
    if isinstance(skipped, dict):
        for entry in skipped.values():
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind", "")).strip() or "unknown"
            skipped_by_reason[kind] += 1

    clusters = coerce_mapping(plan.get("clusters"))
    cluster_names = [
        name
        for name, cluster in clusters.items()
        if isinstance(cluster, dict) and cluster.get("issue_ids")
    ] if isinstance(clusters, dict) else []

    return {
        "backlog_by_dimension": dict(sorted(backlog_by_dimension.items())),
        "skipped_by_reason": dict(sorted(skipped_by_reason.items())),
        "deferred_count": len(plan.get("deferred", [])) if isinstance(plan.get("deferred"), list) else 0,
        "prioritized_ids": prioritized_ids,
        "cluster_names": sorted(cluster_names),
        "promoted_count": len(promoted_ids) if isinstance(promoted_ids, list) else 0,
    }


__all__ = [
    "CommitHistoryInsights",
    "CompletedClusterSummary",
    "ExecutionPatterns",
    "commit_history_analysis",
    "completed_cluster_summary_from_plan",
    "completed_cluster_summary_from_progression",
    "execution_pattern_analysis",
    "lifecycle_inventory",
]
