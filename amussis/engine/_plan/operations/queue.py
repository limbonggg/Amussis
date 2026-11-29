"""Canonical queue mutation helpers for plan operations."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.engine._plan.promoted_ids import add_promoted_ids, prune_promoted_ids
from amussis.engine._plan.schema import PlanModel, SkipEntry, ensure_plan_defaults
from amussis.engine._plan.triage.protection import guarded_protected_ids


def _remove_id_from_lists(plan: PlanModel, issue_id: str) -> None:
    """Remove an issue ID from queue_order and skipped."""
    order: list[str] = plan["queue_order"]
    skipped: dict[str, SkipEntry] = coerce_mapping(plan.get("skipped"))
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
        # Anchor id is not in the queue: historical fallback — "up" lands
        # offset-from-the-end, "down" appends.
        return max(0, len(order) - offset) if position == "up" else len(order)
    if position == "up":
        return max(0, current_idx - offset)
    return min(len(order), current_idx + offset)


def move_items(
    plan: PlanModel,
    issue_ids: list[str],
    position: str,
    target: str | None = None,
    offset: int | None = None,
) -> int:
    """Move issue IDs to a position in queue_order. Returns count moved."""
    ensure_plan_defaults(plan)

    # Triage stage IDs are workflow-managed and cannot be manually reordered.
    from amussis.engine._plan.constants import TRIAGE_IDS

    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    issue_ids = [
        fid for fid in issue_ids if fid not in TRIAGE_IDS and fid not in protected_ids
    ]
    if not issue_ids:
        return 0

    order: list[str] = plan["queue_order"]

    # Remove from skipped if present.
    skipped: dict[str, SkipEntry] = coerce_mapping(plan.get("skipped"))
    for fid in issue_ids:
        skipped.pop(fid, None)

    # Anchor for up/down: the first moving id's position in clean-order
    # coordinates — i.e. the count of non-moving items that precede it.
    # Must be captured before the strip below removes the moving ids.
    anchor_idx: int | None = None
    if position in ("up", "down"):
        moving_probe = set(issue_ids)
        clean_seen = 0
        for item_id in order:
            if item_id == issue_ids[0]:
                anchor_idx = clean_seen
                break
            if item_id not in moving_probe:
                clean_seen += 1

    # Remove from current position in order.
    for fid in issue_ids:
        if fid in order:
            order.remove(fid)

    # Resolve insertion point.
    idx = _resolve_position(order, position, target, offset, issue_ids, anchor_idx)

    # Insert in original order.
    for i, fid in enumerate(issue_ids):
        order.insert(idx + i, fid)

    # Track user-promoted IDs only when explicitly moved to the front.
    # Moving to bottom/down/after should not create a promotion barrier.
    if position == "top":
        add_promoted_ids(plan, issue_ids)

    return len(issue_ids)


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


__all__ = ["move_items", "remove_queue_entries", "_remove_id_from_lists"]
