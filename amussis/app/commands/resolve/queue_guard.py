"""Queue-order enforcement helpers for resolve command flows."""

from __future__ import annotations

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


def _cluster_has_open_member(cluster_id: str, clusters: dict, issues: dict) -> bool:
    if cluster_id not in clusters:
        return False
    return any(
        issues.get(member_id, {}).get("status") == Status.OPEN
        for member_id in coerce_sequence(clusters[cluster_id].get("issue_ids"))
    )


def _issue_is_open(issue_id: str, issues: dict) -> bool:
    return issue_id in issues and issues[issue_id].get("status") == Status.OPEN


def _filter_open_or_cluster_targets(
    resolved_ids: set[str],
    *,
    clusters: dict,
    issues: dict,
) -> set[str]:
    return {
        issue_id
        for issue_id in resolved_ids
        if _cluster_has_open_member(issue_id, clusters, issues)
        or _issue_is_open(issue_id, issues)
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


def _min_planned_position(
    item_ids: set[str], positions: dict[str, int]
) -> int | None:
    planned_positions = [
        positions[issue_id] for issue_id in item_ids if issue_id in positions
    ]
    if not planned_positions:
        return None
    return min(planned_positions)


def _visible_queue_rows(
    items: list[dict],
    positions: dict[str, int],
    target_ids: set[str],
) -> tuple[dict[str, int], list[tuple[int, int]]]:
    target_render_positions: dict[str, int] = {}
    visible_rows: list[tuple[int, int]] = []
    for item_position, item in enumerate(items):
        _, item_ids = _front_item_ids(item)
        target_here = target_ids.intersection(item_ids)
        if target_here:
            for target_id in target_here:
                target_render_positions.setdefault(target_id, item_position)
            continue
        planned_position = _min_planned_position(item_ids, positions)
        if planned_position is not None:
            visible_rows.append((item_position, planned_position))
    return target_render_positions, visible_rows


def _has_visible_before(visible_positions: list[int], position: int) -> bool:
    for visible_position in visible_positions:
        if visible_position < position:
            return True
    return False


def _is_blocked_target(
    target_id: str,
    target_render_positions: dict[str, int],
    positions: dict[str, int],
    visible_render_positions: list[int],
    visible_queue_positions: list[int],
) -> bool:
    target_render_position = target_render_positions.get(target_id)
    if target_render_position is not None:
        return _has_visible_before(visible_render_positions, target_render_position)
    queue_position = positions.get(target_id)
    if queue_position is None:
        return False
    return _has_visible_before(visible_queue_positions, queue_position)


def _visible_planned_predecessor_targets(
    items: list[dict],
    *,
    queue_order: list[str],
    target_ids: set[str],
) -> set[str]:
    """Return targets with a visible queue-backed row ahead of them.

    The planned-front shortcut may ignore unplanned synthetic rows, but not
    a served row backed by ``queue_order``. Rows containing a target are the
    same requested cluster/batch unit, not predecessors. For a visible target
    use rendered order; for an unserved target use its persisted queue position.
    """
    positions = {
        issue_id: position for position, issue_id in enumerate(queue_order)
    }
    target_render_positions, visible_rows = _visible_queue_rows(
        items, positions, target_ids
    )
    visible_render_positions = [row[0] for row in visible_rows]
    visible_queue_positions = [row[1] for row in visible_rows]
    blocked: set[str] = set()
    for target_id in target_ids:
        if _is_blocked_target(
            target_id,
            target_render_positions,
            positions,
            visible_render_positions,
            visible_queue_positions,
        ):
            blocked.add(target_id)
    return blocked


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


def _load_guard_plan(
    plan_access: ResolvePlanAccess | None,
) -> tuple[dict, list[str]] | None:
    resolved_plan_access = plan_access or load_resolve_plan_access()
    plan = resolved_plan_access.usable_plan(
        behavior="Queue-order enforcement is disabled until plan loading succeeds.",
    )
    if plan is None:
        _logger.debug(
            "queue order guard skipped because no usable living plan is available",
        )
        return None
    queue_order = coerce_sequence(plan.get("queue_order"))
    if not queue_order:
        return None
    return plan, queue_order


def _queue_guard_items(
    state: dict, plan: dict, *, read_only_config: bool = False
) -> list[dict]:
    config = load_config(read_only=True) if read_only_config else load_config()
    ctx = queue_context(state, plan=plan, config=ConfigView.from_mapping(config))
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
    return items


def _state_issues(state: dict) -> dict:
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def _resolved_guard_targets(
    state: dict, patterns: list[str], plan: dict
) -> tuple[set[str], dict, dict]:
    clusters = coerce_mapping(plan.get("clusters"))
    issues = _state_issues(state)
    resolved_ids = _resolve_target_ids(state, patterns, clusters, plan)
    resolved_ids = _filter_open_or_cluster_targets(
        resolved_ids,
        clusters=clusters,
        issues=issues,
    )
    return resolved_ids, clusters, issues


def _planned_visible_predecessors(
    resolved_ids: set[str],
    *,
    items: list[dict],
    queue_order: list[str],
    issues: dict,
) -> set[str] | None:
    resolved_issue_ids = {issue_id for issue_id in resolved_ids if issue_id in issues}
    if not resolved_issue_ids:
        return set()
    planned_visible_predecessors = _visible_planned_predecessor_targets(
        items,
        queue_order=queue_order,
        target_ids=resolved_ids,
    )
    planned_front_ids = _front_planned_issue_ids(
        queue_order,
        issues=issues,
        depth=max(len(resolved_issue_ids), 1),
    )
    if resolved_issue_ids <= planned_front_ids and not planned_visible_predecessors:
        return None
    return planned_visible_predecessors


def _front_item_and_ids(
    items: list[dict], resolved_ids: set[str]
) -> tuple[str, set[str]]:
    prefix_depth = max(len(resolved_ids), 1)
    front_ids: set[str] = set()
    front_id = items[0]["id"]
    for item in items[:prefix_depth]:
        _, item_ids = _front_item_ids(item)
        front_ids.update(item_ids)
    return front_id, front_ids


def _out_of_order_ids(
    resolved_ids: set[str],
    planned_visible_predecessors: set[str],
    *,
    clusters: dict,
    issues: dict,
    front_ids: set[str],
) -> set[str]:
    out_of_order = resolved_ids - front_ids
    out_of_order.update(planned_visible_predecessors)
    _prune_front_covered_clusters(
        out_of_order,
        clusters=clusters,
        issues=issues,
        front_ids=front_ids,
    )
    return out_of_order


def _focused_cluster_ids(plan: dict, clusters: dict) -> set[str]:
    # Focus is an explicit operator scoping decision: with an active cluster,
    # its members may resolve in any order. The guard's discipline — plan
    # order across the queue — is unchanged for everything unfocused.
    active = plan.get("active_cluster")
    if not (active and active in clusters):
        return set()
    focused_ids = set(coerce_sequence(clusters[active].get("issue_ids")))
    focused_ids.add(active)
    return focused_ids


def _check_queue_order_guard(
    state: dict,
    patterns: list[str],
    status: str,
    *,
    plan_access: ResolvePlanAccess | None = None,
    read_only_config: bool = False,
) -> bool:
    """Warn and block if resolving items not at the front of the plan queue.

    The planned-front shortcut ignores only unplanned synthetic rows: a
    visible row backed by ``queue_order`` still gates a target behind it,
    including a served workflow action. Stale and unserved entries do not gate.
    """
    if status != Status.FIXED:
        return False
    loaded = _load_guard_plan(plan_access)
    if loaded is None:
        return False
    plan, queue_order = loaded
    items = _queue_guard_items(
        state, plan, read_only_config=read_only_config
    )
    if not items:
        return False
    resolved_ids, clusters, issues = _resolved_guard_targets(
        state, patterns, plan
    )
    if not resolved_ids:
        return False
    planned_visible_predecessors = _planned_visible_predecessors(
        resolved_ids,
        items=items,
        queue_order=queue_order,
        issues=issues,
    )
    if planned_visible_predecessors is None:
        return False
    front_id, front_ids = _front_item_and_ids(items, resolved_ids)
    out_of_order = _out_of_order_ids(
        resolved_ids,
        planned_visible_predecessors,
        clusters=clusters,
        issues=issues,
        front_ids=front_ids,
    )
    out_of_order -= _focused_cluster_ids(plan, clusters)
    if not out_of_order:
        return False

    _print_queue_order_violation(front_id, out_of_order)
    return True


__all__ = ["_check_queue_order_guard"]
