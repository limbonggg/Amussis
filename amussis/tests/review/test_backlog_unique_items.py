"""Backlog partitions expose each tracked issue once before ranking and paging."""

from __future__ import annotations

from copy import deepcopy

from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.snapshot import build_queue_snapshot
from amussis.engine._work_queue.plan_policy import build_backlog_queue


# Queue-owned archetype on purpose: unplanned judgment findings are
# execution-by-default (see executable_objective_ids) and never appear
# in backlog partitions; these tests pin backlog uniqueness for work
# whose execution signal is queue membership.
def _issue(identifier: str, *, detector: str = "unused", status: str = "open") -> dict:
    return {
        "id": identifier,
        "detector": detector,
        "file": "src/example.py",
        "tier": 3,
        "confidence": "high",
        "summary": "Synthetic issue",
        "status": status,
        "detail": {},
    }


def _state_and_plan(*unplanned_ids: str) -> tuple[dict, dict]:
    planned_id = "unused::src/planned.py::example"
    issues = {
        identifier: _issue(identifier)
        for identifier in (planned_id, *unplanned_ids)
    }
    state = {"issues": issues, "work_items": issues, "dimension_scores": {}}
    plan = empty_plan()
    plan["queue_order"] = [planned_id]
    return state, plan


def test_unplanned_mechanical_issue_occurs_once_across_backlog_partitions() -> None:
    issue_id = "unused::src/unplanned.py::example"
    state, plan = _state_and_plan(issue_id)
    original_state = deepcopy(state)
    snapshot = build_queue_snapshot(state, plan=plan)
    queue = build_backlog_queue(
        state,
        options=QueueBuildOptions(count=None, include_subjective=False, plan=plan),
    )

    assert [item["id"] for item in snapshot.backlog_items if item["kind"] == "issue"] == [issue_id]
    assert [item["id"] for item in queue["items"]] == [issue_id]
    assert queue["total"] == snapshot.objective_backlog_count == 1
    assert state == original_state


def test_backlog_count_limit_is_applied_to_distinct_issue_ids() -> None:
    issue_ids = [f"unused::src/{letter}.py::example" for letter in "abcd"]
    state, plan = _state_and_plan(*issue_ids)
    queue = build_backlog_queue(
        state,
        options=QueueBuildOptions(count=2, include_subjective=False, plan=plan),
    )

    assert queue["total"] == 4
    assert [item["id"] for item in queue["items"]] == issue_ids[:2]
    assert [item["queue_position"] for item in queue["items"]] == [1, 2]


def test_backlog_scope_preserves_each_matching_issue_once() -> None:
    unplanned_id = "unused::src/unplanned.py::example"
    other_id = "structural::src/other.py::example"
    state, plan = _state_and_plan(unplanned_id)
    state["work_items"][other_id] = _issue(other_id, detector="structural")
    queue = build_backlog_queue(
        state,
        options=QueueBuildOptions(count=None, scope="unused", include_subjective=False, plan=plan),
    )

    assert [item["id"] for item in queue["items"]] == [unplanned_id]
    assert queue["total"] == 1


def test_skipped_and_resolved_issues_retain_visibility_policy() -> None:
    open_id = "unused::src/open.py::example"
    skipped_id = "unused::src/skipped.py::example"
    fixed_id = "unused::src/fixed.py::example"
    state, plan = _state_and_plan(open_id, skipped_id, fixed_id)
    state["work_items"][fixed_id]["status"] = "fixed"
    plan["skipped"][skipped_id] = {"kind": "temporary"}
    default = build_backlog_queue(
        state,
        options=QueueBuildOptions(count=None, include_subjective=False, plan=plan),
    )
    with_skipped = build_backlog_queue(
        state,
        options=QueueBuildOptions(count=None, include_subjective=False, include_skipped=True, plan=plan),
    )

    assert [item["id"] for item in default["items"]] == [open_id]
    assert [item["id"] for item in with_skipped["items"]] == [open_id, skipped_id]
    assert default["total"] == 1
    assert with_skipped["total"] == 2


def test_empty_backlog_partition_never_falls_back_to_execution_items() -> None:
    """With a plan, the backlog view is the backlog partition, not the head.

    ``items_for_visibility`` used ``backlog_items or execution_items``
    unconditionally, so a snapshot whose backlog partition was empty surfaced
    execution items under the backlog view — contradicting
    ``build_backlog_queue``'s "excluding work already tracked in the plan" and
    duplicating the execution head in the backlog surface.

    Without a plan the fallback stays: there is no plan-tracked partition to
    exclude from, and the backlog surface is the pre-plan "everything open"
    view, which is exactly the execution partition.
    """
    from types import SimpleNamespace

    from amussis.engine._work_queue.models import QueueVisibility
    from amussis.engine._work_queue.selection import items_for_visibility

    def _snapshot(*, plan_tracks_work: bool):
        return SimpleNamespace(
            backlog_items=(),
            execution_items=({"id": "smells::src/planned.py::x", "kind": "issue"},),
            plan_tracks_work=plan_tracks_work,
        )

    with_plan = items_for_visibility(
        snapshot=_snapshot(plan_tracks_work=True),
        visibility=QueueVisibility.BACKLOG,
    )
    without_plan = items_for_visibility(
        snapshot=_snapshot(plan_tracks_work=False),
        visibility=QueueVisibility.BACKLOG,
    )
    execution = items_for_visibility(
        snapshot=_snapshot(plan_tracks_work=True),
        visibility=QueueVisibility.EXECUTION,
    )

    assert with_plan == []
    assert [item["id"] for item in without_plan] == ["smells::src/planned.py::x"]
    assert [item["id"] for item in execution] == ["smells::src/planned.py::x"]


def test_snapshot_reports_whether_the_plan_tracks_work() -> None:
    """Pin the wiring the backlog fallback keys on.

    ``load_plan`` returns ``empty_plan()`` — never ``None`` — so the fallback
    decision runs on a plan dict; a stale or hardcoded flag here silently
    changes which surface ``amussis backlog`` renders.
    """
    planned_id = "unused::src/planned.py::example"
    issues = {planned_id: _issue(planned_id)}
    state = {"issues": issues, "work_items": issues, "dimension_scores": {}}

    assert build_queue_snapshot(state, plan=empty_plan()).plan_tracks_work is False

    plan = empty_plan()
    plan["queue_order"] = [planned_id]
    assert build_queue_snapshot(state, plan=plan).plan_tracks_work is True
