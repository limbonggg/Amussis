"""Tests for subjective queue ordering across cycle boundaries."""

from __future__ import annotations

from amussis.engine._plan.sync.dimensions import sync_subjective_dimensions
from amussis.tests.plan.test_stale_dimensions import (
    _plan_with_queue,
    _state_with_stale_dimensions,
    _state_with_under_target_dimensions,
    _state_with_unscored_dimensions,
)


def test_unscored_appends_after_existing() -> None:
    """Unscored dims append to back, never reorder existing items."""
    plan = _plan_with_queue("issue_a", "issue_b")
    plan["promoted_ids"] = ["issue_a"]
    state = _state_with_unscored_dimensions("design_coherence")

    result = sync_subjective_dimensions(plan, state)
    assert len(result.injected) == 1
    assert plan["queue_order"] == [
        "issue_a",
        "issue_b",
        "subjective::design_coherence",
    ]


def test_unscored_multiple_append_to_back() -> None:
    """Multiple unscored dims all append to back."""
    plan = _plan_with_queue("issue_a", "issue_b", "issue_c")
    state = _state_with_unscored_dimensions("design_coherence", "error_consistency")

    result = sync_subjective_dimensions(plan, state)
    assert len(result.injected) == 2
    assert plan["queue_order"][:3] == ["issue_a", "issue_b", "issue_c"]
    assert all(fid.startswith("subjective::") for fid in plan["queue_order"][3:5])


def test_stale_injects_despite_objective_backlog() -> None:
    """Stale dims are non-deferrable and move ahead of objective items."""
    plan = _plan_with_queue("some_issue::file.py::abc123")
    state = _state_with_stale_dimensions("design_coherence", "error_consistency")
    state["work_items"]["some_issue::file.py::abc123"] = {
        "id": "some_issue::file.py::abc123",
        "status": "open",
        "detector": "smells",
    }

    result = sync_subjective_dimensions(plan, state)

    assert result.injected == [
        "subjective::design_coherence",
        "subjective::error_consistency",
    ]
    assert plan["queue_order"] == [
        "subjective::design_coherence",
        "subjective::error_consistency",
        "some_issue::file.py::abc123",
    ]


def test_stale_injection_ignores_preserved_plan_start_scores() -> None:
    """Mid-cycle state does not block stale subjective work."""
    plan = _plan_with_queue("some_issue::file.py::abc123")
    plan["plan_start_scores"] = {
        "strict": 80.0,
        "overall": 82.0,
        "objective": 84.0,
        "verified": 78.0,
    }
    state = _state_with_stale_dimensions("design_coherence")
    state["work_items"]["some_issue::file.py::abc123"] = {
        "id": "some_issue::file.py::abc123",
        "status": "open",
        "detector": "smells",
    }

    result = sync_subjective_dimensions(plan, state)

    assert result.injected == ["subjective::design_coherence"]
    assert plan["queue_order"] == [
        "subjective::design_coherence",
        "some_issue::file.py::abc123",
    ]


def test_unscored_still_skipped_mid_cycle_with_preserved_scores() -> None:
    """Placeholder reviews remain cycle-boundary-only."""
    plan = _plan_with_queue("issue_a")
    plan["plan_start_scores"] = {
        "strict": 80.0,
        "overall": 82.0,
        "objective": 84.0,
        "verified": 78.0,
    }
    state = _state_with_unscored_dimensions("design_coherence")

    result = sync_subjective_dimensions(plan, state)

    assert result.injected == []
    assert plan["queue_order"] == ["issue_a"]


def test_stale_promotes_ahead_of_existing_objective_items() -> None:
    """Stale reviews belong before objective work, not appended behind it."""
    plan = _plan_with_queue("issue_a", "issue_b")
    state = _state_with_stale_dimensions("design_coherence")
    state["work_items"]["issue_a"] = {
        "id": "issue_a",
        "status": "open",
        "detector": "smells",
    }
    state["work_items"]["issue_b"] = {
        "id": "issue_b",
        "status": "open",
        "detector": "smells",
    }

    result = sync_subjective_dimensions(plan, state)

    assert len(result.injected) == 1
    assert plan["queue_order"] == [
        "subjective::design_coherence",
        "issue_a",
        "issue_b",
    ]


def test_under_target_still_defers_mid_cycle() -> None:
    """Under-target reviews keep the old mid-cycle deferral behavior."""
    plan = _plan_with_queue("some_issue::file.py::abc123")
    plan["plan_start_scores"] = {"strict": 80.0}
    state = _state_with_stale_dimensions("design_coherence")
    state["subjective_assessments"]["design_coherence"]["needs_review_refresh"] = False
    state["work_items"]["some_issue::file.py::abc123"] = {
        "id": "some_issue::file.py::abc123",
        "status": "open",
        "detector": "smells",
    }

    result = sync_subjective_dimensions(plan, state)

    assert result.injected == []
    assert plan["queue_order"] == ["some_issue::file.py::abc123"]


def test_no_subjective_dims_no_injection() -> None:
    """No subjective state means no queue changes."""
    plan = _plan_with_queue("some_issue::file.py::abc123")
    work_items: dict[str, dict] = {}
    state = {"work_items": work_items, "issues": work_items, "scan_count": 5}

    result = sync_subjective_dimensions(plan, state)
    assert result.injected == []
    assert plan["queue_order"] == ["some_issue::file.py::abc123"]


def test_queued_unscored_survives_mid_cycle_when_review_work_appears() -> None:
    """A queued, still-unscored review keeps its slot when findings arrive.

    Reproduces the review-import loss: the boundary scan queues unscored
    reviews, the import appends two review findings (so the live planned queue
    becomes non-empty mid-cycle), and the old ``initial_review_allowed`` gate
    pruned every still-needed review. The queue is the execution source of
    truth; a queued review may not vanish because other work appeared.
    """
    review_ids = (
        "review::.::holistic::cross_module_architecture::cycle",
        "review::.::holistic::cross_module_architecture::facade_bypass",
    )
    plan = _plan_with_queue("subjective::design_coherence", *review_ids)
    plan["plan_start_scores"] = {"strict": 80.0}
    state = _state_with_unscored_dimensions("design_coherence")
    for issue_id in review_ids:
        state["work_items"][issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "review",
            "detail": {"dimension": "cross_module_architecture"},
        }

    result = sync_subjective_dimensions(plan, state)

    assert result.pruned == []
    assert plan["queue_order"] == ["subjective::design_coherence", *review_ids]


def test_under_target_dimension_covered_by_open_review_finding_is_pruned() -> None:
    """A dimension with open findings is represented by them, not by a placeholder.

    The snapshot suppresses dimension items whose ``open_review_issues`` count
    is nonzero, so keeping the synthetic ID queued would make the plan track
    work no execution surface can serve. It returns on the next boundary scan
    if still under target once the findings resolve.
    """
    review_id = "review::.::holistic::design_coherence::find"
    plan = _plan_with_queue("subjective::design_coherence", review_id)
    plan["plan_start_scores"] = {"strict": 80.0}
    state = _state_with_under_target_dimensions("design_coherence")
    state["work_items"][review_id] = {
        "id": review_id,
        "status": "open",
        "detector": "review",
        "detail": {"dimension": "design_coherence"},
    }

    result = sync_subjective_dimensions(plan, state)

    assert plan["queue_order"] == [review_id]
    assert "subjective::design_coherence" in result.pruned


def test_plan_reset_sentinel_is_not_mid_cycle() -> None:
    """Lifecycle reset sentinel should not count as an active cycle."""
    from amussis.engine._plan.operations.lifecycle import reset_plan
    from amussis.engine._plan.sync.context import is_mid_cycle

    plan = _plan_with_queue("some_issue::file.py::abc123")
    plan["plan_start_scores"] = {"strict": 80.0, "overall": 80.0}
    reset_plan(plan)

    assert plan["plan_start_scores"] == {"reset": True}
    assert is_mid_cycle(plan) is False


def test_triage_appends_to_back() -> None:
    """Triage stage IDs append to back, never reorder existing items."""
    from amussis.engine._plan.constants import TRIAGE_STAGE_IDS
    from amussis.engine._plan.sync.triage import sync_triage_needed

    plan = _plan_with_queue("issue_a", "issue_b")
    plan["epic_triage_meta"] = {"issue_snapshot_hash": "old_hash"}
    work_items = {
        "review::file.py::abc": {"status": "open", "detector": "review"},
    }
    state = {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 5,
    }

    result = sync_triage_needed(plan, state)
    assert result.injected
    assert plan["queue_order"][0] == "issue_a"
    assert plan["queue_order"][1] == "issue_b"
    assert plan["queue_order"][2] == "triage::strategize"
    assert all(sid in plan["queue_order"] for sid in TRIAGE_STAGE_IDS)
