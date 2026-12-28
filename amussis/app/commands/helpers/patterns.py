"""Pattern -> issue-ID resolution shared across plan command capabilities."""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

from amussis.state_ops import match_issues
from amussis.engine.work_queue import QueueBuildOptions, build_work_queue
from amussis.engine.plan_state import PlanModel
from amussis.state_io import StateModel

from amussis.engine.plan_state import cluster_issue_ids
from amussis.base.coercions import coerce_mapping, coerce_sequence


def _append_unique(issue_id: str, seen: set[str], result: list[str]) -> None:
    if issue_id in seen:
        return
    seen.add(issue_id)
    result.append(issue_id)


def _collect_plan_ids(plan: PlanModel | None) -> set[str]:
    plan_ids: set[str] = set()
    if plan is None:
        return plan_ids
    plan_ids.update(coerce_sequence(plan.get("queue_order")))
    plan_ids.update(coerce_mapping(plan.get("skipped")).keys())
    for cluster in coerce_mapping(plan.get("clusters")).values():
        plan_ids.update(cluster_issue_ids(cluster))
    return plan_ids


def _collect_queue_ids(state: StateModel, plan: PlanModel | None) -> set[str]:
    """Return IDs currently visible in the active queue (including synthetic IDs)."""
    queue = build_work_queue(
        state,
        options=QueueBuildOptions(
            count=None,
            plan=plan,
        ),
    )
    out: set[str] = set()
    for item in queue.get("items", []):
        issue_id = item.get("id")
        if isinstance(issue_id, str) and issue_id:
            out.add(issue_id)
    return out


def _queue_pattern_matches(queue_ids: set[str], pattern: str) -> list[str]:
    """Match a plan pattern against queue IDs (supports literals + globs)."""
    if pattern in queue_ids:
        return [pattern]
    matches: list[str] = []
    for issue_id in queue_ids:
        if issue_id == pattern:
            matches.append(issue_id)
            continue
        if "*" in pattern and fnmatch.fnmatch(issue_id, pattern):
            matches.append(issue_id)
            continue
        if issue_id.startswith(pattern):
            matches.append(issue_id)
    return sorted(set(matches))


def _append_matches(
    issue_ids: Iterable[str], seen: set[str], result: list[str]
) -> None:
    for issue_id in issue_ids:
        _append_unique(issue_id, seen, result)


def _append_issue_matches(
    matches: list[dict], seen: set[str], result: list[str]
) -> bool:
    if not matches:
        return False
    _append_matches((issue["id"] for issue in matches), seen, result)
    return True


def _resolve_direct_pattern(
    state: StateModel,
    pattern: str,
    matches: list[dict],
    plan_ids: set[str],
    seen: set[str],
    result: list[str],
) -> bool:
    if pattern in plan_ids and pattern not in state["work_items"]:
        _append_unique(pattern, seen, result)
        return True
    if _append_issue_matches(matches, seen, result):
        return True
    if pattern in plan_ids:
        _append_unique(pattern, seen, result)
        return True
    return pattern in state["work_items"]


def _resolve_from_plan_or_queue(
    state: StateModel,
    pattern: str,
    *,
    plan: PlanModel | None,
    plan_ids: set[str],
    queue_ids: set[str] | None,
    seen: set[str],
    result: list[str],
) -> tuple[set[str] | None, bool]:
    plan_matches = _queue_pattern_matches(plan_ids, pattern)
    if plan_matches:
        _append_matches(plan_matches, seen, result)
        return queue_ids, True
    if queue_ids is None:
        queue_ids = _collect_queue_ids(state, plan)
    queue_matches = _queue_pattern_matches(queue_ids, pattern)
    if queue_matches:
        _append_matches(queue_matches, seen, result)
        return queue_ids, True
    return queue_ids, False


def _append_cluster_matches(
    plan: PlanModel | None,
    pattern: str,
    seen: set[str],
    result: list[str],
) -> None:
    if plan is None:
        return
    clusters = coerce_mapping(plan.get("clusters"))
    if pattern not in clusters:
        return
    _append_matches(cluster_issue_ids(clusters[pattern]), seen, result)


def _resolve_single_pattern(
    state: StateModel,
    pattern: str,
    *,
    plan: PlanModel | None,
    plan_ids: set[str],
    queue_ids: set[str] | None,
    seen: set[str],
    result: list[str],
    status_filter: str,
) -> set[str] | None:
    matches = match_issues(state, pattern, status_filter=status_filter)
    if _resolve_direct_pattern(state, pattern, matches, plan_ids, seen, result):
        return queue_ids
    queue_ids, matched = _resolve_from_plan_or_queue(
        state,
        pattern,
        plan=plan,
        plan_ids=plan_ids,
        queue_ids=queue_ids,
        seen=seen,
        result=result,
    )
    if matched:
        return queue_ids
    _append_cluster_matches(plan, pattern, seen, result)
    return queue_ids


def resolve_ids_from_patterns(
    state: StateModel,
    patterns: list[str],
    *,
    plan: PlanModel | None = None,
    status_filter: str = "open",
) -> list[str]:
    """Resolve one or more patterns to a deduplicated list of issue IDs.

    When *plan* is provided, literal IDs that exist only in the plan
    (e.g. ``subjective::*`` synthetic items) are included even if they
    have no corresponding entry in ``state["work_items"]``.
    """
    seen: set[str] = set()
    result: list[str] = []
    plan_ids = _collect_plan_ids(plan)
    queue_ids: set[str] | None = None

    for pattern in patterns:
        queue_ids = _resolve_single_pattern(
            state,
            pattern,
            plan=plan,
            plan_ids=plan_ids,
            queue_ids=queue_ids,
            seen=seen,
            result=result,
            status_filter=status_filter,
        )

    return result


__all__ = ["resolve_ids_from_patterns"]
