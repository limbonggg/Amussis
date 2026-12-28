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
from amussis.engine._plan.triage.strategist_trajectories import dimension_name_for_issue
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


def _build_cluster_summary(
    cluster: dict[str, Any], completed_at: str
) -> CompletedClusterSummary:
    return CompletedClusterSummary(
        name=str(cluster.get("name", "")).strip() or "?",
        thesis=str(cluster.get("thesis", "")).strip(),
        issue_count=_count_or_zero(cluster.get("issue_count")),
        completed_at=completed_at,
    )


def _triage_complete_clusters(
    event: object,
) -> tuple[str, list[dict[str, Any]]] | None:
    if not isinstance(event, dict) or event.get("event_type") != "triage_complete":
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    cluster_summaries = payload.get("cluster_summaries")
    if not isinstance(cluster_summaries, list):
        return None
    clusters = [cluster for cluster in cluster_summaries if isinstance(cluster, dict)]
    return str(event.get("timestamp", "")), clusters


def completed_cluster_summary_from_progression(
    progression_events: list[dict[str, Any]],
) -> list[CompletedClusterSummary]:
    summaries: list[CompletedClusterSummary] = []
    for event in progression_events:
        parsed = _triage_complete_clusters(event)
        if parsed is None:
            continue
        completed_at, clusters = parsed
        summaries.extend(
            _build_cluster_summary(cluster, completed_at) for cluster in clusters
        )
    return summaries[-10:]


def _relevant_execution_entries(
    execution_log: Iterable[object], cutoff: datetime
) -> list[dict[str, Any]]:
    relevant: list[dict[str, Any]] = []
    for entry in execution_log:
        if not isinstance(entry, dict):
            continue
        timestamp = _parse_iso_datetime(entry.get("timestamp"))
        if timestamp is not None and timestamp < cutoff:
            continue
        relevant.append(entry)
    return relevant


def _entry_issue_count(entry: dict[str, Any]) -> int:
    issue_ids = entry.get("issue_ids")
    return len(coerce_sequence(issue_ids)) if isinstance(issue_ids, list) else 0


def _total_for_action(relevant: list[dict[str, Any]], action: str) -> int:
    return sum(
        _entry_issue_count(entry)
        for entry in relevant
        if entry.get("action") == action
    )


def execution_pattern_analysis(
    execution_log: Iterable[object],
    window_days: int = 30,
) -> ExecutionPatterns:
    cutoff = datetime.now(UTC) - timedelta(days=window_days)
    relevant = _relevant_execution_entries(execution_log, cutoff)
    total_resolved = _total_for_action(relevant, "resolve")
    total_done = _total_for_action(relevant, "done")
    total_skipped = _total_for_action(relevant, "skip")
    cluster_sizes = [
        _entry_issue_count(entry)
        for entry in relevant
        if entry.get("action") == "cluster_done"
        and isinstance(entry.get("issue_ids"), list)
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


def _recent_commit_records(
    records: list[dict[str, Any]], cutoff: datetime
) -> list[dict[str, Any]]:
    recent = []
    for record in records:
        recorded_at = _parse_iso_datetime(record.get("recorded_at"))
        if recorded_at is None or recorded_at >= cutoff:
            recent.append(record)
    return recent


def _commit_cluster_names(records: list[dict[str, Any]]) -> list[str]:
    names: set[str] = set()
    for record in records:
        name = str(record.get("cluster_name", "")).strip()
        if name:
            names.add(name)
    return sorted(names)


def _latest_commit_note(records: list[dict[str, Any]]) -> str | None:
    for record in reversed(records):
        note = str(record.get("note", "")).strip()
        if note:
            return note
    return None


def _committed_issue_total(records: list[dict[str, Any]]) -> int:
    return sum(
        len(coerce_sequence(record.get("issue_ids")))
        for record in records
        if isinstance(record.get("issue_ids"), list)
    )


def commit_history_analysis(
    commit_log: list[dict[str, Any]],
    *,
    window_days: int = 30,
) -> CommitHistoryInsights:
    cutoff = datetime.now(UTC) - timedelta(days=window_days)
    records = [record for record in commit_log if isinstance(record, dict)]
    recent = _recent_commit_records(records, cutoff)
    return CommitHistoryInsights(
        total_commits=len(records),
        recent_commits=len(recent),
        committed_issue_count=_committed_issue_total(records),
        latest_note=_latest_commit_note(records),
        recent_cluster_names=_commit_cluster_names(recent)[:10],
    )


def _prioritized_queue_ids(queue_order: Any) -> list[str]:
    return [
        issue_id
        for issue_id in queue_order
        if isinstance(issue_id, str)
        and not issue_id.startswith(("triage::", "workflow::", "subjective::"))
    ]


def _backlog_by_dimension(
    work_items: Any,
    prioritized_ids: list[str],
    skipped: Any,
) -> Counter[str]:
    backlog: Counter[str] = Counter()
    if not isinstance(work_items, dict):
        return backlog
    queued = set(prioritized_ids)
    skipped_ids = set(skipped.keys()) if isinstance(skipped, dict) else set()
    for issue_id, issue in work_items.items():
        if not isinstance(issue, dict) or str(issue.get("status", "")) != Status.OPEN:
            continue
        if issue_id in queued or issue_id in skipped_ids:
            continue
        backlog[dimension_name_for_issue(issue)] += 1
    return backlog


def _skipped_by_reason(skipped: Any) -> Counter[str]:
    counts: Counter[str] = Counter()
    if isinstance(skipped, dict):
        for entry in skipped.values():
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind", "")).strip() or "unknown"
            counts[kind] += 1
    return counts


def _cluster_names_with_issues(clusters: Any) -> list[str]:
    if not isinstance(clusters, dict):
        return []
    return [
        name
        for name, cluster in clusters.items()
        if isinstance(cluster, dict) and cluster.get("issue_ids")
    ]


def _list_length(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def lifecycle_inventory(
    state: StateModel,
    plan: PlanModel,
) -> dict[str, Any]:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    queue_order = coerce_sequence(plan.get("queue_order"))
    skipped = coerce_mapping(plan.get("skipped"))
    promoted_ids = coerce_sequence(plan.get("promoted_ids"))
    prioritized_ids = _prioritized_queue_ids(queue_order)
    backlog_by_dimension = _backlog_by_dimension(
        work_items, prioritized_ids, skipped
    )
    skipped_by_reason = _skipped_by_reason(skipped)
    clusters = coerce_mapping(plan.get("clusters"))
    cluster_names = _cluster_names_with_issues(clusters)

    return {
        "backlog_by_dimension": dict(sorted(backlog_by_dimension.items())),
        "skipped_by_reason": dict(sorted(skipped_by_reason.items())),
        "deferred_count": _list_length(plan.get("deferred")),
        "prioritized_ids": prioritized_ids,
        "cluster_names": sorted(cluster_names),
        "promoted_count": _list_length(promoted_ids),
    }


__all__ = [
    "CommitHistoryInsights",
    "CompletedClusterSummary",
    "ExecutionPatterns",
    "commit_history_analysis",
    "completed_cluster_summary_from_progression",
    "execution_pattern_analysis",
    "lifecycle_inventory",
]
