"""Review-board gate and execution-candidate merge for the queue snapshot."""

from __future__ import annotations

from typing import TYPE_CHECKING

from amussis.base.coercions import coerce_mapping
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.plan_state import PlanModel
from amussis.engine.plan_state import live_planned_queue_ids as _live_planned_queue_ids
from amussis.engine.plan_triage import build_triage_snapshot

if TYPE_CHECKING:
    from amussis.state_io import StateModel


def _review_board_active(
    plan: PlanModel | None,
    state: StateModel | None,
    executable_review_ids: set[str],
) -> bool:
    """Whether a completed, current triage board owns execution.

    Shared by the snapshot merge and the pipeline helper so it cannot drift.
    """
    if not executable_review_ids:
        return False
    meta = coerce_mapping((plan or {}).get("epic_triage_meta"))
    if not meta.get("last_completed_at"):
        return False
    if not isinstance(plan, dict) or not isinstance(state, dict):
        return True
    triage = build_triage_snapshot(plan, state)
    return (
        triage.triage_has_run
        and not triage.has_triage_in_queue
        and not triage.is_triage_stale
    )


def _triaged_ids(plan: PlanModel | None) -> set[str]:
    return set(
        (coerce_mapping((plan or {}).get("epic_triage_meta"))).get("triaged_ids", []) or []
    )


def _allowed_while_review_active(
    item_id: str, review_ids: set[str], triaged_ids: set[str]
) -> bool:
    """Triage owns execution: only the board and triaged objectives run."""
    return item_id in review_ids or item_id in triaged_ids


def _queued_non_review_items(
    all_issue_items: list[WorkQueueItem],
    *,
    explicit_queue_ids: set[str],
    assessment_request_ids: set[str],
    review_board_active: bool,
    review_ids: set[str],
    triaged_ids: set[str],
) -> list[WorkQueueItem]:
    items: list[WorkQueueItem] = []
    for item in all_issue_items:
        item_id = item.get("id", "")
        if item_id not in explicit_queue_ids:
            continue
        if item_id in assessment_request_ids:
            continue
        if review_board_active and not _allowed_while_review_active(
            item_id, review_ids, triaged_ids
        ):
            continue
        items.append(item)
    return items


def _filter_objective_items(
    items: list[WorkQueueItem],
    *,
    review_ids: set[str],
    triaged_ids: set[str],
) -> list[WorkQueueItem]:
    return [
        item
        for item in items
        if _allowed_while_review_active(item.get("id", ""), review_ids, triaged_ids)
    ]


def _dedupe_execution_items(items: list[WorkQueueItem]) -> list[WorkQueueItem]:
    candidates: list[WorkQueueItem] = []
    seen: set[str] = set()
    for item in items:
        item_id = str(item.get("id", ""))
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        candidates.append(item)
    return candidates


def _merge_execution_candidates(
    *,
    all_issue_items: list[WorkQueueItem],
    explicit_objective_items: list[WorkQueueItem],
    plan: PlanModel | None,
    state: StateModel | None,
    review_issue_ids: set[str],
    assessment_request_ids: set[str],
    executable_review_ids: set[str] | None = None,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    """Merge queue-owned execution items with objective defaults.

    Queued synthetic review units are added by non-execute phases in
    ``build_queue_snapshot``; persisted execute keeps its historical gate.
    """
    explicit_queue_ids = _live_planned_queue_ids(plan)
    triaged_ids = _triaged_ids(plan)
    review_ids = executable_review_ids or set()
    review_board_active = _review_board_active(
        plan, state, executable_review_ids or set()
    )
    queued_non_review_items = _queued_non_review_items(
        all_issue_items,
        explicit_queue_ids=explicit_queue_ids,
        assessment_request_ids=assessment_request_ids,
        review_board_active=review_board_active,
        review_ids=review_ids,
        triaged_ids=triaged_ids,
    )
    if review_board_active:
        explicit_objective_items = _filter_objective_items(
            explicit_objective_items, review_ids=review_ids, triaged_ids=triaged_ids
        )
    execution_candidates = _dedupe_execution_items(
        [*explicit_objective_items, *queued_non_review_items]
    )
    anchored_execution_items = [
        item
        for item in execution_candidates
        if item.get("id", "") in explicit_queue_ids
    ]
    return execution_candidates, anchored_execution_items


def _executable_review_issue_items(
    plan: PlanModel | None,
    state: StateModel,
    review_issue_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    """Return review findings the execution surface may serve.

    Unlisted findings stay hidden until triage is current; an explicitly
    queued finding is always shown — the queue is the source of truth.
    """
    if not review_issue_items or not isinstance(plan, dict):
        return review_issue_items

    triage_snapshot = build_triage_snapshot(plan, state)
    triage_is_current = not (
        triage_snapshot.has_triage_in_queue
        or triage_snapshot.is_triage_stale
        or not triage_snapshot.triage_has_run
    )
    if triage_is_current:
        return review_issue_items
    queued_ids = _live_planned_queue_ids(plan)
    return [
        item
        for item in review_issue_items
        if str(item.get("id", "")) in queued_ids
    ]
