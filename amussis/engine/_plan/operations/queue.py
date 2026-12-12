"""Canonical queue mutation helpers for plan operations."""

from __future__ import annotations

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


def _resolve_position(
    order: list[str],
    position: str,
    target: str | None = None,
    offset: int | None = None,
    issue_ids: list[str] | None = None,
    anchor_idx: int | None = None,
) -> int:
    """Resolve a position specifier to an insertion index.

    ``issue_ids`` are the IDs being moved — used to calculate relative
    positions when they already exist in the list.

    ``anchor_idx`` is the first moving id's original position expressed in
    clean-order coordinates — the anchor for ``up``/``down`` offsets. It must
    be captured before the moving ids are stripped from ``order``; by the
    time this runs, they are gone and the position cannot be recovered.
    """
    moving = set(issue_ids or [])

    if position == "top":
        return 0
    if position == "bottom":
        return len(order)

    if position in {"before", "after"} and target:
        return _resolve_relative_position(order, moving, position=position, target=target)

    if position in {"up", "down"} and offset is not None:
        return _resolve_offset_position(
            order,
            position=position,
            offset=offset,
            current_idx=anchor_idx,
        )

    return len(order)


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


def _resolve_offset_position(
    order: list[str],
    *,
    position: str,
    offset: int,
    current_idx: int | None,
) -> int:
    """Insertion index for ``up``/``down``, clamped to the queue edges."""
    if current_idx is None:
        return max(0, len(order) - offset) if position == "up" else len(order)
    if position == "up":
        return max(0, current_idx - offset)
    return min(len(order), current_idx + offset)


def _is_protected_skip_entry(entry: object) -> bool:
    """A durable skip with a note is protected human judgment (Q4)."""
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


def move_items(
    plan: PlanModel,
    issue_ids: list[str],
    position: str,
    target: str | None = None,
    offset: int | None = None,
) -> int:
    """Move issue IDs to a position in queue_order. Returns count moved.

    Skip authority (Q4): moving an id is an explicit unskip for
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
    refused = [
        fid
        for fid in issue_ids
        if _is_protected_skip_entry(skipped.get(fid))
    ]
    if refused:
        raise ValueError(
            "Cannot move protected skip(s) "
            + ", ".join(sorted(set(refused)))
            + ": a durable skip with a note is deliberate judgment; "
            "use `plan unskip --force` to reopen it."
        )
    movers: list[str] = []
    seen_movers: set[str] = set()
    for fid in issue_ids:
        if fid in TRIAGE_IDS or fid in protected_ids or fid in seen_movers:
            continue
        if _is_durable_skip_entry(skipped.get(fid)):
            continue
        seen_movers.add(fid)
        movers.append(fid)
    if not movers:
        return 0

    order: list[str] = plan["queue_order"]
    for fid in movers:
        skipped.pop(fid, None)

    # Strip every moving id (all copies — Q14 dup guard), then re-insert.
    moving_set = set(movers)
    original_order = list(order)
    clean_order = [item_id for item_id in order if item_id not in moving_set]
    order[:] = clean_order

    if position in ("up", "down") and offset is not None:
        _apply_offset_swaps(order, movers, position, offset, original_order)
    else:
        _apply_block_move(order, movers, position, target)

    if position == "top":
        add_promoted_ids(plan, movers)
    elif position == "bottom":
        prune_promoted_ids(plan, set(movers))

    return len(movers)


def _apply_block_move(
    order: list[str],
    movers: list[str],
    position: str,
    target: str | None,
) -> None:
    """Move ``movers`` as one block to top/bottom/before/after.

    ``order`` already has every mover stripped by the caller.
    """
    moving_set = set(movers)
    rest = list(order)
    if position == "top":
        idx = 0
    elif position == "bottom":
        idx = len(rest)
    elif position in {"before", "after"} and target:
        idx = _resolve_relative_position(
            rest, moving_set, position=position, target=target
        )
    else:
        idx = len(rest)
    for i, fid in enumerate(movers):
        rest.insert(idx + i, fid)
    order[:] = rest


def _apply_offset_swaps(
    order: list[str],
    movers: list[str],
    position: str,
    offset: int,
    original_order: list[str],
) -> None:
    """Up/down: each moving id swaps ``offset`` slots, one item at a time.

    ``order`` arrives with movers stripped (the clean order). Each
    mover is re-inserted ``offset`` slots from its clean-coordinate
    anchor — the count of non-moving items before it in the original
    queue, the same anchor the cluster within-reorder translator uses
    (Q14): ``[a,b,c,d,e]`` moving ``[b,d]`` up 1 becomes
    ``[b,a,c,d,e]``. Movers processed in order stack at the anchor so
    their relative order is preserved. Ids absent from the queue keep
    the historical fallback (``down`` appends, ``up`` lands
    offset-from-the-end).
    """
    moving_set = set(movers)
    # Restore movers to their original slots, then swap in place: the
    # caller strips movers, but swap accounting needs the live list.
    # Deduplicated (Q14): a hand-edited plan may carry a mover twice;
    # restoring verbatim would re-insert it once per copy.
    deduped_order: list[str] = []
    _seen: set[str] = set()
    for _fid in original_order:
        if _fid not in _seen:
            _seen.add(_fid)
            deduped_order.append(_fid)
    order[:] = deduped_order
    # Relative order of movers in the queue governs processing order
    # (callers may pass cluster-member order instead of queue order).
    queued_movers = [fid for fid in deduped_order if fid in moving_set]
    absent_movers = [fid for fid in movers if fid not in _seen]
    for fid in queued_movers:
        current_idx = order.index(fid)
        non_movers_above = sum(
            1 for item_id in order[:current_idx] if item_id not in moving_set
        )
        if position == "up":
            target_non_movers = max(0, non_movers_above - offset)
        else:
            total_non_movers = sum(
                1 for item_id in order if item_id not in moving_set
            )
            target_non_movers = min(total_non_movers, non_movers_above + offset)
        # Land ``fid`` so exactly ``target_non_movers`` non-movers sit
        # before it (previously moved items keep their stacked order).
        order.pop(current_idx)
        non_mover_positions = [
            idx for idx, item_id in enumerate(order) if item_id not in moving_set
        ]
        if target_non_movers >= len(non_mover_positions):
            # After the last non-mover — not necessarily the end:
            # fellow movers landed earlier may sit past it and keep
            # their relative order ahead of this one (queue order).
            insert_at = (
                non_mover_positions[-1] + 1 if non_mover_positions else len(order)
            )
        elif target_non_movers == 0:
            insert_at = 0
            # Stack after already-moved items sitting at the top.
            while insert_at < len(order) and order[insert_at] in moving_set:
                insert_at += 1
        else:
            # Land immediately after the target-th non-mover. Fellow
            # movers already landed beyond it stay after; movers not yet
            # processed keep their slots. (The target==0 up case above
            # is the one place movers stack: leading movers are skipped
            # so a contiguous block keeps its internal order.)
            insert_at = non_mover_positions[target_non_movers - 1] + 1
        order.insert(insert_at, fid)
    for fid in absent_movers:
        if position == "up":
            order.insert(max(0, len(order) - offset), fid)
        else:
            order.append(fid)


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
