"""``--include-skipped`` must surface plan-skipped items whatever their status.

``plan skip`` writes the state disposition for the skip kind (temporary ->
``deferred``, triaged_out -> ``triaged_out``, permanent -> ``wontfix``,
false_positive -> ``false_positive``). Rebuilding the missing skipped items
with the open-status filter therefore hid exactly the items the flag asked
for, while the queue summary kept counting them as hidden.
"""

from __future__ import annotations

from amussis.app.commands.plan.queue_render import _build_queue_items
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state


def _issue(issue_id: str, status: str) -> dict:
    return {
        "id": issue_id,
        "status": status,
        "detector": "unused",
        "file": "src/a.py",
        "tier": 3,
        "confidence": "medium",
        "summary": issue_id,
        "detail": {},
    }


def _state() -> dict:
    state = empty_state()
    state["work_items"] = {
        "deferred-id": _issue("deferred-id", "deferred"),
        "triaged-id": _issue("triaged-id", "triaged_out"),
        "open-id": _issue("open-id", "open"),
    }
    return state


def _plan() -> dict:
    plan = empty_plan()
    plan["skipped"] = {
        "deferred-id": {"issue_id": "deferred-id", "kind": "temporary"},
        "triaged-id": {"issue_id": "triaged-id", "kind": "triaged_out"},
    }
    return plan


def test_include_skipped_appends_deferred_and_triaged_out_items() -> None:
    items, _queue = _build_queue_items(
        state=_state(),
        plan=_plan(),
        include_skipped=True,
        effective_cluster=None,
    )

    by_id = {item["id"]: item for item in items}
    assert {"deferred-id", "triaged-id"} <= set(by_id)
    assert by_id["deferred-id"].get("plan_skipped")
    assert by_id["triaged-id"].get("plan_skipped")


def test_without_include_skipped_the_items_stay_hidden() -> None:
    items, _queue = _build_queue_items(
        state=_state(),
        plan=_plan(),
        include_skipped=False,
        effective_cluster=None,
    )

    shown = {item["id"] for item in items}
    assert "deferred-id" not in shown
    assert "triaged-id" not in shown
