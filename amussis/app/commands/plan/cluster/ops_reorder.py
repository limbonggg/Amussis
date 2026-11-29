"""Cluster reorder handlers."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.app.commands.plan.reorder_handlers import resolve_target
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import (
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    move_items,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence


def _resolve_item_position(
    position: str,
    target: str | None,
    item_ids: list[str],
    ordered_slice: list[str],
    cluster_member_set: set[str],
    cluster_name: str,
    state: dict,
    plan: dict,
) -> tuple[str, str | None, int | None] | None:
    """Resolve where items should be positioned within a cluster."""
    item_set = set(item_ids)

    if position in ("top", "bottom"):
        return _resolve_edge_position(position, item_ids, ordered_slice, item_set)

    if position in ("before", "after"):
        return _resolve_relative_position(
            position,
            target,
            cluster_member_set,
            cluster_name,
            state,
            plan,
            item_set=item_set,
        )
    if position in ("up", "down"):
        return _resolve_member_offset(position, target, ordered_slice, item_set)

    return (position, None, None)


def _resolve_edge_position(
    position: str,
    item_ids: list[str],
    ordered_slice: list[str],
    item_set: set[str],
) -> tuple[str, str | None, int | None] | None:
    if position == "top":
        first_non_item = next((fid for fid in ordered_slice if fid not in item_set), None)
        if first_non_item is None or set(ordered_slice[: len(item_ids)]) == item_set:
            print(colorize("  Already at the top of the cluster.", "yellow"))
            return None
        return ("before", first_non_item, None)

    last_non_item = next((fid for fid in reversed(ordered_slice) if fid not in item_set), None)
    if last_non_item is None or set(ordered_slice[-len(item_ids) :]) == item_set:
        print(colorize("  Already at the bottom of the cluster.", "yellow"))
        return None
    return ("after", last_non_item, None)


def _resolve_relative_position(
    position: str,
    target: str | None,
    cluster_member_set: set[str],
    cluster_name: str,
    state: dict,
    plan: dict,
    *,
    item_set: set[str],
) -> tuple[str, str | None, int | None]:
    if target is None:
        raise UsageError(
            f"'{position}' requires a target. Example: --item PAT {position} TARGET"
        )
    target_ids = resolve_ids_from_patterns(state, [target], plan=plan)
    if not target_ids:
        raise UsageError(f"No match for target {target!r}.")
    resolved_target = target_ids[0]
    if resolved_target not in cluster_member_set:
        raise UsageError(f"Target {resolved_target!r} is not in cluster {cluster_name!r}.")
    # queue.py's relative-position lookup falls back to index 0/len for an id
    # absent from queue_order, so a cluster member that is not queued would
    # silently send the item to top/bottom — same class as the unresolvable
    # name above.
    if resolved_target not in coerce_sequence(plan.get("queue_order")):
        raise UsageError(
            f"Target {resolved_target!r} is in cluster {cluster_name!r} but not in the queue."
        )
    # move_items strips the moving ids before the relative lookup, so an item
    # targeted at itself would hit the same silent index-0/len fallback.
    if resolved_target in item_set:
        raise UsageError(
            f"Target {resolved_target!r} is among the items being moved."
        )
    return (position, resolved_target, None)


def _resolve_offset_position(
    position: str,
    target: str | None,
) -> tuple[str, str | None, int | None]:
    if target is None:
        raise UsageError(
            f"'{position}' requires an offset. Example: --item PAT {position} 3"
        )
    try:
        offset = int(target)
    except (ValueError, TypeError):
        raise UsageError(f"Invalid offset: {target}") from None
    if offset < 1:
        # argparse accepts a negative positional; `up -1` would otherwise move
        # the item DOWN (and `down -1` report a false "already at the bottom").
        raise UsageError(f"Invalid offset: {target} (must be >= 1)")
    return (position, None, offset)


def _resolve_member_offset(
    position: str,
    target: str | None,
    ordered_slice: list[str],
    item_set: set[str],
) -> tuple[str, str | None, int | None] | None:
    """Resolve up/down against the member slice, not the global queue.

    ``ordered_slice`` arrives already filtered to cluster members
    (:func:`_resolve_item_reorder_context`), while ``move_items`` applies a
    numeric offset against the whole ``queue_order`` — so a global
    ``--item X up 1`` would let X cross non-member ids while the command
    claims it moved "within cluster".  Translate the offset into a
    before/after target instead — the same currency the top/bottom edge
    resolution returns.

    The offset is counted in *clean* coordinates (the slice with the moving
    items removed), matching how the engine anchors multi-item blocks: on a
    slice ``[X, Y, B]`` moving ``{X, Y}`` down by one must land after ``B``,
    which raw-index arithmetic cannot express.
    """
    _position, _target, offset = _resolve_offset_position(position, target)
    assert offset is not None  # _resolve_offset_position never returns None offset

    clean = [fid for fid in ordered_slice if fid not in item_set]
    anchor_raw = next(
        (i for i, fid in enumerate(ordered_slice) if fid in item_set), None
    )
    if anchor_raw is None:
        raise UsageError(
            "Target is in the cluster but not in the queue."
        )
    if not clean:
        # The --item pattern matched every queued member: nothing to move
        # relative to, which is a no-op rather than bad input.
        print(colorize("  Already at the cluster boundary.", "yellow"))
        return None
    anchor_clean = sum(
        1 for fid in ordered_slice[:anchor_raw] if fid not in item_set
    )
    if (position == "up" and anchor_clean == 0) or (
        position == "down" and anchor_clean >= len(clean)
    ):
        label = "top" if position == "up" else "bottom"
        print(colorize(f"  Already at the {label} of the cluster.", "yellow"))
        return None
    idx = (
        max(0, anchor_clean - offset)
        if position == "up"
        else min(len(clean), anchor_clean + offset)
    )
    if position == "up":
        member = clean[idx] if idx < len(clean) else None
        if member is not None:
            return ("before", member, None)
        print(colorize("  Already at the top of the cluster.", "yellow"))
        return None
    member = clean[idx - 1] if idx > 0 else None
    if member is not None:
        return ("after", member, None)
    print(colorize("  Already at the bottom of the cluster.", "yellow"))
    return None


def _validate_cluster_members(
    cluster_names: list[str],
    clusters: dict,
) -> None:
    for name in cluster_names:
        if name not in clusters:
            raise UsageError(f"Cluster {name!r} does not exist.")


def _resolve_item_reorder_context(
    args: argparse.Namespace,
    *,
    plan: dict,
    clusters: dict,
    cluster_name: str,
    item_pattern: str,
) -> tuple[dict, set[str], list[str], list[str]]:
    cluster_member_set = set(cluster_issue_ids(clusters[cluster_name]))
    state = command_runtime(args).state
    item_ids = resolve_ids_from_patterns(state, [item_pattern], plan=plan)
    if not item_ids:
        raise UsageError("No matching issues found for --item pattern.")
    for fid in item_ids:
        if fid not in cluster_member_set:
            raise UsageError(f"{fid!r} is not a member of cluster {cluster_name!r}.")
    queue_order: list[str] = coerce_sequence(plan.get("queue_order"))
    ordered_slice = [fid for fid in queue_order if fid in cluster_member_set]
    return state, cluster_member_set, item_ids, ordered_slice


def _resolve_reorder_offset(position: str, target: str | None) -> tuple[str | None, int | None]:
    if position not in ("up", "down"):
        return target, None
    if target is None:
        raise UsageError(
            f"'{position}' requires an offset. "
            f"Example: plan cluster reorder <names> {position} 3"
        )
    try:
        offset = int(target)
    except (ValueError, TypeError):
        raise UsageError(f"Invalid offset: {target}") from None
    if offset < 1:
        raise UsageError(f"Invalid offset: {target} (must be >= 1)")
    return None, offset


def _reorder_within_cluster(
    args: argparse.Namespace,
    plan: dict,
    clusters: dict,
    cluster_names: list[str],
    position: str,
    target: str | None,
    item_pattern: str,
) -> None:
    """Reorder items within a single cluster."""
    if len(cluster_names) != 1:
        raise UsageError("--item requires exactly one cluster name.")
    cluster_name = cluster_names[0]
    state, cluster_member_set, item_ids, ordered_slice = _resolve_item_reorder_context(
        args,
        plan=plan,
        clusters=clusters,
        cluster_name=cluster_name,
        item_pattern=item_pattern,
    )

    result = _resolve_item_position(
        position,
        target,
        item_ids,
        ordered_slice,
        cluster_member_set,
        cluster_name,
        state,
        plan,
    )
    if result is None:
        return
    resolved_position, resolved_target, offset = result

    count = move_items(plan, item_ids, resolved_position, target=resolved_target, offset=offset)
    append_log_entry(
        plan,
        "cluster_reorder",
        cluster_name=cluster_name,
        actor="user",
        detail={"position": resolved_position, "count": count, "item": item_pattern},
    )
    save_plan(plan)
    print(colorize(f"  Moved {count} item(s) to {resolved_position} within cluster {cluster_name}.", "green"))


def _reorder_whole_clusters(
    plan: dict,
    clusters: dict,
    cluster_names: list[str],
    position: str,
    target: str | None,
) -> None:
    raw_target = target
    target = resolve_target(plan, target, position)

    target, offset = _resolve_reorder_offset(position, target)

    if position in ("before", "after"):
        if raw_target is None:
            raise UsageError(
                f"'{position}' requires a target. "
                f"Example: plan cluster reorder <names> {position} <cluster-or-id>"
            )
        # queue.py falls back to index 0/len for an unknown target, so a
        # typo'd target would silently move the block to top/bottom.
        queue_order = coerce_sequence(plan.get("queue_order"))
        if target not in queue_order:
            raise UsageError(f"Target {raw_target!r} is not in the queue.")

    seen: set[str] = set()
    all_member_ids: list[str] = []
    for name in cluster_names:
        for fid in cluster_issue_ids(clusters[name]):
            if fid not in seen:
                seen.add(fid)
                all_member_ids.append(fid)

    if not all_member_ids:
        raise UsageError(
            f"No members in the specified cluster(s): {', '.join(cluster_names)}."
        )

    count = move_items(plan, all_member_ids, position, target=target, offset=offset)
    append_log_entry(
        plan,
        "cluster_reorder",
        cluster_name=",".join(cluster_names),
        actor="user",
        detail={"position": position, "count": count},
    )
    save_plan(plan)
    label = ", ".join(cluster_names)
    print(colorize(f"  Moved cluster(s) {label} ({count} items) to {position}.", "green"))


def _cmd_cluster_reorder(args: argparse.Namespace) -> None:
    # The queue is rewritten from a document loaded here and saved by the
    # helpers below, so the lock has to span the whole handler — and only here:
    # flock is not reentrant, so the helpers must not take it again.
    with plan_lock():
        _reorder_clusters_locked(args)

def _reorder_clusters_locked(args: argparse.Namespace) -> None:
    raw_names: str = getattr(args, "cluster_names", "") or getattr(args, "cluster_name", "")
    cluster_names: list[str] = [n.strip() for n in raw_names.split(",") if n.strip()]
    position: str = getattr(args, "position", "top")
    target: str | None = getattr(args, "target", None)
    item_pattern: str | None = getattr(args, "item_pattern", None)

    plan = load_plan()
    clusters = coerce_mapping(plan.get("clusters"))

    _validate_cluster_members(cluster_names, clusters)
    if item_pattern is not None:
        _reorder_within_cluster(args, plan, clusters, cluster_names, position, target, item_pattern)
    else:
        _reorder_whole_clusters(plan, clusters, cluster_names, position, target)


__all__ = ["_cmd_cluster_reorder"]
