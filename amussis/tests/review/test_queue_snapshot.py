"""Behavioral coverage for canonical execution and backlog partitions."""

from __future__ import annotations

from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.snapshot import build_queue_snapshot
def _state_with_unscored_dimensions(*dim_keys: str) -> dict:
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": 0,
            "strict": 0,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": True,
                }
            },
        }
        assessments[dim_key] = {
            "score": 0.0,
            "source": "scan_reset_subjective",
            "placeholder": True,
        }
    work_items: dict[str, dict] = {}
    return {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 1,
        "dimension_scores": dim_scores,
        "subjective_assessments": assessments,
    }


def _state_with_stale_dimensions(*dim_keys: str, score: float = 50.0) -> dict:
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": score,
            "strict": score,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": False,
                }
            },
        }
        assessments[dim_key] = {
            "score": score,
            "needs_review_refresh": True,
            "refresh_reason": "mechanical_issues_changed",
            "stale_since": "2025-01-01T00:00:00+00:00",
        }
    work_items: dict[str, dict] = {}
    return {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 5,
        "dimension_scores": dim_scores,
        "subjective_assessments": assessments,
    }


def test_backlog_has_unique_ids_across_mixed_work_item_kinds() -> None:
    planned_id = "smells::src/a.py::planned"
    # Queue-owned archetype: an unplanned judgment finding is now
    # execution work (executable-by-default), not backlog (D-03).
    mechanical_id = "unused::src/b.py::unplanned"
    review_id = "review::src/b.py::naming"
    assessment_id = "subjective_review::src/b.py::assessment"
    state = {
        "work_items": {
            item_id: {
                "id": item_id,
                "detector": detector,
                "work_item_kind": work_item_kind,
                "file": "src/b.py",
                "status": "open",
                "confidence": "high",
                "tier": 3,
                "summary": item_id,
                "detail": {},
            }
            for item_id, detector, work_item_kind in (
                (planned_id, "smells", "mechanical_defect"),
                (mechanical_id, "unused", "mechanical_defect"),
                (review_id, "review", "review_defect"),
                (assessment_id, "subjective_review", "assessment_request"),
            )
        },
    }
    plan = empty_plan()
    plan["queue_order"] = [planned_id]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "postflight_scan_completed_at_scan_count": 1,
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert [item["id"] for item in snapshot.execution_items] == [planned_id]
    assert [item["id"] for item in snapshot.backlog_items] == [
        mechanical_id,
        assessment_id,
        review_id,
    ]


def _add_review_issue(state: dict, issue_id: str, dimension: str) -> None:
    state["work_items"][issue_id] = {
        "id": issue_id,
        "status": "open",
        "detector": "review",
        "file": "src/a.py",
        "summary": issue_id,
        "detail": {"dimension": dimension},
    }


def test_mixed_queue_execution_is_queue_backed() -> None:
    """Served IDs equal queued IDs, even before triage has ever run.

    Reproduces the post-import state: initial subjective reviews were owed
    by the boundary scan, the import appended review findings, and triage
    has not run for the live set. The default surface must serve the queued
    reviews and findings — no more, no less.
    """
    queued_review = "review::.::holistic::cross_module_architecture::cycle"
    unqueued_review = "review::.::holistic::cross_module_architecture::extra"
    queued_dimension = "subjective_review::.::design_coherence"
    state = _state_with_unscored_dimensions("design_coherence")
    _add_review_issue(state, queued_review, "cross_module_architecture")
    _add_review_issue(state, unqueued_review, "cross_module_architecture")

    plan = empty_plan()
    plan["queue_order"] = [queued_review]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"] = {"lifecycle_phase": "plan"}

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == "review_initial"
    assert {item["id"] for item in snapshot.execution_items} == {
        queued_dimension,
        queued_review,
    }
    assert unqueued_review not in {
        item["id"] for item in snapshot.execution_items
    }
    assert unqueued_review in {item["id"] for item in snapshot.backlog_items}


def test_assessment_phase_serves_only_owed_dimension_items() -> None:
    """Owed dimensions serve regardless of queue_order; completed ones do not."""
    queued_dimension = "subjective_review::.::design_coherence"
    other_dimension = "subjective_review::.::error_consistency"
    state = _state_with_stale_dimensions("design_coherence", "error_consistency")

    plan = empty_plan()
    plan["queue_order"] = [queued_dimension]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"] = {"lifecycle_phase": "plan"}

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == "assessment"
    assert {item["id"] for item in snapshot.execution_items} == {
        queued_dimension,
        other_dimension,
    }


