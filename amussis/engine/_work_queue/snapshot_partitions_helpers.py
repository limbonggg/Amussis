"""Postflight and reassessment helpers beside :mod:`snapshot_partitions`.

Split out so the snapshot-partition module stays within its size ratchet.
"""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.engine._work_queue.execution_merge import _merge_execution_candidates
from amussis.engine._work_queue.review_scope import (
    review_blockers,
    scored_dimensions,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.state_reads import subjective_synthesis_suppressed
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import PlanModel
from amussis.engine.plan_triage import build_triage_snapshot


def merge_execution_partition(
    all_issue_items: list[WorkQueueItem],
    explicit_objective_items: list[WorkQueueItem],
    plan: PlanModel | None,
    state: StateModel,
    review_issue_items: list[WorkQueueItem],
    assessment_request_items: list[WorkQueueItem],
    executable_review_items: list[WorkQueueItem],
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    return _merge_execution_candidates(
        all_issue_items=all_issue_items,
        explicit_objective_items=explicit_objective_items,
        plan=plan,
        state=state,
        review_issue_ids={item.get("id", "") for item in review_issue_items},
        assessment_request_ids={
            item.get("id", "") for item in assessment_request_items
        },
        executable_review_ids={
            str(item.get("id", "")) for item in executable_review_items
        },
    )


def append_unique_item(
    items: list[WorkQueueItem], seen_ids: set[str], item: WorkQueueItem
) -> None:
    item_id = str(item.get("id", ""))
    if item_id and item_id in seen_ids:
        return
    seen_ids.add(item_id)
    items.append(item)


def postflight_assessment_items(
    state: StateModel,
    subjective_postflight_items: list[WorkQueueItem],
    assessment_request_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    seen_ids: set[str] = set()
    items: list[WorkQueueItem] = []
    for item in subjective_postflight_items:
        if (
            item.get("kind") == "subjective_dimension"
            and int(
                coerce_mapping(item.get("detail")).get("open_review_issues", 0)
            )
            > 0
        ):
            continue
        append_unique_item(items, seen_ids, item)
    # Persisted assessment requests are presentation, not execution: an
    # objective/CI profile does not present them (rows stay in state).
    if not subjective_synthesis_suppressed(state):
        for item in assessment_request_items:
            append_unique_item(items, seen_ids, item)
    return items


def postflight_review_items(
    plan: PlanModel | None,
    state: StateModel,
    executable_review_items: list[WorkQueueItem],
    objective_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    postflight_review_items = list(executable_review_items)
    triage_in_queue = bool(
        isinstance(plan, dict)
        and build_triage_snapshot(plan, state).has_triage_in_queue
    )
    if not triage_in_queue:
        postflight_review_items += [
            item for item in objective_items
            if isinstance(item.get("detail"), dict)
            and str(item["detail"].get("dimension", "")).strip()
        ]
    return postflight_review_items


def postflight_review_and_assessment(
    state: StateModel,
    effective_plan: PlanModel | None,
    *,
    subjective_postflight_items: list[WorkQueueItem],
    assessment_request_items: list[WorkQueueItem],
    executable_review_items: list[WorkQueueItem],
    objective_items: list[WorkQueueItem],
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    postflight_assessment_list = postflight_assessment_items(
        state, subjective_postflight_items, assessment_request_items
    )
    postflight_review_list = postflight_review_items(
        effective_plan, state, executable_review_items, objective_items
    )
    return postflight_assessment_list, postflight_review_list


def reassessment_blockers(
    plan: PlanModel | None,
    state: StateModel,
    postflight_review_items: list[WorkQueueItem],
) -> list[WorkQueueItem]:
    triage_meta = coerce_mapping((plan or {}).get("epic_triage_meta"))
    blocker_triage_snapshot = (
        build_triage_snapshot(plan, state) if isinstance(plan, dict) else None
    )
    if not triage_meta.get("last_completed_at") or blocker_triage_snapshot is None:
        return []
    if not blocker_triage_snapshot.triage_has_run:
        return []
    if (
        blocker_triage_snapshot.has_triage_in_queue
        or blocker_triage_snapshot.is_triage_stale
    ):
        return []
    return review_blockers(
        postflight_review_items, blocking_dims=scored_dimensions(state)
    )
