"""Canonical request skip visibility and phase-release regressions."""

from __future__ import annotations

from copy import deepcopy

import pytest

from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES
from amussis.engine._plan.schema.constants import WORKFLOW_DEFERRED_DISPOSITION_ID
from amussis.engine._plan.operations.skip import skip_items, unskip_items
from amussis.engine._plan.lifecycle.mode import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    LIFECYCLE_PHASE_REVIEW_INITIAL,
    LIFECYCLE_PHASE_SCAN,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.sync import reconcile_plan
from amussis.engine._work_queue.core import QueueBuildOptions, build_work_queue
from amussis.engine._work_queue.snapshot import build_queue_snapshot


def _subjective_state(*dimension_keys: str, initial: bool = False) -> dict:
    score = 0.0 if initial else 70.0
    dimension_scores = {}
    assessments = {}
    for dimension_key in dimension_keys:
        dimension_scores[DISPLAY_NAMES[dimension_key]] = {
            "score": score,
            "strict": score,
            "failing": 0,
            "checks": 0 if initial else 1,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dimension_key,
                    "placeholder": initial,
                },
            },
        }
        assessments[dimension_key] = {
            "score": score,
            "placeholder": initial,
            "needs_review_refresh": not initial,
        }
    issues: dict[str, dict] = {}
    return {
        "issues": issues,
        "work_items": issues,
        "scan_count": 5,
        "dimension_scores": dimension_scores,
        "subjective_assessments": assessments,
        "assessment_import_audit": [],
    }


def _plan_with_subjective_items(*dimension_keys: str) -> dict:
    plan = empty_plan()
    plan["refresh_state"] = {
        "lifecycle_phase": "plan",
        "postflight_scan_completed_at_scan_count": 5,
    }
    return plan


def _visible_ids(state: dict, plan: dict) -> set[str]:
    queue = build_work_queue(
        state,
        options=QueueBuildOptions(count=None, include_subjective=True, plan=plan),
    )
    return {item["id"] for item in queue["items"]}


@pytest.mark.parametrize("initial", [True, False], ids=["initial", "postflight"])
def test_skip_unskip_filters_only_the_matching_canonical_dimension(initial: bool) -> None:
    state = _subjective_state("naming_quality", "error_consistency", initial=initial)
    original_state = deepcopy(state)
    plan = _plan_with_subjective_items("naming_quality", "error_consistency")
    skipped_id = "subjective_review::.::naming_quality"
    remaining_id = "subjective_review::.::error_consistency"
    expected_phase = (
        LIFECYCLE_PHASE_REVIEW_INITIAL
        if initial
        else LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    )

    assert _visible_ids(state, plan) == {skipped_id, remaining_id}
    assert skip_items(plan, [skipped_id]) == 1

    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == expected_phase
    assert _visible_ids(state, plan) == {remaining_id}
    assert {item["id"] for item in snapshot.execution_items} == {remaining_id}
    assert skipped_id not in {item["id"] for item in snapshot.backlog_items}
    assert snapshot.subjective_initial_count == (1 if initial else 0)
    assert snapshot.subjective_postflight_count == (0 if initial else 1)
    assert snapshot.assessment_postflight_count == (0 if initial else 1)

    assert unskip_items(plan, [skipped_id]) == (1, [skipped_id], [])
    restored = build_queue_snapshot(state, plan=plan)
    assert restored.phase == expected_phase
    assert _visible_ids(state, plan) == {skipped_id, remaining_id}
    assert restored.subjective_initial_count == (2 if initial else 0)
    assert restored.subjective_postflight_count == (0 if initial else 2)
    assert restored.assessment_postflight_count == (0 if initial else 2)
    assert state == original_state


@pytest.mark.parametrize("initial", [True, False], ids=["initial", "postflight"])
def test_skipping_last_canonical_item_releases_phase_until_unskipped(initial: bool) -> None:
    state = _subjective_state("naming_quality", initial=initial)
    original_state = deepcopy(state)
    plan = _plan_with_subjective_items("naming_quality")
    subjective_id = "subjective_review::.::naming_quality"
    expected_phase = (
        LIFECYCLE_PHASE_REVIEW_INITIAL
        if initial
        else LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    )
    assert build_queue_snapshot(state, plan=plan).phase == expected_phase

    skip_items(plan, [subjective_id])

    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_SCAN
    assert _visible_ids(state, plan) == {WORKFLOW_DEFERRED_DISPOSITION_ID}
    assert WORKFLOW_DEFERRED_DISPOSITION_ID in {
        item["id"] for item in snapshot.all_scan_items
    }
    assert snapshot.subjective_initial_count == 0
    assert snapshot.subjective_postflight_count == 0
    assert snapshot.assessment_postflight_count == 0
    assert subjective_id not in {item["id"] for item in snapshot.backlog_items}

    unskip_items(plan, [subjective_id])

    assert build_queue_snapshot(state, plan=plan).phase == expected_phase
    assert _visible_ids(state, plan) == {subjective_id}
    assert state == original_state


def test_unrelated_canonical_skip_preserves_visibility_and_assessments() -> None:
    state = _subjective_state("naming_quality", "error_consistency")
    original_state = deepcopy(state)
    plan = _plan_with_subjective_items("naming_quality", "error_consistency")

    skip_items(plan, ["subjective_review::.::abstraction_fit"])

    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert _visible_ids(state, plan) == {
        "subjective_review::.::naming_quality",
        "subjective_review::.::error_consistency",
    }
    assert snapshot.subjective_postflight_count == 2
    assert snapshot.assessment_postflight_count == 2
    assert state == original_state


@pytest.mark.parametrize("skip_kind", ["temporary", "permanent"])
def test_fresh_cycle_reconciliation_holds_skipped_never_reviewed_dimensions(
    skip_kind: str,
) -> None:
    """A skipped canonical request stays skipped across reconcile.

    Dimensions are not queue rows, so there is nothing to resurface
    into ``queue_order``: the skip holds, the phase releases to scan,
    and a temporary skip surfaces the deferred-disposition gate.
    Unskipping returns the request to the served lane.
    """
    state = _subjective_state("naming_quality", initial=True)
    original_state = deepcopy(state)
    plan = empty_plan()
    request_id = "subjective_review::.::naming_quality"
    skip_items(plan, [request_id], kind=skip_kind)
    assert _visible_ids(state, plan).isdisjoint({request_id})

    reconcile_plan(plan, state, target_strict=95.0)

    snapshot = build_queue_snapshot(state, plan=plan)
    assert request_id in plan["skipped"]
    assert request_id not in plan["queue_order"]
    assert snapshot.phase == LIFECYCLE_PHASE_SCAN
    assert snapshot.subjective_initial_count == 0
    assert snapshot.subjective_postflight_count == 0
    assert request_id not in _visible_ids(state, plan)
    if skip_kind == "temporary":
        assert WORKFLOW_DEFERRED_DISPOSITION_ID in _visible_ids(state, plan)

    unskip_items(plan, [request_id])
    assert _visible_ids(state, plan) == {request_id}
    assert state == original_state
