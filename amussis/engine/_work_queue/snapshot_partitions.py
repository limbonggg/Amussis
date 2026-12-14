"""Item and partition derivation for the canonical queue snapshot.

Split from ``amussis.engine._work_queue.snapshot``, which stays the facade.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from amussis.engine.plan_state import SUBJECTIVE_PREFIX, PlanModel
from amussis.engine.plan_state import executable_objective_ids as _executable_objective_ids
from amussis.engine.plan_state import live_planned_queue_ids as _live_planned_queue_ids

if TYPE_CHECKING:
    from amussis.state_io import StateModel

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._state.filtering import path_scoped_issues
from amussis.engine.contracts.issues import (
    counts_toward_objective_backlog, is_assessment_request, is_review_work_item,
)
from amussis.engine._work_queue.ranking import build_issue_items
from amussis.engine._work_queue.review_scope import (
    review_blockers, scored_dimensions,
)
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
)
from amussis.engine.scan_path_option import _ScanPathFromState
from amussis.engine._work_queue.synthetic import (
    build_subjective_items, build_triage_stage_items,
)
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item, build_create_plan_item,
    build_deferred_disposition_item, build_import_scores_item,
    build_run_scan_item, build_score_checkpoint_item,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.plan_triage import build_triage_snapshot, protected_review_issue_ids

def _option_value(options: object | None, name: str, default: Any) -> Any:
    if options is None:
        return default
    return getattr(options, name, default)


def _resolved_scan_path(options: object | None, state: StateModel) -> str | None:
    scan_path = _option_value(options, "scan_path", scan_path_of(state))
    if isinstance(scan_path, _ScanPathFromState):
        return scan_path_of(state)
    return scan_path


def _is_fresh_boundary(plan: PlanModel | None) -> bool:
    if not isinstance(plan, dict):
        return True
    scores = plan.get("plan_start_scores")
    if not scores:
        return True
    return isinstance(scores, dict) and bool(scores.get("reset"))


def _is_objective_item(item: WorkQueueItem, *, skipped_ids: set[str]) -> bool:
    return (
        item.get("kind") in {"issue", "cluster"}
        and counts_toward_objective_backlog(item)
        and item.get("id", "") not in skipped_ids
    )


def _review_issue_items(
    items: Iterable[WorkQueueItem],
    plan: PlanModel | None = None,
) -> list[WorkQueueItem]:
    """Return review findings visible to automation and queue views.

    Protected IDs stay open in state but absent from the automated queue.
    """
    protected_ids = protected_review_issue_ids(plan)
    return [
        item
        for item in items
        if is_review_work_item(item) and item.get("id", "") not in protected_ids
    ]


def _assessment_request_items(items: Iterable[WorkQueueItem]) -> list[WorkQueueItem]:
    return [item for item in items if is_assessment_request(item)]


def _all_cluster_issue_ids(plan: PlanModel | None) -> set[str]:
    """Return issue IDs owned by any cluster (regardless of status)."""
    if not isinstance(plan, dict):
        return set()
    all_ids: set[str] = set()
    for cluster in coerce_mapping(plan.get("clusters")).values():
        if not isinstance(cluster, dict):
            continue
        for issue_id in coerce_sequence(cluster.get("issue_ids")):
            if isinstance(issue_id, str) and issue_id:
                all_ids.add(issue_id)
    return all_ids


def _queued_work_ids(plan: PlanModel | None) -> set[str]:
    """Return live ``queue_order`` entries.

    Retired ``subjective::*`` mirrors are excluded so they never serve work.
    """
    if not isinstance(plan, dict):
        return set()
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    return {
        str(issue_id)
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
        and issue_id
        and issue_id not in skipped_ids
        and not issue_id.startswith(SUBJECTIVE_PREFIX)
    }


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
    triaged_ids = set(
        (coerce_mapping((plan or {}).get("epic_triage_meta"))).get("triaged_ids", []) or []
    )
    review_ids = executable_review_ids or set()
    review_board_active = _review_board_active(
        plan, state, executable_review_ids or set()
    )

    def _allowed_while_review_active(item_id: str) -> bool:
        """Triage owns execution: only the board and triaged objectives run."""
        return item_id in review_ids or item_id in triaged_ids

    queued_non_review_items = [
        item
        for item in all_issue_items
        if item.get("id", "") in explicit_queue_ids
        and item.get("id", "") not in assessment_request_ids
        and not (
            review_board_active
            and not _allowed_while_review_active(item.get("id", ""))
        )
    ]

    if review_board_active:
        explicit_objective_items = [
            item
            for item in explicit_objective_items
            if _allowed_while_review_active(item.get("id", ""))
        ]

    execution_candidates: list[WorkQueueItem] = []
    seen_execution_ids: set[str] = set()
    for item in [*explicit_objective_items, *queued_non_review_items]:
        item_id = str(item.get("id", ""))
        if not item_id or item_id in seen_execution_ids:
            continue
        seen_execution_ids.add(item_id)
        execution_candidates.append(item)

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


def has_executable_objective_work(
    state: StateModel, plan: PlanModel | None
) -> bool:
    """Whether *state* holds mechanical work the snapshot would serve.

    Reuses ``build_issue_items`` (zone/confidence eligibility) plus the
    objective partition and review-board gate at default scope/chronic.
    """
    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")).keys())
    items = build_issue_items(
        state,
        scan_path=scan_path_of(state),
        status_filter="open",
        scope=None,
        chronic=False,
        forced_ids=_live_planned_queue_ids(plan),
    )
    objective_ids = {
        str(item.get("id", ""))
        for item in items
        if _is_objective_item(item, skipped_ids=skipped_ids)
    }
    executable_ids = _executable_objective_ids(objective_ids, plan)
    executable_review_ids = {
        str(item.get("id", ""))
        for item in _executable_review_issue_items(
            plan, state, _review_issue_items(items, plan)
        )
    }
    if _review_board_active(plan, state, executable_review_ids):
        # Mirror the snapshot merge: an active board serves only board
        # review findings and triaged objectives.
        triaged_ids = set(
            coerce_mapping((plan or {}).get("epic_triage_meta")).get(
                "triaged_ids", []
            )
            or []
        )
        executable_ids &= triaged_ids | executable_review_ids
    if isinstance(plan, dict) and not _live_planned_queue_ids(plan):
        executable_ids -= _all_cluster_issue_ids(plan)
    return bool(executable_ids)


def _subjective_partitions(
    state: StateModel,
    *,
    scoped_issues: dict[str, dict],
    threshold: float,
    plan: PlanModel | None,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    """Split canonical assessment requests into initial/postflight lanes."""
    candidates = build_subjective_items(
        state, scoped_issues, threshold=threshold, plan=plan)
    initial = [item for item in candidates if item.get("initial_review")]
    postflight = [item for item in candidates if not item.get("initial_review")]
    return initial, postflight


def _workflow_partitions(
    plan: PlanModel | None,
    state: StateModel,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem], list[WorkQueueItem]]:
    if not isinstance(plan, dict):
        return [], [], []
    scan_items: list[WorkQueueItem] = [
        item for item in (build_deferred_disposition_item(plan), build_run_scan_item(plan))
        if item is not None
    ]
    postflight_workflow: list[WorkQueueItem] = [
        item for item in (
            build_score_checkpoint_item(plan, state), build_import_scores_item(plan, state),
            build_communicate_score_item(plan, state), build_create_plan_item(plan, state),
        ) if item is not None
    ]
    triage_items = build_triage_stage_items(plan, state)
    return scan_items, postflight_workflow, triage_items


class _Partitions(NamedTuple):
    """All item lists computed from state + plan, before phase resolution."""

    objective_items: list[WorkQueueItem]
    explicit_objective_items: list[WorkQueueItem]
    review_issue_items: list[WorkQueueItem]
    initial_review_items: list[WorkQueueItem]
    subjective_postflight_items: list[WorkQueueItem]
    postflight_assessment_items: list[WorkQueueItem]
    postflight_review_items: list[WorkQueueItem]
    reassessment_blockers: list[WorkQueueItem]
    scan_items: list[WorkQueueItem]
    postflight_workflow_items: list[WorkQueueItem]
    triage_items: list[WorkQueueItem]
    explicit_queue_items: list[WorkQueueItem]
    anchored_execution_items: list[WorkQueueItem]


def _build_item_partitions(
    state: StateModel,
    *,
    effective_plan: PlanModel | None,
    scan_path: str | None,
    scope: str | None,
    chronic: bool,
    target_strict: float,
) -> _Partitions:
    """Build all item partitions from state and plan."""
    skipped_ids = set(coerce_mapping((effective_plan or {}).get("skipped")).keys())
    scoped_issues = path_scoped_issues(
        (coerce_mapping(state.get("work_items")) or coerce_mapping(state.get("issues"))),
        scan_path,
    )

    all_issue_items = build_issue_items(
        state,
        scan_path=scan_path,
        status_filter="open",
        scope=scope,
        chronic=chronic,
        forced_ids=_live_planned_queue_ids(effective_plan),
    )
    objective_items = [
        item
        for item in all_issue_items
        if _is_objective_item(item, skipped_ids=skipped_ids)
    ]
    executable_objective_ids = _executable_objective_ids(
        {item.get("id", "") for item in objective_items}, effective_plan)
    all_clustered_ids = _all_cluster_issue_ids(effective_plan)
    if (
        isinstance(effective_plan, dict)
        and not _live_planned_queue_ids(effective_plan)
        and all_clustered_ids & executable_objective_ids
    ):
        executable_objective_ids -= all_clustered_ids
    explicit_objective_items = [
        item for item in objective_items
        if item.get("id", "") in executable_objective_ids
    ]

    review_issue_items = _review_issue_items(all_issue_items, effective_plan)
    assessment_request_items_list = _assessment_request_items(all_issue_items)
    executable_review_items = _executable_review_issue_items(
        effective_plan, state, review_issue_items)
    review_issue_ids = {item.get("id", "") for item in review_issue_items}
    assessment_request_ids = {
        item.get("id", "") for item in assessment_request_items_list}

    initial_review_items, subjective_postflight_items = _subjective_partitions(
        state, scoped_issues=scoped_issues, threshold=target_strict,
        plan=effective_plan)
    explicit_queue_items, anchored_execution_items = _merge_execution_candidates(
        all_issue_items=all_issue_items,
        explicit_objective_items=explicit_objective_items,
        plan=effective_plan,
        state=state,
        review_issue_ids=review_issue_ids,
        assessment_request_ids=assessment_request_ids,
        executable_review_ids={
            str(item.get("id", "")) for item in executable_review_items
        },
    )

    _seen_assessment_ids: set[str] = set()
    postflight_assessment_items = []
    for _item in subjective_postflight_items:
        if (
            _item.get("kind") == "subjective_dimension"
            and int(
                (coerce_mapping(_item.get("detail"))).get("open_review_issues", 0)
            )
            > 0
        ):
            continue
        _item_id = str(_item.get("id", ""))
        if _item_id and _item_id in _seen_assessment_ids:
            continue
        _seen_assessment_ids.add(_item_id)
        postflight_assessment_items.append(_item)
    # Persisted assessment requests are presentation, not execution: an
    # objective/CI profile does not present them (rows stay in state).
    persisted_requests = (
        []
        if subjective_synthesis_suppressed(state)
        else assessment_request_items_list
    )
    for _item in persisted_requests:
        _item_id = str(_item.get("id", ""))
        if _item_id and _item_id in _seen_assessment_ids:
            continue
        _seen_assessment_ids.add(_item_id)
        postflight_assessment_items.append(_item)
    postflight_review_items = list(executable_review_items)
    triage_in_queue = bool(
        isinstance(effective_plan, dict)
        and build_triage_snapshot(effective_plan, state).has_triage_in_queue)
    if not triage_in_queue:
        postflight_review_items += [
            item for item in objective_items
            if isinstance(item.get("detail"), dict)
            and str(item["detail"].get("dimension", "")).strip()
        ]

    scan_items, postflight_workflow_items, triage_items = _workflow_partitions(
        effective_plan, state)

    triage_meta = coerce_mapping((effective_plan or {}).get("epic_triage_meta"))
    blocker_triage_snapshot = (
        build_triage_snapshot(effective_plan, state)
        if isinstance(effective_plan, dict)
        else None
    )
    reassessment_blockers = (
        review_blockers(
            postflight_review_items, blocking_dims=scored_dimensions(state),
        )
        if triage_meta.get("last_completed_at")
        and blocker_triage_snapshot is not None
        and blocker_triage_snapshot.triage_has_run
        and not blocker_triage_snapshot.has_triage_in_queue
        and not blocker_triage_snapshot.is_triage_stale
        else []
    )

    return _Partitions(
        objective_items=objective_items,
        explicit_objective_items=explicit_objective_items,
        review_issue_items=review_issue_items,
        initial_review_items=initial_review_items,
        subjective_postflight_items=subjective_postflight_items,
        postflight_assessment_items=postflight_assessment_items,
        postflight_review_items=postflight_review_items,
        reassessment_blockers=reassessment_blockers,
        scan_items=scan_items,
        postflight_workflow_items=postflight_workflow_items,
        triage_items=triage_items,
        explicit_queue_items=explicit_queue_items,
        anchored_execution_items=anchored_execution_items,
    )
