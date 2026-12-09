"""Queue policy — how items enter and are visible in `amussis next`.

This module is documentation-grade code. It describes the queue model
and provides helpers that read from the canonical QueueSnapshot.
It is NOT a parallel source of truth — all real computation happens
in snapshot.py. This module provides:
  1. explain_queue() that renders a human-readable summary from a snapshot

ORDERING: plan["queue_order"] is the durable ordering source.
VISIBILITY: Phase gate re-resolved from items every build.
AUTO-PROMOTE: Detectors with auto_queue=True in the registry auto-inject.
The auto_queue decision lives in cluster_semantics.infer_cluster_execution_policy().
See snapshot.py for computation, ../../../dev/QUEUE_LIFECYCLE.md for lifecycle.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.output.terminal import safe_display
from amussis.engine._plan.cluster_semantics import (
    EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE,
)
from amussis.engine._plan.refresh_lifecycle import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    LIFECYCLE_PHASE_EXECUTE,
    LIFECYCLE_PHASE_REVIEW_INITIAL,
    LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
    LIFECYCLE_PHASE_SCAN,
    LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
    LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
    user_facing_mode,
)
from amussis.engine._work_queue.snapshot import QueueSnapshot


def _dependencies_by_cluster(
    plan: Mapping[str, Any] | None,
) -> dict[str, list[str]]:
    """Read declared dependencies without normalizing the persisted plan."""
    if plan is None:
        return {}
    dependencies: dict[str, list[str]] = {}
    for name, raw_cluster in coerce_mapping(plan.get("clusters")).items():
        if not isinstance(name, str):
            continue
        cluster = coerce_mapping(raw_cluster)
        dependencies[name] = [
            dependency
            for dependency in coerce_sequence(cluster.get("depends_on_clusters"))
            if isinstance(dependency, str)
        ]
    return dependencies


def cluster_dependency_warnings(
    plan: Mapping[str, Any] | None,
) -> dict[str, list[str]]:
    """Return read-only unknown-name, self-loop, and multi-node-cycle warnings."""
    dependencies = _dependencies_by_cluster(plan)
    warnings: dict[str, list[str]] = {}
    graph: dict[str, list[str]] = {}
    for name, declared in dependencies.items():
        graph[name] = []
        for dependency in declared:
            if dependency == name:
                warnings.setdefault(name, []).append(
                    f'Cluster "{name}" depends on itself.'
                )
            elif dependency not in dependencies:
                warnings.setdefault(name, []).append(
                    f'Cluster "{name}" depends on unknown cluster "{dependency}".'
                )
            else:
                graph[name].append(dependency)

    # Iterative DFS avoids imposing a recursion limit on malformed legacy plans.
    state: dict[str, int] = {}
    for root in graph:
        if state.get(root, 0):
            continue
        state[root] = 1
        path = [root]
        path_positions = {root: 0}
        stack = [(root, 0)]
        while stack:
            name, dependency_index = stack[-1]
            outgoing = graph[name]
            if dependency_index >= len(outgoing):
                stack.pop()
                state[name] = 2
                path_positions.pop(name, None)
                path.pop()
                continue

            dependency = outgoing[dependency_index]
            stack[-1] = (name, dependency_index + 1)
            dependency_state = state.get(dependency, 0)
            if dependency_state == 0:
                state[dependency] = 1
                path_positions[dependency] = len(path)
                path.append(dependency)
                stack.append((dependency, 0))
            elif dependency_state == 1:
                cycle = [*path[path_positions[dependency] :], dependency]
                warning = f"Dependency cycle: {' -> '.join(cycle)}."
                for cycle_member in cycle[:-1]:
                    member_warnings = warnings.setdefault(cycle_member, [])
                    if warning not in member_warnings:
                        member_warnings.append(warning)
    return warnings


def _visible_cluster_names(
    snapshot: QueueSnapshot,
    plan: Mapping[str, Any],
) -> set[str]:
    clusters = coerce_mapping(plan.get("clusters"))
    names_by_issue: dict[str, set[str]] = {}
    for name, raw_cluster in clusters.items():
        if not isinstance(name, str):
            continue
        cluster = coerce_mapping(raw_cluster)
        for issue_id in coerce_sequence(cluster.get("issue_ids")):
            if isinstance(issue_id, str):
                names_by_issue.setdefault(issue_id, set()).add(name)

    visible: set[str] = set()
    for item in snapshot.execution_items:
        item_id = item.get("id")
        if isinstance(item_id, str):
            visible.update(names_by_issue.get(item_id, set()))
            if item_id in clusters and item.get("kind") == "cluster":
                visible.add(item_id)
        plan_cluster = coerce_mapping(item.get("plan_cluster"))
        cluster_name = plan_cluster.get("name")
        if isinstance(cluster_name, str) and cluster_name in clusters:
            visible.add(cluster_name)
    return visible


def _dependency_explanation_lines(
    snapshot: QueueSnapshot,
    plan: Mapping[str, Any] | None,
) -> list[str]:
    """Explain persisted dependency metadata for visible clusters only."""
    if plan is None:
        return []
    clusters = coerce_mapping(plan.get("clusters"))
    visible = _visible_cluster_names(snapshot, plan)
    warnings = cluster_dependency_warnings(plan)
    lines: list[str] = []
    for name, raw_cluster in clusters.items():
        if not isinstance(name, str) or name not in visible:
            continue
        cluster = coerce_mapping(raw_cluster)
        details: list[str] = []
        dependencies = coerce_sequence(cluster.get("depends_on_clusters"))
        if dependencies:
            rendered_dependencies = ", ".join(
                safe_display(dependency, limit=0) for dependency in dependencies
            )
            details.append(f"depends on {rendered_dependencies}")
        for key in ("dependency_order", "priority", "execution_status"):
            value = cluster.get(key)
            if value is not None:
                details.append(f"{key}={safe_display(value, limit=0)}")
        if details:
            rendered_name = safe_display(name, limit=0)
            lines.append(f"      {rendered_name}: {'; '.join(details)}")
        for warning in warnings.get(name, []):
            lines.append(f"      WARNING: {safe_display(warning, limit=0)}")

    if not lines:
        return []
    return [
        "    Cluster dependency metadata (informational only):",
        "      Recorded dependencies: queue order and resolve eligibility are unchanged.",
        "      File-edit independence is not proven; parallel resolution is not permitted.",
        *lines,
    ]


def _count_auto_and_triage(
    plan: dict | None,
) -> tuple[int, list[str], int]:
    """Count auto-queued vs triage-promoted clusters from persisted semantics.

    Returns (auto_count, auto_cluster_names, triage_count).
    Names come from the actual persisted clusters, not the registry.
    """
    if not isinstance(plan, dict):
        return 0, [], 0
    auto_names: list[str] = []
    triage_count = 0
    for name, cluster in coerce_mapping(plan.get("clusters")).items():
        if not isinstance(cluster, dict):
            continue
        execution_status = cluster.get("execution_status", "")
        if execution_status != "active":
            continue
        policy = cluster.get("execution_policy", "")
        if policy == EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE:
            auto_names.append(name)
        else:
            triage_count += 1
    return len(auto_names), sorted(auto_names), triage_count


def explain_queue(snapshot: QueueSnapshot, plan: dict | None) -> str:
    """Render a human-readable queue explanation from the canonical snapshot.

    Reads snapshot.phase, snapshot.execution_items, snapshot.backlog_items,
    and count fields. Does NOT recompute anything — purely a view.
    """
    phase = snapshot.phase
    lines: list[str] = [f"    Mode: {user_facing_mode(phase)}"]

    execution_count = len(snapshot.execution_items)
    blocked_count = (
        snapshot.planned_objective_count
        if snapshot.planned_objective_count > 0
        else snapshot.objective_in_scope_count
    )
    objective_backlog_count = snapshot.objective_backlog_count

    if phase == LIFECYCLE_PHASE_REVIEW_INITIAL:
        lines.append(
            "    Why: Reviewing code quality dimensions before execution work appears."
        )
        lines.append(
            f"    After review: {snapshot.objective_in_scope_count} objective items will become available."
        )
    elif phase == LIFECYCLE_PHASE_EXECUTE:
        auto_count, auto_names, triage_count = _count_auto_and_triage(plan)
        lines.append(f"    Visible items: {execution_count}")
        if auto_count or triage_count:
            lines.append("    Plan clusters (all scopes):")
            if auto_count:
                names_str = ", ".join(auto_names)
                lines.append(
                    f"      Auto-queued: {auto_count} ({names_str})"
                )
            if triage_count:
                lines.append(f"      Triage-promoted: {triage_count}")
        lines.extend(_dependency_explanation_lines(snapshot, plan))
        if objective_backlog_count:
            lines.append(f"    Backlog: {objective_backlog_count} objective items (not in queue_order)")
    elif phase == LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT:
        lines.append(
            "    Why: Processing a planning step before execution resumes."
        )
        lines.append(
            f"    Blocked: {blocked_count} work items available after."
        )
    elif phase == LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT:
        lines.append(
            "    Why: Analyzing and prioritizing issues before execution resumes."
        )
        lines.append(
            f"    Blocked: {blocked_count} work items available after."
        )
    elif phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT:
        lines.append(
            "    Why: Scoring dimensions from review results before execution resumes."
        )
        lines.append(
            f"    Blocked: {blocked_count} work items available after."
        )
    elif phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT:
        lines.append(
            "    Why: Reviewing findings from the latest scan before execution resumes."
        )
        lines.append(
            f"    Blocked: {blocked_count} work items available after."
        )
    elif phase == LIFECYCLE_PHASE_SCAN:
        lines.append(
            "    Why: Cycle complete. Run `amussis scan` to start the next one."
        )
    else:
        lines.append(f"    Visible items: {execution_count}")

    return "\n".join(lines)


__all__ = [
    "cluster_dependency_warnings",
    "explain_queue",
]
