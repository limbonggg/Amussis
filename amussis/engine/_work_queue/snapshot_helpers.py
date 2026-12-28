"""Helpers for canonical queue snapshot assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._work_queue.snapshot_partitions import (
    _is_fresh_boundary,
    _option_value,
    _Partitions,
    _queued_work_ids,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.issues import counts_toward_objective_backlog
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import (
    PlanModel,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
)
from amussis.engine.scan_path_option import _ScanPathFromState


def _execution_ids(
    anchored_execution_items: list[WorkQueueItem],
    explicit_queue_items: list[WorkQueueItem],
) -> set[str]:
    return {
        str(item.get("id", ""))
        for item in (*anchored_execution_items, *explicit_queue_items)
        if item.get("id")
    }


def _plan_lifecycle_state(plan: object) -> tuple[str | None, object]:
    from amussis.engine.plan_ops import current_lifecycle_phase

    if not isinstance(plan, dict):
        return None, None
    plan_model: PlanModel = cast(PlanModel, plan)
    raw_phase = current_lifecycle_phase(plan_model)
    persisted_phase = None
    refresh_state = plan.get("refresh_state")
    if isinstance(refresh_state, dict):
        persisted_phase = refresh_state.get("lifecycle_phase")
    return raw_phase, persisted_phase


def _suppress_postflight_signals(
    has_execution: bool,
    subjective_suppressed: bool,
    persisted_phase: object,
    raw_phase: object,
) -> bool:
    if not has_execution:
        return False
    if subjective_suppressed or persisted_phase == "execute" or raw_phase == "execute":
        return True
    return raw_phase is None


def _queue_backed_or(
    queue_backed_items: list[WorkQueueItem] | None,
    fallback: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    return queue_backed_items if queue_backed_items is not None else fallback


def _scan_phase_items(scan_items: list[WorkQueueItem]) -> list[WorkQueueItem]:
    deferred_items = [
        item
        for item in scan_items
        if item.get("id") == WORKFLOW_DEFERRED_DISPOSITION_ID
    ]
    if deferred_items:
        return deferred_items
    return [item for item in scan_items if item.get("id") == WORKFLOW_RUN_SCAN_ID]


def _review_postflight_items(
    postflight_assessment_items: list[WorkQueueItem],
    reassessment_blockers: list[WorkQueueItem] | None,
    queue_backed_items: list[WorkQueueItem] | None,
    postflight_review_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    if postflight_assessment_items and reassessment_blockers:
        return reassessment_blockers
    return _queue_backed_or(queue_backed_items, postflight_review_items)


def _resolve_effective_plan(
    options: object | None, plan: dict | None, context: Any
) -> PlanModel | None:
    if context is not None:
        return cast(PlanModel | None, context.plan)
    if plan is not None:
        return cast(PlanModel | None, plan)
    return cast(PlanModel | None, _option_value(options, "plan", None))


def _resolve_option_value(
    options: object | None, value: object, name: str, default: object
) -> object:
    if value is not _UNSET:
        return value
    return _option_value(options, name, default)


def _resolve_effective_scan_path(
    state: StateModel, options: object | None, scan_path: object
) -> object:
    effective = scan_path
    if effective is _UNSET:
        effective = _option_value(options, "scan_path", scan_path_of(state))
    if isinstance(effective, _ScanPathFromState):
        return scan_path_of(state)
    return effective


def _plan_queued_ids(plan: PlanModel) -> set[str]:
    queue_order = coerce_sequence(plan.get("queue_order"))
    skipped_ids = set(coerce_mapping(plan.get("skipped")))
    return {
        issue_id
        for issue_id in queue_order
        if isinstance(issue_id, str) and issue_id not in skipped_ids
    }


def _fresh_boundary_with_plan(
    effective_plan: PlanModel | None,
    initial_review_items: list[WorkQueueItem],
) -> bool:
    fresh_boundary = _is_fresh_boundary(effective_plan)
    if effective_plan is None:
        return fresh_boundary
    queued_ids = _plan_queued_ids(effective_plan)
    fresh_boundary = fresh_boundary or any(
        item.get("id", "") in queued_ids for item in initial_review_items
    )
    return fresh_boundary or bool(initial_review_items)


def _canonical_assessment_item(
    item: WorkQueueItem, queued_work_ids: set[str]
) -> bool:
    if str(item.get("id", "")) in queued_work_ids:
        return False
    return not (
        item.get("kind") == "issue"
        and str(item.get("detector", "")) == "subjective_review"
    )


def _phase_postflight_review_items(
    items: list[WorkQueueItem], queued_work_ids: set[str]
) -> list[WorkQueueItem]:
    return [
        item for item in items if _canonical_assessment_item(item, queued_work_ids)
    ]


def _queue_backed_items_for_plan(
    explicit_queue_items: list[WorkQueueItem],
    initial_review_items: list[WorkQueueItem],
    postflight_assessment_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    queue_backed_items = list(explicit_queue_items)
    seen_backed_ids = {str(item.get("id", "")) for item in queue_backed_items}
    for item in (*initial_review_items, *postflight_assessment_items):
        item_id = str(item.get("id", ""))
        if item_id and item_id not in seen_backed_ids:
            seen_backed_ids.add(item_id)
            queue_backed_items.append(item)
    # Initial-review items lead their phase: they must sort ahead
    # of queue-ordered objectives, whose stamped plan positions
    # would otherwise win now that retired mirrors (which carried
    # those positions) are gone from queue_order. Postflight
    # assessment items keep plan order behind queued findings.
    lane_ids = {str(item.get("id", "")) for item in initial_review_items}
    queue_backed_items.sort(
        key=lambda item: 0 if str(item.get("id", "")) in lane_ids else 1
    )
    return queue_backed_items


@dataclass(frozen=True)
class _PhaseInputs:
    initial_review_items: list[WorkQueueItem]
    postflight_assessment_items: list[WorkQueueItem]
    postflight_review_items: list[WorkQueueItem]
    queue_backed_items: list[WorkQueueItem] | None


def _phase_inputs_for_plan(
    p: _Partitions, effective_plan: PlanModel | None
) -> _PhaseInputs:
    queued_work_ids = _queued_work_ids(effective_plan)
    queue_backed_items: list[WorkQueueItem] | None = None
    postflight_review_items = p.postflight_review_items
    if queued_work_ids:
        # Canonical assessment requests are owed work regardless of
        # queue_order membership (dimensions left the queue); they are
        # never gated by retired synthetic ids. Queue-backed lanes
        # serve them alongside explicit queue items.
        postflight_review_items = _phase_postflight_review_items(
            p.postflight_review_items, queued_work_ids
        )
        queue_backed_items = _queue_backed_items_for_plan(
            p.explicit_queue_items,
            p.initial_review_items,
            p.postflight_assessment_items,
        )
    return _PhaseInputs(
        initial_review_items=p.initial_review_items,
        postflight_assessment_items=p.postflight_assessment_items,
        postflight_review_items=postflight_review_items,
        queue_backed_items=queue_backed_items,
    )


def _objective_execution_count(execution_items: list[WorkQueueItem]) -> int:
    count = 0
    for item in execution_items:
        if item.get("kind") in {"issue", "cluster"} and counts_toward_objective_backlog(
            item
        ):
            count += 1
    return count


def _objective_backlog_count(
    objective_items: list[WorkQueueItem], execution_ids: set[str]
) -> int:
    count = 0
    for item in objective_items:
        if item.get("id", "") not in execution_ids:
            count += 1
    return count


_UNSET = object()
