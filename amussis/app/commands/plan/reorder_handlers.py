"""Plan reorder subcommand handlers."""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.base.enums import Status
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of
from amussis.engine.plan_state import (
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    move_items,
)
from amussis.engine.plan_ops import add_promoted_ids

_ACTIONABLE_PROMOTE_STATUSES = {Status.OPEN, Status.DEFERRED, Status.TRIAGED_OUT}


def _actionable_issue_ids(state: dict, issue_ids: list[str]) -> list[str]:
    """Keep IDs whose current state status can appear in execution work."""
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    actionable: list[str] = []
    for issue_id in issue_ids:
        issue = issues.get(issue_id)
        if issue is None:
            continue
        if issue.get("status", Status.OPEN) in _ACTIONABLE_PROMOTE_STATUSES:
            actionable.append(issue_id)
    return actionable


def resolve_target(plan: dict, target: str | None, position: str) -> str | None:
    """Resolve a cluster name used as a before/after target to a member ID."""
    if target is None:
        return None
    clusters = coerce_mapping(plan.get("clusters"))
    if target not in clusters:
        return target
    member_ids = cluster_issue_ids(clusters[target])
    if not member_ids:
        return target
    order = coerce_sequence(plan.get("queue_order"))
    member_set = set(member_ids)
    ordered = [fid for fid in order if fid in member_set]
    if not ordered:
        if position in ("before", "after"):
            raise UsageError(f"Target {target!r} is not in the queue.")
        return member_ids[0]
    return ordered[0] if position == "before" else ordered[-1]

@dataclass(frozen=True)
class _ResolvedTarget:
    """A resolved before/after target plus the operator's raw spelling."""

    position: str
    target: str | None
    raw_target: str | None


def _require_resolvable_target(
    plan: dict,
    resolved: _ResolvedTarget,
    issue_ids: list[str],
) -> None:
    """Refuse a before/after target that cannot anchor a relative move.

    ``move_items`` silently resolves a missing target to index 0 or
    ``len(order)`` — the maximum-disruption outcome for a typo — so an
    unresolvable target, or one naming an item that is itself being moved,
    is refused here, before any mutation.
    """
    if resolved.position not in ("before", "after"):
        return
    if resolved.target in issue_ids:
        raise UsageError(
            f"Target {resolved.raw_target!r} is among the items being moved."
        )
    queue_order = coerce_sequence(plan.get("queue_order"))
    if resolved.target not in queue_order:
        raise UsageError(f"Target {resolved.raw_target!r} is not in the queue.")


def _validate_reorder_target(position: str, target: str | None) -> None:
    if position in ("before", "after") and target is None:
        raise UsageError(
            f"'{position}' requires --target (-t). "
            f"Example: plan reorder <pat> {position} -t <id>",
        )
    if position in ("up", "down") and target is None:
        raise UsageError(
            f"'{position}' requires --target (-t) with an integer offset. "
            f"Example: plan reorder <pat> {position} -t 3",
        )


def _resolve_reorder_ids(
    state: dict, plan: dict, patterns: list[str]
) -> list[str]:
    issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
    if not issue_ids:
        raise UsageError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns) + ". Nothing was reordered.",
        )
    return issue_ids


def _reorder_offset(
    position: str, target: str | None
) -> tuple[str | None, int | None]:
    if position in ("up", "down") and target is not None:
        try:
            offset = int(target)
        except (ValueError, TypeError):
            raise UsageError(
                f"Invalid offset: {target!r} is not an integer.",
            ) from None
        return None, offset
    return target, None


def cmd_plan_reorder(args: argparse.Namespace) -> None:
    """Reorder issues in the queue."""
    state = command_runtime(args).state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])
    position: str = getattr(args, "position", "top")
    target: str | None = getattr(args, "target", None)

    _validate_reorder_target(position, target)

    with plan_lock():
        plan = load_plan()

        raw_target = target
        target = resolve_target(plan, target, position)
        issue_ids = _resolve_reorder_ids(state, plan, patterns)
        _require_resolvable_target(
            plan, _ResolvedTarget(position, target, raw_target), issue_ids
        )
        target, offset = _reorder_offset(position, target)
        count = move_items(plan, issue_ids, position, target=target, offset=offset)
        append_log_entry(
            plan, "reorder", issue_ids=issue_ids, actor="user",
            detail={"position": position, "target": target, "offset": offset},
        )
        save_plan(plan)
    print(colorize(f"  Moved {count} item(s) to {position}.", "green"))


def cmd_plan_promote(args: argparse.Namespace) -> None:
    """Promote backlog issues or cluster members into the active queue."""
    state = command_runtime(args).state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])
    position: str = getattr(args, "position", "bottom")
    target: str | None = getattr(args, "target", None)

    if position in ("before", "after") and target is None:
        raise UsageError(
            f"'{position}' requires --target (-t). "
            f"Example: plan promote <pat> {position} -t <id>",
        )

    with plan_lock():
        plan = load_plan()
        raw_target = target
        target = resolve_target(plan, target, position)

        issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
        issue_ids = _actionable_issue_ids(state, issue_ids)
        if not issue_ids:
            raise UsageError(
                "No matching actionable issues found for pattern(s): "
                + ", ".join(patterns) + ". Nothing was promoted.",
            )
        _require_resolvable_target(
            plan, _ResolvedTarget(position, target, raw_target), issue_ids
        )

        count = move_items(plan, issue_ids, position, target=target)
        add_promoted_ids(plan, issue_ids)
        append_log_entry(
            plan,
            "promote",
            issue_ids=issue_ids,
            actor="user",
            detail={"position": position, "target": target},
        )
        save_plan(plan)
    print(colorize(f"  Promoted {count} item(s) into the active queue.", "green"))


__all__ = ["cmd_plan_promote", "cmd_plan_reorder", "resolve_target"]
