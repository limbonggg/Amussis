"""Blocker findings must remain executable behind queued mechanical work."""

from __future__ import annotations

from amussis.engine._plan.policy.subjective import compute_subjective_visibility
from amussis.engine._plan.schema import (
    empty_plan,
    executable_objective_ids,
    is_judgment_detector,
)
from amussis.engine.state_api import blocking_open_ids, executable_blocker_ids
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.plan_policy import build_execution_queue
from amussis.engine._work_queue.snapshot import build_queue_snapshot
from amussis.engine.work_queue import has_executable_objective_work
from amussis.intelligence.narrative import signals

_SECURITY_ID = "security::src/app.py::sqli"
_T4_AUTO_QUEUE_ID = "satd::src/app.py::todo"
_T4_JUDGMENT_ID = "test_coverage::src/app.py::coverage"
_MECHANICAL_ID = "unused::src/app.py::import"


def _issue(issue_id: str, detector: str, tier: int) -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "status": "open",
        "file": "src/app.py",
        "tier": tier,
        "confidence": "high",
        "summary": issue_id,
        "detail": {},
        "work_item_kind": "mechanical_defect",
        "origin": "scan",
    }


def _state() -> dict:
    issues = {
        _SECURITY_ID: _issue(_SECURITY_ID, "security", 2),
        _T4_AUTO_QUEUE_ID: _issue(_T4_AUTO_QUEUE_ID, "satd", 4),
        _T4_JUDGMENT_ID: _issue(_T4_JUDGMENT_ID, "test_coverage", 4),
        _MECHANICAL_ID: _issue(_MECHANICAL_ID, "unused", 3),
    }
    return {
        "issues": issues,
        "work_items": issues,
        "scan_count": 1,
        "scan_path": "src",
    }


def _queued_mechanical_plan() -> dict:
    plan = empty_plan()
    plan["queue_order"] = [_MECHANICAL_ID]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}
    return plan


def test_snapshot_and_next_serve_security_and_tier_four_blockers() -> None:
    state = _state()
    plan = _queued_mechanical_plan()
    # Auto-queue detectors (satd) stay queue-driven; the rest of the
    # stop-gate inventory must be servable even when unqueued.
    expected_served = {_SECURITY_ID, _T4_JUDGMENT_ID}

    snapshot = build_queue_snapshot(state, plan=plan)
    execution_ids = {item["id"] for item in snapshot.execution_items}
    assert expected_served <= execution_ids
    assert _T4_AUTO_QUEUE_ID not in execution_ids
    assert has_executable_objective_work(state, plan) is True

    queue = build_execution_queue(
        state, options=QueueBuildOptions(count=None, plan=plan)
    )
    assert expected_served <= {item["id"] for item in queue["items"]}


def test_queued_auto_queue_item_is_still_served() -> None:
    state = _state()
    plan = _queued_mechanical_plan()
    plan["queue_order"] = [_T4_AUTO_QUEUE_ID]

    snapshot = build_queue_snapshot(state, plan=plan)

    assert _T4_AUTO_QUEUE_ID in {item["id"] for item in snapshot.execution_items}


def test_stop_gate_and_executable_blocker_inventories_differ() -> None:
    issues = _state()["work_items"]
    blocker_ids = signals.blocking_open_ids(issues)

    # The stop gate warns about every blocker, including auto-queue debt ...
    assert blocker_ids == {_SECURITY_ID, _T4_AUTO_QUEUE_ID, _T4_JUDGMENT_ID}
    assert signals.count_blocking_open(issues) == len(blocker_ids)
    # ... while the execution set only forces detectors that do not own
    # their own queue membership.
    assert executable_blocker_ids(issues) == {_SECURITY_ID, _T4_JUDGMENT_ID}
    assert blocking_open_ids(issues) == blocker_ids
    assert executable_blocker_ids(issues) <= executable_objective_ids(
        set(issues),
        _queued_mechanical_plan(),
        always_executable_ids=executable_blocker_ids(issues),
    )


def test_executable_work_detects_blocker_behind_stale_queue() -> None:
    issue = _issue(_T4_JUDGMENT_ID, "test_coverage", 4)
    state = {
        "issues": {issue["id"]: issue},
        "work_items": {issue["id"]: issue},
        "scan_count": 1,
        "scan_path": "src",
    }
    plan = empty_plan()
    plan["queue_order"] = ["stale::mechanical"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}

    assert has_executable_objective_work(state, plan) is True


def test_queued_review_does_not_hide_blocker_from_executable_work() -> None:
    review_id = "review::src/app.py::ownership"
    review = _issue(review_id, "review", 3)
    review.update(
        work_item_kind="review_defect",
        origin="review_import",
        detail={"dimension": "design_coherence"},
    )
    blocker = _issue(_T4_JUDGMENT_ID, "test_coverage", 4)
    auto_queue = _issue(_T4_AUTO_QUEUE_ID, "satd", 4)
    state = {
        "issues": {review_id: review, _T4_JUDGMENT_ID: blocker, _T4_AUTO_QUEUE_ID: auto_queue},
        "work_items": {
            review_id: review,
            _T4_JUDGMENT_ID: blocker,
            _T4_AUTO_QUEUE_ID: auto_queue,
        },
        "scan_count": 1,
        "scan_path": "src",
    }
    plan = empty_plan()
    plan["queue_order"] = [review_id]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}

    assert has_executable_objective_work(state, plan) is True
    snapshot = build_queue_snapshot(state, plan=plan)
    execution_ids = {item["id"] for item in snapshot.execution_items}
    backlog_ids = {item["id"] for item in snapshot.backlog_items}
    assert review_id in execution_ids
    assert _T4_JUDGMENT_ID in execution_ids
    # Auto-queue debt is not forced into execution while it is unqueued.
    assert _T4_AUTO_QUEUE_ID not in execution_ids
    assert _T4_AUTO_QUEUE_ID in backlog_ids


def test_always_executable_ids_include_blocker_but_not_skipped_or_non_objectives() -> None:
    plan = _queued_mechanical_plan()
    objective_ids = {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID}

    assert executable_objective_ids(
        objective_ids,
        plan,
        always_executable_ids={_T4_AUTO_QUEUE_ID},
    ) == {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID}
    assert executable_objective_ids(
        {_MECHANICAL_ID},
        plan,
        always_executable_ids={_T4_AUTO_QUEUE_ID},
    ) == {_MECHANICAL_ID}

    plan["skipped"] = {_T4_AUTO_QUEUE_ID: {"kind": "temporary"}}
    assert executable_objective_ids(
        objective_ids,
        plan,
        always_executable_ids={_T4_AUTO_QUEUE_ID},
    ) == {_MECHANICAL_ID}


def test_tier_four_auto_queue_detector_remains_queue_driven_by_default() -> None:
    """satd is tier 4 and auto_queue, so it is not a judgment detector."""
    assert is_judgment_detector("satd") is False
    plan = _queued_mechanical_plan()

    assert executable_objective_ids(
        {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID}, plan
    ) == {_MECHANICAL_ID}


def test_always_executable_ids_leave_tier_three_auto_queue_work_gated() -> None:
    unqueued_auto_queue_id = "unused::src/app.py::other"
    plan = _queued_mechanical_plan()

    assert executable_objective_ids(
        {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID, unqueued_auto_queue_id},
        plan,
        always_executable_ids={_T4_AUTO_QUEUE_ID},
    ) == {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID}


def test_subjective_visibility_includes_always_executable_blocker() -> None:
    policy = compute_subjective_visibility(_state(), plan=_queued_mechanical_plan())

    # security and test_coverage are always-executable blockers, and unused
    # is queued; satd is unqueued auto-queue debt, not a subjective blocker.
    assert policy.objective_count == 3


def test_subjective_visibility_excludes_unqueued_auto_queue_blocker() -> None:
    state = _state()
    issues = {
        _T4_AUTO_QUEUE_ID: state["work_items"][_T4_AUTO_QUEUE_ID],
        _MECHANICAL_ID: state["work_items"][_MECHANICAL_ID],
    }
    narrow_state = {
        "issues": issues,
        "work_items": issues,
        "scan_count": 1,
        "scan_path": "src",
    }

    policy = compute_subjective_visibility(narrow_state, plan=_queued_mechanical_plan())

    assert policy.objective_count == 1


def test_suppressed_queued_objective_is_not_returned_by_fallback() -> None:
    """The no-substantive fallback must not revive a suppressed objective."""
    plan = _queued_mechanical_plan()
    other_id = "exports::src/app.py::public_api"

    assert executable_objective_ids(
        {_MECHANICAL_ID, other_id},
        plan,
        suppressed_ids={_MECHANICAL_ID},
    ) == {other_id}
    assert executable_objective_ids(
        {_MECHANICAL_ID},
        plan,
        suppressed_ids={_MECHANICAL_ID},
    ) == set()
    assert executable_objective_ids(
        {_MECHANICAL_ID, other_id},
        None,
        suppressed_ids={_MECHANICAL_ID},
    ) == {other_id}


def test_suppressed_judgment_objective_is_not_executable() -> None:
    """Suppression removes judgment findings from the unconditional set."""
    plan = _queued_mechanical_plan()

    result = executable_objective_ids(
        {_T4_JUDGMENT_ID, _MECHANICAL_ID},
        plan,
        suppressed_ids={_T4_JUDGMENT_ID},
    )

    assert result == {_MECHANICAL_ID}


def test_suppressed_always_executable_id_is_not_executable() -> None:
    """Suppression wins over always-executable blocker membership."""
    plan = _queued_mechanical_plan()

    result = executable_objective_ids(
        {_T4_AUTO_QUEUE_ID, _MECHANICAL_ID},
        plan,
        suppressed_ids={_T4_AUTO_QUEUE_ID},
        always_executable_ids={_T4_AUTO_QUEUE_ID},
    )

    assert result == {_MECHANICAL_ID}
