from __future__ import annotations

from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.sync.phase_cleanup import prune_synthetic_for_phase


def test_workflow_cleanup_prunes_nothing() -> None:
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "triage::observe",
        "unused::src/a.ts::x",
    ]
    plan["overrides"] = {
        "workflow::communicate-score": {"issue_id": "workflow::communicate-score"},
    }
    plan["clusters"] = {
        "mixed": {
            "name": "mixed",
            "issue_ids": [
                "workflow::communicate-score",
                "unused::src/a.ts::x",
            ],
        }
    }

    pruned = prune_synthetic_for_phase(plan, "workflow")

    assert pruned == []
    assert plan["queue_order"] == [
        "workflow::communicate-score",
        "triage::observe",
        "unused::src/a.ts::x",
    ]
    assert "workflow::communicate-score" in plan["overrides"]
    assert plan["clusters"]["mixed"]["issue_ids"] == [
        "workflow::communicate-score",
        "unused::src/a.ts::x",
    ]


def test_review_postflight_cleanup_prunes_workflow_only() -> None:
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "review::src/a.ts::naming",
    ]

    pruned = prune_synthetic_for_phase(plan, "review")

    assert pruned == ["workflow::communicate-score"]
    assert plan["queue_order"] == [
        "review::src/a.ts::naming",
    ]


def test_execute_cleanup_prunes_workflow_and_triage_prefixes() -> None:
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "triage::observe",
        "unused::src/a.ts::x",
    ]

    pruned = prune_synthetic_for_phase(plan, "execute")

    assert pruned == [
        "workflow::communicate-score",
        "triage::observe",
    ]
    assert plan["queue_order"] == [
        "unused::src/a.ts::x",
    ]
