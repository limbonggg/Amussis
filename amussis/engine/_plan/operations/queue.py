"""Canonical queue mutation helpers for plan operations."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.coercions import coerce_mapping
from amussis.engine._plan.operations.promoted_ids import add_promoted_ids, prune_promoted_ids
from amussis.engine.contracts.plan_types import (
    PlanModel,
    SkipEntry,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine._plan.triage.protection import guarded_protected_ids


def remove_id_from_lists(plan: PlanModel, issue_id: str) -> None:
    """Remove an issue ID from queue_order and skipped."""
    order: list[str] = plan["queue_order"]
    skipped: dict[str, SkipEntry] = coerce_mapping(plan["skipped"])
    if issue_id in order:
        order.remove(issue_id)
    skipped.pop(issue_id, None)


@dataclass(frozen=True)
class _MoveSpec:
    """Placement request for a top/bottom/before/after move."""

    position: str
    target: str | None = None
    offset: int | None = None


@dataclass(frozen=True)
class _OffsetMove:
    """Placement request for an up/down move with a concrete offset."""

    position: str
    offset: int


def _resolve_relative_position(
    order: list[str],
    moving: set[str],
    *,
    position: str,
    target: str,
) -> int:
    for i, item_id in enumerate(order):
        if item_id == target and item_id not in moving:
            return i if position == "before" else i + 1
    return 0 if position == "before" else len(order)


def _is_protected_skip_entry(entry: object) -> bool:
    """A durable skip with a note is protected human judgment."""
    if not isinstance(entry, dict):
        return False
    kind = str(entry.get("kind", ""))
    return kind in ("permanent", "false_positive") and bool(entry.get("note", ""))


def _is_durable_skip_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    return skip_kind_state_status(str(entry.get("kind", ""))) in (
        "wontfix",
        "false_positive",
    )


def _raise_for_protected_skips(
    issue_ids: list[str], skipped: dict[str, SkipEntry]
) -> None:
    refused = [
        fid for fid in issue_ids if _is_protected_skip_entry(skipped.get(fid))
    ]
    if refused:
        raise ValueError(
            "Cannot move protected skip(s) "
            + ", ".join(sorted(set(refused)))
            + ": a durable skip with a note is deliberate judgment; "
            "use `plan unskip --force` to reopen it."
        )


def _collect_movers(
    issue_ids: list[str],
    skipped: dict[str, SkipEntry],
    protected_ids: set[str],
    triage_ids: set[str],
) -> list[str]:
    movers: list[str] = []
    seen_movers: set[str] = set()
    for fid in issue_ids:
        if fid in triage_ids or fid in protected_ids or fid in seen_movers:
            continue
        if _is_durable_skip_entry(skipped.get(fid)):
            continue
        seen_movers.add(fid)
        movers.append(fid)
    return movers


def _apply_move(
    order: list[str],
    movers: list[str],
    spec: _MoveSpec,
) -> None:
    moving_set = set(movers)
    original_order = list(order)
    clean_order = [item_id for item_id in order if item_id not in moving_set]
    order[:] = clean_order

    if spec.position in ("up", "down") and spec.offset is not None:
        _apply_offset_swaps(
            order,
            movers,
            _OffsetMove(spec.position, spec.offset),
            original_order,
        )
    else:
        _apply_block_move(order, movers, spec)


def _update_promoted_ids(
    plan: PlanModel, movers: list[str], position: str
) -> None:
    if position == "top":
        add_promoted_ids(plan, movers)
    elif position == "bottom":
        prune_promoted_ids(plan, set(movers))


def move_items(
    plan: PlanModel,
    issue_ids: list[str],
    position: str,
    target: str | None = None,
    offset: int | None = None,
) -> int:
    """Move issue IDs to a position in queue_order. Returns count moved.

    Skip authority: moving an id is an explicit unskip for
    temporary skips (promotion into the queue), but a pure positioning
    verb never annuls a durable disposition. Protected durable skips
    (permanent/false_positive with a note) are refused outright — they
    stay skipped and out of the queue. Unprotected durable skips are
    also kept skipped here: reopening a wontfix/false_positive requires
    ``plan unskip --force``, which reopens state. ``move_cluster``
    passes every member id, so the same filter protects whole-cluster
    reorders.
    """
    ensure_plan_defaults(plan)

    from amussis.engine._plan.schema.constants import TRIAGE_IDS

    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    skipped: dict[str, SkipEntry] = coerce_mapping(plan["skipped"])
    _raise_for_protected_skips(issue_ids, skipped)
    movers = _collect_movers(issue_ids, skipped, protected_ids, TRIAGE_IDS)
    if not movers:
        return 0

    order: list[str] = plan["queue_order"]
    for fid in movers:
        skipped.pop(fid, None)

    _apply_move(order, movers, _MoveSpec(position, target, offset))
    _update_promoted_ids(plan, movers, position)
    return len(movers)


def _apply_block_move(
    order: list[str],
    movers: list[str],
    spec: _MoveSpec,
) -> None:
    """Move ``movers`` as one block to top/bottom/before/after.

    ``order`` already has every mover stripped by the caller.
    """
    moving_set = set(movers)
    rest = list(order)
    if spec.position == "top":
        idx = 0
    elif spec.position == "bottom":
        idx = len(rest)
    elif spec.position in {"before", "after"} and spec.target:
        idx = _resolve_relative_position(
            rest, moving_set, position=spec.position, target=spec.target
        )
    else:
        idx = len(rest)
    for i, fid in enumerate(movers):
        rest.insert(idx + i, fid)
    order[:] = rest


def _dedupe_order(order: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for fid in order:
        if fid not in seen:
            seen.add(fid)
            deduped.append(fid)
    return deduped


def _queued_and_absent_movers(
    movers: list[str], deduped_order: list[str], moving_set: set[str]
) -> tuple[list[str], list[str]]:
    original_ids = set(deduped_order)
    queued = [fid for fid in deduped_order if fid in moving_set]
    absent = [fid for fid in movers if fid not in original_ids]
    return queued, absent


def _non_movers_before(
    order: list[str], upto: int, moving_set: set[str]
) -> int:
    count = 0
    for item_id in order[:upto]:
        if item_id not in moving_set:
            count += 1
    return count


def _target_non_movers(
    order: list[str],
    current_idx: int,
    move: _OffsetMove,
    moving_set: set[str],
) -> int:
    non_movers_above = _non_movers_before(order, current_idx, moving_set)
    if move.position == "up":
        return max(0, non_movers_above - move.offset)
    total_non_movers = _non_movers_before(order, len(order), moving_set)
    return min(total_non_movers, non_movers_above + move.offset)


def _non_mover_positions(
    order: list[str], moving_set: set[str]
) -> list[int]:
    positions: list[int] = []
    for idx, item_id in enumerate(order):
        if item_id not in moving_set:
            positions.append(idx)
    return positions


def _leading_mover_stack_end(
    order: list[str], moving_set: set[str]
) -> int:
    insert_at = 0
    while insert_at < len(order) and order[insert_at] in moving_set:
        insert_at += 1
    return insert_at


def _landing_index(
    order: list[str], moving_set: set[str], target_non_movers: int
) -> int:
    positions = _non_mover_positions(order, moving_set)
    if target_non_movers >= len(positions):
        # After the last non-mover — not necessarily the end:
        # fellow movers landed earlier may sit past it and keep
        # their relative order ahead of this one (queue order).
        if positions:
            return positions[-1] + 1
        return len(order)
    if target_non_movers == 0:
        # Stack after already-moved items sitting at the top.
        return _leading_mover_stack_end(order, moving_set)
    # Land immediately after the target-th non-mover. Fellow
    # movers already landed beyond it stay after; movers not yet
    # processed keep their slots. (The target==0 up case above
    # is the one place movers stack: leading movers are skipped
    # so a contiguous block keeps its internal order.)
    return positions[target_non_movers - 1] + 1


def _place_queued_mover(
    order: list[str],
    fid: str,
    move: _OffsetMove,
    moving_set: set[str],
) -> None:
    current_idx = order.index(fid)
    target_non_movers = _target_non_movers(order, current_idx, move, moving_set)
    # Land ``fid`` so exactly ``target_non_movers`` non-movers sit
    # before it (previously moved items keep their stacked order).
    order.pop(current_idx)
    insert_at = _landing_index(order, moving_set, target_non_movers)
    order.insert(insert_at, fid)


def _place_absent_mover(order: list[str], fid: str, move: _OffsetMove) -> None:
    if move.position == "up":
        order.insert(max(0, len(order) - move.offset), fid)
    else:
        order.append(fid)


def _apply_offset_swaps(
    order: list[str],
    movers: list[str],
    move: _OffsetMove,
    original_order: list[str],
) -> None:
    """Up/down: each moving id swaps ``offset`` slots, one item at a time.

    ``order`` arrives with movers stripped (the clean order). Each
    mover is re-inserted ``offset`` slots from its clean-coordinate
    anchor — the count of non-moving items before it in the original
    queue, the same anchor the cluster within-reorder translator uses:
    ``[a,b,c,d,e]`` moving ``[b,d]`` up 1 becomes
    ``[b,a,c,d,e]``. Movers processed in order stack at the anchor so
    their relative order is preserved. Ids absent from the queue keep
    the historical fallback (``down`` appends, ``up`` lands
    offset-from-the-end).
    """
    moving_set = set(movers)
    # Restore movers to their original slots, then swap in place: the
    # caller strips movers, but swap accounting needs the live list.
    # Deduplicated: a hand-edited plan may carry a mover twice;
    # restoring verbatim would re-insert it once per copy.
    deduped_order = _dedupe_order(original_order)
    order[:] = deduped_order
    # Relative order of movers in the queue governs processing order
    # (callers may pass cluster-member order instead of queue order).
    queued_movers, absent_movers = _queued_and_absent_movers(
        movers, deduped_order, moving_set
    )
    for fid in queued_movers:
        _place_queued_mover(order, fid, move, moving_set)
    for fid in absent_movers:
        _place_absent_mover(order, fid, move)


def remove_queue_entries(plan: PlanModel, issue_ids: list[str]) -> list[str]:
    """Remove queue entries without changing their planning history.

    This is intentionally narrower than :func:`purge_ids`: it removes only
    queue placement and promotion metadata.  Clusters, overrides, skips,
    action steps, and state-backed finding history remain intact.
    """
    ensure_plan_defaults(plan)
    removal = set(issue_ids)
    if not removal:
        return []

    order: list[str] = plan["queue_order"]
    removed = [issue_id for issue_id in order if issue_id in removal]
    if not removed:
        return []

    order[:] = [issue_id for issue_id in order if issue_id not in removal]
    prune_promoted_ids(plan, removal)
    return removed


__all__ = ["move_items", "remove_id_from_lists", "remove_queue_entries"]
