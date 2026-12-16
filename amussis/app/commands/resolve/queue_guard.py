"""Queue-order enforcement helpers for resolve command flows."""

from __future__ import annotations

import contextlib
import io
import logging

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import ConfigView, load_config
from amussis.base.enums import Status
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_execution_queue,
    collapse_clusters,
    queue_context,
)

from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from .plan_load import ResolvePlanAccess, load_resolve_plan_access

_logger = logging.getLogger(__name__)

build_work_queue = build_execution_queue


def _front_item_ids(front_item: dict) -> tuple[str, set[str]]:
    front_id = front_item["id"]
    front_ids = {front_id}
    if front_item.get("kind") != "cluster":
        return front_id, front_ids
    for member in front_item.get("members", []):
        front_ids.add(member["id"])
    return front_id, front_ids


def _resolve_target_ids(
    state: dict,
    patterns: list[str],
    clusters: dict,
    plan: dict,
) -> set[str]:
    """Resolve every pattern to concrete IDs, literals and detector/glob alike.

    Only literal issue IDs and cluster names were collected before, so a
    detector or path pattern (``smells``, ``src/a.py``) resolved issues through
    ``_matches_pattern`` while the guard saw nothing to check and waved it
    through. Reusing the resolve path's own resolver keeps the guard's view of
    "what this command will touch" identical to the mutation's.
    """
    resolved_ids: set[str] = set(
        resolve_ids_from_patterns(state, patterns, plan=plan, status_filter="all")
    )
    for pattern in patterns:
        if pattern in clusters:
            resolved_ids.update(coerce_sequence(clusters[pattern].get("issue_ids")))
            resolved_ids.add(pattern)
    return resolved_ids


def _filter_open_or_cluster_targets(
    resolved_ids: set[str],
    *,
    clusters: dict,
    issues: dict,
) -> set[str]:
    return {
        issue_id
        for issue_id in resolved_ids
        if (
            issue_id in clusters
            and any(
                issues.get(member_id, {}).get("status") == Status.OPEN
                for member_id in coerce_sequence(clusters[issue_id].get("issue_ids"))
            )
        )
        or (issue_id in issues and issues[issue_id].get("status") == Status.OPEN)
    }


def _front_planned_issue_ids(
    queue_order: list[str],
    *,
    issues: dict,
    depth: int,
) -> set[str]:
    """Return the first N live issue IDs from the persisted queue order."""
    if depth <= 0:
        return set()
    front: list[str] = []
    for issue_id in queue_order:
        issue = issues.get(issue_id)
        if not isinstance(issue, dict) or issue.get("status") != Status.OPEN:
            continue
        front.append(issue_id)
        if len(front) >= depth:
            break
    return set(front)


def _prune_front_covered_clusters(
    out_of_order: set[str],
    *,
    clusters: dict,
    issues: dict,
    front_ids: set[str],
) -> None:
    for cluster_id in list(out_of_order):
        if cluster_id not in clusters:
            continue
        alive_members = {
            issue_id
            for issue_id in coerce_sequence(clusters[cluster_id].get("issue_ids"))
            if issue_id in issues and issues[issue_id].get("status") == Status.OPEN
        }
        if alive_members and alive_members <= front_ids:
            out_of_order.discard(cluster_id)


def _print_queue_order_violation(front_id: str, out_of_order: set[str]) -> None:
    print(colorize("\n  Queue order violation: these items are not next in the plan queue:\n", "yellow"))
    for issue_id in sorted(out_of_order):
        print(f"    {issue_id}")
    print(colorize(f"\n  The current next item is: {front_id}", "dim"))
    print(colorize("  Items must be resolved in plan order. If you need to reprioritize:", "dim"))
    print(colorize("    amussis plan focus <cluster>                # scope next to this cluster; its members then resolve in any order", "dim"))
    print(colorize("    amussis plan reorder <pattern> top            # move to front", "dim"))
    print(colorize("    amussis plan skip <pattern> --reason '...'    # skip for now", "dim"))
    print(colorize("    amussis next                                  # see what's next\n", "dim"))


def _check_queue_order_guard(
    state: dict,
    patterns: list[str],
    status: str,
    *,
    plan_access: ResolvePlanAccess | None = None,
    announce: bool = True,
    remedy_out: list[str] | None = None,
) -> bool:
    """Warn and block if resolving items not at the front of the plan queue.

    *announce=False* decides without printing: a ``--force-resolve`` bypass
    still has to know that it stepped over the guard. *remedy_out* receives
    the plain-text remedy of a refusal.
    """
    if status != Status.FIXED:
        return False
    resolved_plan_access = plan_access or load_resolve_plan_access()
    plan = resolved_plan_access.usable_plan(
        behavior="Queue-order enforcement is disabled until plan loading succeeds.",
    )
    if plan is None:
        _logger.debug(
            "queue order guard skipped because no usable living plan is available",
        )
        return False
    queue_order = coerce_sequence(plan.get("queue_order"))
    if not queue_order:
        return False

    ctx = queue_context(
        state, plan=plan, config=ConfigView.from_mapping(load_config())
    )
    result = build_work_queue(
        state,
        options=QueueBuildOptions(
            count=None,
            include_subjective=True,
            subjective_threshold=ctx.target_strict,
            context=ctx,
        ),
    )
    items = result["items"]
    if not plan.get("active_cluster"):
        items = collapse_clusters(items, plan)
    if not items:
        return False

    clusters = coerce_mapping(plan.get("clusters"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    resolved_ids = _resolve_target_ids(state, patterns, clusters, plan)
    resolved_ids = _filter_open_or_cluster_targets(
        resolved_ids,
        clusters=clusters,
        issues=issues,
    )
    if not resolved_ids:
        return False

    resolved_issue_ids = {issue_id for issue_id in resolved_ids if issue_id in issues}
    if resolved_issue_ids:
        planned_front_ids = _front_planned_issue_ids(
            queue_order,
            issues=issues,
            depth=max(len(resolved_issue_ids), 1),
        )
        if resolved_issue_ids <= planned_front_ids:
            return False

    prefix_depth = max(len(resolved_ids), 1)
    front_ids: set[str] = set()
    front_id = items[0]["id"]
    for item in items[:prefix_depth]:
        _, item_ids = _front_item_ids(item)
        front_ids.update(item_ids)

    out_of_order = resolved_ids - front_ids
    _prune_front_covered_clusters(
        out_of_order,
        clusters=clusters,
        issues=issues,
        front_ids=front_ids,
    )
    # Focus is an explicit operator scoping decision: with an active cluster,
    # its members may resolve in any order. The guard's discipline — plan
    # order across the queue — is unchanged for everything unfocused.
    active = plan.get("active_cluster")
    if active and active in clusters:
        focused_ids = set(coerce_sequence(clusters[active].get("issue_ids")))
        focused_ids.add(active)
        out_of_order -= focused_ids
    if not out_of_order:
        return False

    if announce:
        _print_queue_order_violation(front_id, out_of_order)
    if remedy_out is not None:
        plain = io.StringIO()
        with contextlib.redirect_stdout(plain):
            _print_queue_order_violation(front_id, out_of_order)
        remedy_out.append(plain.getvalue().strip())
    return True


__all__ = ["_check_queue_order_guard"]
