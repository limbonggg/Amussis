"""Pure data collection helpers for the triage strategist stage.

This module is the facade: it keeps the shared dataclasses and the
``collect_strategist_input`` collector, re-exporting the computation
families from ``strategist_trajectories`` and ``strategist_lifecycle``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import scan_count_total
from amussis.engine._plan.triage.core import detect_recurring_patterns
from amussis.engine._plan.triage.strategist_lifecycle import (
    CommitHistoryInsights,
    CompletedClusterSummary,
    ExecutionPatterns,
    commit_history_analysis,
    completed_cluster_summary_from_plan,
    completed_cluster_summary_from_progression,
    execution_pattern_analysis,
    lifecycle_inventory,
)
from amussis.engine._plan.triage.strategist_trajectories import (
    DebtTrajectory,
    DimensionTrajectory,
    FileChurnEntry,
    ReworkLoopEntry,
    ScoreTrajectory,
    _ACTIVELY_RESOLVED_STATUSES,
    _as_float,
    dimension_trajectories,
    file_churn_hotspots,
    rework_loop_detection,
    score_trajectory,
    wontfix_debt_trajectory,
)
from amussis.engine.contracts.issues import is_review_work_item
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


@dataclass(frozen=True)
class StrategistInput:
    score_trajectory: ScoreTrajectory
    dimension_trajectories: dict[str, DimensionTrajectory]
    file_churn: list[FileChurnEntry]
    rework_loops: list[ReworkLoopEntry]
    completed_clusters: list[CompletedClusterSummary]
    execution_patterns: ExecutionPatterns
    debt_trajectory: DebtTrajectory
    commit_history: CommitHistoryInsights
    recurring_patterns: dict[str, dict[str, list[str]]]
    current_dimension_scores: dict[str, Any]
    open_issue_count: int
    scan_count: int
    backlog_by_dimension: dict[str, int]
    skipped_by_reason: dict[str, int]
    deferred_count: int
    prioritized_ids: list[str]
    cluster_names: list[str]
    promoted_count: int

    def to_prompt_payload(self) -> dict[str, Any]:
        return {
            "score_trajectory": asdict(self.score_trajectory),
            "dimension_trajectories": {
                name: asdict(entry) for name, entry in self.dimension_trajectories.items()
            },
            "file_churn": [asdict(entry) for entry in self.file_churn],
            "rework_loops": [asdict(entry) for entry in self.rework_loops],
            "completed_clusters": [asdict(entry) for entry in self.completed_clusters],
            "execution_patterns": asdict(self.execution_patterns),
            "debt_trajectory": asdict(self.debt_trajectory),
            "commit_history": asdict(self.commit_history),
            "recurring_patterns": self.recurring_patterns,
            "current_dimension_scores": self.current_dimension_scores,
            "open_issue_count": self.open_issue_count,
            "scan_count": self.scan_count,
            "backlog_by_dimension": self.backlog_by_dimension,
            "skipped_by_reason": self.skipped_by_reason,
            "deferred_count": self.deferred_count,
            "prioritized_ids": self.prioritized_ids,
            "cluster_names": self.cluster_names,
            "promoted_count": self.promoted_count,
        }


def _open_review_and_resolved_review_issues(
    state: StateModel,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    open_review: dict[str, dict[str, Any]] = {}
    resolved_review: dict[str, dict[str, Any]] = {}
    for issue_id, issue in work_items.items():
        if not isinstance(issue, dict) or not is_review_work_item(issue):
            continue
        status = str(issue.get("status", ""))
        if status == Status.OPEN:
            open_review[issue_id] = cast(dict[str, Any], issue)
        elif status in _ACTIVELY_RESOLVED_STATUSES or issue.get("resolved_at"):
            resolved_review[issue_id] = cast(dict[str, Any], issue)
    return open_review, resolved_review


def collect_strategist_input(
    state: StateModel,
    plan: PlanModel,
    *,
    lookback_scans: int = 5,
    progression_events: list[dict[str, Any]] | None = None,
) -> StrategistInput:
    scan_history = state.get("scan_history", []) if isinstance(state.get("scan_history"), list) else []
    meta = coerce_mapping(plan.get("epic_triage_meta")) if isinstance(plan.get("epic_triage_meta"), dict) else {}
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    open_review, resolved_review = _open_review_and_resolved_review_issues(state)
    recurring = detect_recurring_patterns(open_review, resolved_review)
    progression = progression_events or []
    completed_clusters = completed_cluster_summary_from_progression(progression)
    if not completed_clusters:
        completed_clusters = completed_cluster_summary_from_plan(plan, meta)

    inventory = lifecycle_inventory(state, plan)

    _plan_start = coerce_mapping(plan.get("plan_start_scores"))
    _prev_start = coerce_mapping(plan.get("previous_plan_start_scores"))
    _start_strict = _as_float(_plan_start.get("strict")) if _plan_start else None
    _prev_strict = _as_float(_prev_start.get("strict")) if _prev_start else None
    _cycle_start = max(filter(None, [_start_strict, _prev_strict]), default=None)

    return StrategistInput(
        score_trajectory=score_trajectory(scan_history, window=lookback_scans, cycle_start_score=_cycle_start),
        dimension_trajectories=dimension_trajectories(
            scan_history,
            coerce_mapping(state.get("dimension_scores")) if isinstance(state.get("dimension_scores"), dict) else {},
            work_items if isinstance(work_items, dict) else {},
            window=lookback_scans,
        ),
        file_churn=file_churn_hotspots(work_items if isinstance(work_items, dict) else {}),
        rework_loops=rework_loop_detection(work_items if isinstance(work_items, dict) else {}),
        completed_clusters=completed_clusters,
        execution_patterns=execution_pattern_analysis(
            coerce_sequence(plan.get("execution_log")) if isinstance(plan.get("execution_log"), list) else []
        ),
        debt_trajectory=wontfix_debt_trajectory(
            scan_history,
            work_items if isinstance(work_items, dict) else {},
            coerce_mapping(state.get("dimension_scores")) if isinstance(state.get("dimension_scores"), dict) else {},
        ),
        commit_history=commit_history_analysis(
            coerce_sequence(plan.get("commit_log")) if isinstance(plan.get("commit_log"), list) else []
        ),
        recurring_patterns=recurring,
        current_dimension_scores=coerce_mapping(state.get("dimension_scores")) if isinstance(state.get("dimension_scores"), dict) else {},
        open_issue_count=sum(
            1
            for issue in (work_items or {}).values()
            if isinstance(issue, dict) and str(issue.get("status", "")) == Status.OPEN
        ),
        scan_count=(
            total if (total := scan_count_total(state)) is not None else len(scan_history)
        ),
        backlog_by_dimension=inventory["backlog_by_dimension"],
        skipped_by_reason=inventory["skipped_by_reason"],
        deferred_count=inventory["deferred_count"],
        prioritized_ids=inventory["prioritized_ids"],
        cluster_names=inventory["cluster_names"],
        promoted_count=inventory["promoted_count"],
    )


__all__ = [
    "CommitHistoryInsights",
    "CompletedClusterSummary",
    "DebtTrajectory",
    "DimensionTrajectory",
    "ExecutionPatterns",
    "FileChurnEntry",
    "ReworkLoopEntry",
    "ScoreTrajectory",
    "StrategistInput",
    "collect_strategist_input",
    "commit_history_analysis",
    "completed_cluster_summary_from_plan",
    "completed_cluster_summary_from_progression",
    "dimension_trajectories",
    "execution_pattern_analysis",
    "file_churn_hotspots",
    "lifecycle_inventory",
    "rework_loop_detection",
    "score_trajectory",
    "wontfix_debt_trajectory",
]
