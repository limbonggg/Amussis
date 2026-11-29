"""Tests for queue progress and frozen score display helpers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from amussis.app.commands.helpers.queue_progress import (
    QueueBreakdown,
    ScoreDisplayMode,
    format_queue_block,
    format_queue_headline,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    plan_ordered_in_queue,
    print_execution_or_reveal,
    print_frozen_score_with_queue_context,
    score_display_mode,
    show_score_with_plan_context,
)
from amussis.engine._work_queue.helpers import is_subjective_queue_item

# ── is_subjective_queue_item ─────────────────────────────────────


def testis_subjective_queue_item_plain():
    assert is_subjective_queue_item({"kind": "subjective_dimension"}) is True


def testis_subjective_queue_item_issue():
    assert is_subjective_queue_item({"kind": "issue"}) is False


def testis_subjective_queue_item_collapsed_cluster_all_subjective():
    item = {
        "kind": "cluster",
        "members": [
            {"kind": "subjective_dimension"},
            {"kind": "subjective_dimension"},
        ],
    }
    assert is_subjective_queue_item(item) is True


def testis_subjective_queue_item_collapsed_cluster_mixed():
    item = {
        "kind": "cluster",
        "members": [
            {"kind": "subjective_dimension"},
            {"kind": "issue"},
        ],
    }
    assert is_subjective_queue_item(item) is False


def testis_subjective_queue_item_collapsed_cluster_empty_members():
    assert is_subjective_queue_item({"kind": "cluster", "members": []}) is False


# ── get_plan_start_strict ────────────────────────────────────


def test_get_plan_start_strict_returns_score():
    plan = {"plan_start_scores": {"strict": 74.4}}
    assert get_plan_start_strict(plan) == 74.4


def test_get_plan_start_strict_returns_none_when_no_plan():
    assert get_plan_start_strict(None) is None
    assert get_plan_start_strict({}) is None


def test_get_plan_start_strict_returns_none_when_no_scores():
    plan = {"plan_start_scores": {}}
    assert get_plan_start_strict(plan) is None

def test_get_plan_start_strict_ignores_the_reset_sentinel():
    """``{"reset": True}`` means "seed real scores on the next scan".

    ``is_mid_cycle`` and the sync pipeline already read it that way; a hybrid
    payload carrying both the sentinel and a stale ``strict`` must not freeze a
    baseline the plan itself declares reset.
    """
    assert get_plan_start_strict({"plan_start_scores": {"reset": True}}) is None
    assert (
        get_plan_start_strict({"plan_start_scores": {"reset": True, "strict": 75.0}})
        is None
    )


# ── QueueBreakdown ───────────────────────────────────────────


def test_queue_breakdown_defaults():
    b = QueueBreakdown()
    assert b.queue_total == 0
    assert b.plan_ordered == 0
    assert b.stale_plan_ordered == 0
    assert b.skipped == 0
    assert b.subjective == 0
    assert b.workflow == 0
    assert b.objective_actionable == 0
    assert b.focus_cluster is None
    assert b.focus_cluster_count == 0
    assert b.focus_cluster_total == 0


def test_queue_breakdown_objective_actionable_zero_for_review_phase() -> None:
    b = QueueBreakdown(queue_total=4, lifecycle_phase="review")
    assert b.objective_actionable == 0


def test_queue_breakdown_objective_actionable_excludes_subjective_and_workflow():
    b = QueueBreakdown(queue_total=10, subjective=3, workflow=2)
    assert b.objective_actionable == 5


def test_queue_breakdown_objective_actionable_floors_at_zero():
    b = QueueBreakdown(queue_total=3, subjective=2, workflow=1)
    assert b.objective_actionable == 0


def test_queue_breakdown_objective_actionable_with_only_subjective():
    """When only subjective items remain, objective_actionable is 0."""
    b = QueueBreakdown(queue_total=5, subjective=5, workflow=0)
    assert b.objective_actionable == 0


def test_queue_breakdown_frozen():
    b = QueueBreakdown(queue_total=10, plan_ordered=5)
    with pytest.raises(AttributeError):
        b.queue_total = 20  # type: ignore[misc]


# ── score_display_mode ──────────────────────────────────────


def test_score_display_mode_live_when_no_plan_start():
    b = QueueBreakdown(queue_total=10)
    assert score_display_mode(b, None) is ScoreDisplayMode.LIVE


def test_score_display_mode_live_when_no_breakdown():
    assert score_display_mode(None, 80.0) is ScoreDisplayMode.LIVE


def test_score_display_mode_frozen_when_objective_work_remains():
    b = QueueBreakdown(queue_total=5, subjective=2, workflow=0)
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.FROZEN


def test_score_display_mode_phase_transition_when_only_subjective():
    b = QueueBreakdown(queue_total=3, subjective=3, workflow=0)
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.PHASE_TRANSITION


def test_score_display_mode_phase_transition_when_only_workflow():
    b = QueueBreakdown(queue_total=1, subjective=0, workflow=1)
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.PHASE_TRANSITION


def test_score_display_mode_live_when_scan_phase_is_active() -> None:
    b = QueueBreakdown(queue_total=1, workflow=1, lifecycle_phase="scan")
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.LIVE


def test_score_display_mode_frozen_when_execute_phase_is_active() -> None:
    b = QueueBreakdown(queue_total=1, lifecycle_phase="execute")
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.FROZEN


def test_score_display_mode_live_when_queue_empty():
    b = QueueBreakdown(queue_total=0)
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.LIVE


@pytest.mark.parametrize("phase", ["review", "execute", "workflow"])
def test_score_display_mode_live_when_queue_drained_any_lifecycle(phase: str):
    """queue_total=0 always returns LIVE regardless of lifecycle phase (#441)."""
    b = QueueBreakdown(queue_total=0, lifecycle_phase=phase)
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.LIVE


@pytest.mark.parametrize("phase", ["review", "assessment", "workflow", "triage"])
def test_score_display_mode_transition_only_when_backlog_is_empty(phase: str) -> None:
    """A postflight phase announces completion only if no objective work is open.

    The banner says "Objective queue complete".  A phase name is not evidence
    of that; the objective backlog is.
    """
    drained = QueueBreakdown(queue_total=2, subjective=2, lifecycle_phase=phase)
    assert score_display_mode(drained, 80.0) is ScoreDisplayMode.PHASE_TRANSITION

    backlogged = QueueBreakdown(
        queue_total=2, subjective=2, lifecycle_phase=phase, objective_backlog=11
    )
    assert score_display_mode(backlogged, 80.0) is ScoreDisplayMode.FROZEN


def test_score_display_mode_initial_review_never_claims_completion() -> None:
    """The initial review runs before execution: nothing can have drained.

    Measured on a first run: 11 open objective issues, 2 unassessed
    subjective dimensions, phase ``review_initial``.  Reporting
    PHASE_TRANSITION printed "Objective queue complete (plan-start was 75.0).
    2 subjective items remain." above "open (in-scope): 11".

    It must be FROZEN, not LIVE: ``LIVE`` also means "the queue is clear, a
    scan is allowed", and ``scan/preflight.py`` returns early on it.  LIVE
    here let a second scan regenerate issue IDs, clear ``plan_start_scores``
    and print "Queue cycle complete!" with the whole backlog still open.
    """
    b = QueueBreakdown(
        queue_total=2, subjective=2, lifecycle_phase="review_initial", objective_backlog=11
    )
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.FROZEN


def test_score_display_mode_initial_review_banner_when_backlog_drained() -> None:
    """A first run with nothing open may still announce the transition."""
    b = QueueBreakdown(
        queue_total=2, subjective=2, lifecycle_phase="review_initial", objective_backlog=0
    )
    assert score_display_mode(b, 80.0) is ScoreDisplayMode.PHASE_TRANSITION


# ── format_queue_headline ────────────────────────────────────


def test_headline_basic():
    b = QueueBreakdown(queue_total=100)
    headline = format_queue_headline(b)
    assert "100 items" in headline


def test_headline_with_plan_and_skipped():
    b = QueueBreakdown(
        queue_total=1934,
        plan_ordered=292,
        skipped=23,
    )
    headline = format_queue_headline(b)
    assert "1934 items" in headline
    assert "292 planned" in headline
    assert "23 skipped" in headline


def test_headline_with_stale_tracked_items():
    b = QueueBreakdown(
        queue_total=1,
        workflow=1,
        stale_plan_ordered=77,
        skipped=2201,
    )
    headline = format_queue_headline(b)
    assert "1 item" in headline
    assert "77 stale tracked" in headline
    assert "2201 skipped" in headline


def test_headline_omits_zero_segments():
    b = QueueBreakdown(
        queue_total=50,
        plan_ordered=0,
        skipped=0,
        subjective=0,
    )
    headline = format_queue_headline(b)
    assert "planned" not in headline
    assert "skipped" not in headline
    assert "subjective" not in headline


def test_headline_singular_item():
    b = QueueBreakdown(queue_total=1)
    headline = format_queue_headline(b)
    assert "1 item" in headline
    assert "items" not in headline


def test_headline_with_subjective():
    b = QueueBreakdown(
        queue_total=50,
        subjective=5,
    )
    headline = format_queue_headline(b)
    assert "5 subjective" in headline


def test_headline_no_plan_mode():
    """When no plan data, segments are omitted."""
    b = QueueBreakdown(queue_total=200)
    headline = format_queue_headline(b)
    assert "planned" not in headline
    assert "skipped" not in headline


# ── format_queue_block ───────────────────────────────────────


def test_block_no_focus_with_plan():
    b = QueueBreakdown(
        queue_total=100,
        plan_ordered=50,
        skipped=10,
    )
    block = format_queue_block(b)
    texts = [text for text, _style in block]
    joined = "\n".join(texts)
    assert "Queue:" in joined
    assert "amussis plan queue" in joined
    assert "Focus:" not in joined


def test_block_with_focus():
    b = QueueBreakdown(
        queue_total=100,
        plan_ordered=50,
        focus_cluster="smart-t1-review",
        focus_cluster_count=12,
        focus_cluster_total=50,
    )
    block = format_queue_block(b)
    texts = [text for text, _style in block]
    styles = [style for _text, style in block]
    joined = "\n".join(texts)
    assert "Focus:" in joined
    assert "smart-t1-review" in joined
    assert "12/50" in joined
    assert "Unfocus:" in joined
    # Focus banner is cyan
    assert styles[0] == "cyan"


def test_block_simple_mode():
    """No plan — should show 'Start planning' hint."""
    b = QueueBreakdown(
        queue_total=200,
    )
    block = format_queue_block(b)
    texts = [text for text, _style in block]
    joined = "\n".join(texts)
    assert "Start planning" in joined
    assert "amussis plan" in joined


def test_block_with_frozen_score():
    b = QueueBreakdown(
        queue_total=100,
        plan_ordered=50,
    )
    block = format_queue_block(b, frozen_score=74.4)
    texts = [text for text, _style in block]
    joined = "\n".join(texts)
    assert "74.4" in joined
    assert "frozen at plan start" in joined


def test_block_warns_when_plan_contains_stale_tracked_items():
    b = QueueBreakdown(
        queue_total=1,
        workflow=1,
        stale_plan_ordered=12,
    )
    block = format_queue_block(b)
    texts = [text for text, _style in block]
    styles = [style for _text, style in block]
    joined = "\n".join(texts)
    assert "12 plan-tracked items are stale" in joined
    assert "amussis plan queue" in joined
    assert "yellow" in styles


# ── plan_aware_queue_breakdown ───────────────────────────────


def test_plan_aware_queue_breakdown_basic():
    # Items list must match total since collapse is now caller-side.  The
    # ordered ids are real queue members: ``plan_ordered`` counts *live*
    # ordered entries, and stale ones are reported separately.
    mock_items = (
        [{"id": "a", "kind": "issue"}, {"id": "b", "kind": "issue"}]
        + [{"id": f"f{i}", "kind": "issue"} for i in range(47)]
        + [{"id": "s1", "kind": "subjective_dimension"}]
    )
    mock_result = {
        "total": 50,
        "items": mock_items,
    }
    plan = {
        "queue_order": ["a", "b", "c"],
        "skipped": {"c": {"kind": "temporary"}},
    }
    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value=mock_result,
    ), patch(
        "amussis.app.commands.helpers.queue_progress.queue_context",
        return_value=SimpleNamespace(snapshot=SimpleNamespace(phase="execute")),
    ):
        breakdown = plan_aware_queue_breakdown({"issues": {}}, plan=plan)
    assert breakdown.queue_total == 50
    assert breakdown.plan_ordered == 2  # a, b (c is skipped)
    assert breakdown.plan_ordered <= breakdown.queue_total
    assert breakdown.skipped == 1
    assert breakdown.subjective == 1
    assert breakdown.lifecycle_phase == "execute"


def test_plan_aware_queue_breakdown_no_plan():
    mock_items = [{"id": f"f{i}", "kind": "issue"} for i in range(30)]
    mock_result = {
        "total": 30,
        "items": mock_items,
    }
    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value=mock_result,
    ):
        breakdown = plan_aware_queue_breakdown({"issues": {}})
    assert breakdown.queue_total == 30
    assert breakdown.plan_ordered == 0
    assert breakdown.skipped == 0
    assert breakdown.focus_cluster is None


def test_plan_aware_queue_breakdown_uses_context_subjective_target():
    plan = {"queue_order": [], "skipped": {}}
    snapshot = SimpleNamespace(
        phase="scan",
        execution_items=(),
        all_objective_items=(),
        all_initial_review_items=(),
        all_postflight_assessment_items=(),
        all_postflight_review_items=(),
        all_scan_items=(),
        all_postflight_workflow_items=(),
        all_postflight_triage_items=(),
    )
    context = SimpleNamespace(plan=plan, target_strict=85.0, snapshot=snapshot)

    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value={"total": 0, "items": []},
    ) as build_queue:
        plan_aware_queue_breakdown({"issues": {}}, context=context)

    options = build_queue.call_args.kwargs["options"]
    assert options.subjective_threshold == 85.0


def test_plan_aware_queue_breakdown_with_focus():
    mock_result = {
        "total": 10,
        "items": [],
    }
    plan = {
        "queue_order": [],
        "skipped": {},
        "active_cluster": "smart-batch",
        "clusters": {
            "smart-batch": {
                "issue_ids": ["f1", "f2", "f3"],
            },
        },
    }
    state = {
        "issues": {
            "f1": {"status": "open"},
            "f2": {"status": "resolved"},
            "f3": {"status": "open"},
        },
    }
    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value=mock_result,
    ):
        breakdown = plan_aware_queue_breakdown(state, plan=plan)
    assert breakdown.focus_cluster == "smart-batch"
    assert breakdown.focus_cluster_total == 3
    assert breakdown.focus_cluster_count == 2  # f1, f3 open


def test_plan_aware_queue_breakdown_counts_only_live_queue_order_ids():
    mock_result = {
        "total": 1,
        "items": [{"id": "workflow::run-scan", "kind": "workflow_action"}],
    }
    plan = {
        "queue_order": ["stale-issue", "workflow::run-scan"],
        "skipped": {},
    }
    snapshot = SimpleNamespace(
        phase="scan",
        all_objective_items=(),
        all_initial_review_items=(),
        all_postflight_review_items=(),
        all_scan_items=({"id": "workflow::run-scan", "kind": "workflow_action"},),
        all_postflight_workflow_items=(),
        all_postflight_triage_items=(),
    )
    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value=mock_result,
    ), patch(
        "amussis.app.commands.helpers.queue_progress.queue_context",
        return_value=SimpleNamespace(snapshot=snapshot),
    ):
        breakdown = plan_aware_queue_breakdown({"issues": {}}, plan=plan)
    assert breakdown.plan_ordered == 1
    assert breakdown.stale_plan_ordered == 1


def test_plan_aware_queue_breakdown_counts_execution_items_as_live():
    mock_result = {
        "total": 1,
        "items": [{"id": "review::a", "kind": "issue", "detector": "review"}],
    }
    plan = {
        "queue_order": ["review::a"],
        "skipped": {},
    }
    snapshot = SimpleNamespace(
        phase="execute",
        execution_items=({"id": "review::a", "kind": "issue", "detector": "review"},),
        all_objective_items=(),
        all_initial_review_items=(),
        all_postflight_review_items=(),
        all_scan_items=(),
        all_postflight_workflow_items=(),
        all_postflight_triage_items=(),
    )
    with patch(
        "amussis.app.commands.helpers.queue_progress.build_execution_queue",
        return_value=mock_result,
    ), patch(
        "amussis.app.commands.helpers.queue_progress.queue_context",
        return_value=SimpleNamespace(snapshot=snapshot),
    ):
        breakdown = plan_aware_queue_breakdown({"issues": {}}, plan=plan)
    assert breakdown.plan_ordered == 1
    assert breakdown.stale_plan_ordered == 0


def _clustered_state_and_plan(n: int = 25, clusters: int = 5, active: str | None = None):
    """Real queue fixture: *n* open issues grouped into *clusters* meta-clusters."""
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    items = {
        f"unused::src/m{i}.py::X": {
            "id": f"unused::src/m{i}.py::X",
            "status": "open",
            "detector": "unused",
            "file": f"src/m{i}.py",
            "summary": "unused",
        }
        for i in range(n)
    }
    state["work_items"] = dict(items)
    state["issues"] = dict(items)
    ids = sorted(items)
    per = max(1, n // clusters)
    plan = {
        "version": 8,
        "queue_order": ids,
        "skipped": {},
        "clusters": {
            f"c{k}": {"issue_ids": ids[k * per : (k + 1) * per]}
            for k in range(clusters)
        },
    }
    if active:
        plan["active_cluster"] = active
    return state, plan


def test_breakdown_collapsed_clusters_count_in_queue_units():
    """Five clusters over 25 issues is a five-item queue, and five are planned.

    ``Queue: 5 items (25 planned)`` was the bug: the total counted collapsed
    entries while ``planned`` counted raw ``queue_order`` ids.
    """
    state, plan = _clustered_state_and_plan()
    breakdown = plan_aware_queue_breakdown(state, plan=plan)
    assert breakdown.queue_total == 5
    assert breakdown.plan_ordered == 5
    assert breakdown.plan_ordered <= breakdown.queue_total
    assert breakdown.display_total == breakdown.queue_total
    assert breakdown.display_plan_ordered == breakdown.plan_ordered


def test_breakdown_focus_view_shrinks_headline_but_not_gating():
    """A focused cluster shrinks what ``next`` lists, never what gating sees.

    The headline must describe the five items the focused view renders; the
    lifecycle counts must still include the twenty issues outside the cluster,
    otherwise a drained cluster would look like a drained queue.
    """
    state, plan = _clustered_state_and_plan(active="c0")

    focused = plan_aware_queue_breakdown(state, plan=plan, focus="c0")
    assert focused.display_total == 5
    assert focused.display_plan_ordered == 5
    assert focused.queue_total == 25, "gating must still see work outside the cluster"
    assert focused.objective_actionable == 25

    # Gating callers (scan preflight, plan reconcile) pass no focus at all.
    gating = plan_aware_queue_breakdown(state, plan=plan)
    assert gating.queue_total == 25
    assert gating.display_total == 25


def test_breakdown_objective_backlog_counts_open_unskipped_objective_work():
    """``objective_backlog`` is the phase-independent open-objective count.

    It must exclude work the user has attested out (skipped), because a skip
    removes the item from the objective queue -- otherwise resolving or
    skipping the last items could never let the cycle close.
    """
    state, plan = _clustered_state_and_plan()
    assert plan_aware_queue_breakdown(state, plan=plan).objective_backlog == 25

    skipped_all = dict(plan)
    skipped_all["skipped"] = {issue_id: {"reason": "reviewed"} for issue_id in plan["queue_order"]}
    assert plan_aware_queue_breakdown(state, plan=skipped_all).objective_backlog == 0


def test_breakdown_ignores_a_focus_that_names_no_cluster():
    """``active_cluster`` can name a cluster the plan no longer carries.

    Rendering it produced ``Focus: `c0` — 0/0 items remaining``: a claim about
    a cluster that does not exist, on a queue that has nothing to do with it.
    """
    state, plan = _clustered_state_and_plan()
    plan["active_cluster"] = "ghost"

    breakdown = plan_aware_queue_breakdown(state, plan=plan)

    assert breakdown.focus_cluster is None
    assert breakdown.focus_cluster_total == 0
    assert breakdown.focus_cluster_count == 0
    assert breakdown.display_total == breakdown.queue_total


def test_breakdown_keeps_a_focus_whose_members_are_all_resolved():
    """A real cluster with nothing left is still a real focus (0 of N)."""
    state, plan = _clustered_state_and_plan()
    plan["active_cluster"] = "c0"
    for issue in state["work_items"].values():
        issue["status"] = "fixed"

    breakdown = plan_aware_queue_breakdown(state, plan=plan)

    assert breakdown.focus_cluster == "c0"
    assert breakdown.focus_cluster_count == 0
    assert breakdown.focus_cluster_total > 0


def test_plan_ordered_in_queue_counts_cluster_once_when_any_member_ordered():
    """A collapsed cluster is one queue unit, so it counts once when ordered."""
    state, plan = _clustered_state_and_plan()
    ids = plan["queue_order"]
    cluster_item = {
        "id": "c0",
        "kind": "cluster",
        "members": [{"id": ids[0]}, {"id": ids[1]}],
    }
    assert plan_ordered_in_queue([cluster_item], plan) == 1


def test_plan_ordered_in_queue_ignores_skipped_and_absent_ids():
    """Planned is a subset of the queue: skipped or missing ids never count."""
    state, plan = _clustered_state_and_plan()
    ids = plan["queue_order"]
    plan = dict(plan, skipped={ids[0]: {"kind": "temporary"}})
    item = {"id": ids[0], "kind": "issue"}
    assert plan_ordered_in_queue([item], plan) == 0
    assert plan_ordered_in_queue([{"id": "not-in-plan", "kind": "issue"}], plan) == 0
    assert plan_ordered_in_queue([], plan) == 0
    assert plan_ordered_in_queue([item], None) == 0


def test_plan_aware_breakdown_honors_configured_subjective_target():
    """Scan preflight sees no work when all subjective scores clear the target."""
    from amussis.engine._plan.schema import empty_plan

    state = {
        "config": {"target_strict_score": 85},
        "issues": {},
        "dimension_scores": {
            "Init coupling": {
                "score": 91.0,
                "strict": 91.0,
                "failing": 0,
                "tier": 4,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "initialization_coupling",
                        "placeholder": False,
                    },
                },
            },
            "Dep health": {
                "score": 94.0,
                "strict": 94.0,
                "failing": 0,
                "tier": 4,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "dependency_health",
                        "placeholder": False,
                    },
                },
            },
        },
        "subjective_assessments": {
            "initialization_coupling": {
                "score": 91.0,
                "needs_review_refresh": True,
            },
            "dependency_health": {
                "score": 94.0,
                "needs_review_refresh": True,
            },
        },
    }
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 81.2}
    plan["refresh_state"] = {
        "lifecycle_phase": "plan",
        "postflight_scan_completed_at_scan_count": 1,
        "subjective_review_completed_at_scan_count": 1,
    }

    breakdown = plan_aware_queue_breakdown(state, plan=plan)

    assert breakdown.queue_total == 0


# ── print_frozen_score_with_queue_context ────────────────────


def test_frozen_score_prints_score_and_queue(capsys):
    breakdown = QueueBreakdown(queue_total=10)
    print_frozen_score_with_queue_context(breakdown, frozen_strict=74.4)
    output = capsys.readouterr().out
    assert "74.4" in output
    assert "10" in output
    assert "will not update" not in output
    assert "final verified score is measured" in output


def test_frozen_score_with_breakdown(capsys):
    b = QueueBreakdown(queue_total=100, plan_ordered=50)
    print_frozen_score_with_queue_context(b, frozen_strict=80.0)
    output = capsys.readouterr().out
    assert "80.0" in output
    assert "Queue:" in output
    assert "100 items" in output


# ── print_execution_or_reveal ────────────────────────────────


def test_reveal_uses_frozen_path_when_plan_active_and_queue_remaining(capsys):
    plan = {"plan_start_scores": {"strict": 80.0}}
    breakdown = QueueBreakdown(queue_total=3)
    with patch(
        "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
        return_value=breakdown,
    ):
        print_execution_or_reveal({}, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "80.0" in output
    assert "Queue:" in output


def _mock_score_update_module():
    """Create a mock standing in for score_update to avoid circular import."""
    return MagicMock()


def test_reveal_uses_live_path_when_no_plan():
    mock_mod = _mock_score_update_module()
    with patch.dict(
        "sys.modules",
        {"amussis.app.commands.helpers.score_update": mock_mod},
    ):
        prev = MagicMock()
        print_execution_or_reveal({}, prev, None)
        mock_mod.print_score_update.assert_called_once_with({}, prev)


def test_reveal_shows_live_scores_when_only_subjective_remains():
    """When objective items are drained but subjective work remains,
    show live scores + phase-transition banner (not frozen scores)."""
    plan = {"plan_start_scores": {"strict": 75.0}}
    breakdown = QueueBreakdown(queue_total=2, subjective=2, workflow=0)
    mock_mod = _mock_score_update_module()
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            return_value=breakdown,
        ),
        patch.dict(
            "sys.modules",
            {"amussis.app.commands.helpers.score_update": mock_mod},
        ),
    ):
        prev = MagicMock()
        print_execution_or_reveal({}, prev, plan)
        mock_mod.print_score_update.assert_called_once_with({}, prev)


def test_reveal_phase_transition_banner_content(capsys):
    """Phase-transition banner shows plan-start score and remaining item count."""
    plan = {"plan_start_scores": {"strict": 75.0}}
    breakdown = QueueBreakdown(queue_total=3, subjective=2, workflow=1)
    mock_mod = MagicMock()
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            return_value=breakdown,
        ),
        patch.dict(
            "sys.modules",
            {"amussis.app.commands.helpers.score_update": mock_mod},
        ),
    ):
        print_execution_or_reveal({}, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "75.0" in output
    assert "Objective queue complete" in output
    assert "3" in output  # remaining count
    assert "subjective" in output
    assert "workflow" in output


def test_reveal_banner_uses_singular_verb_for_one_item(capsys) -> None:
    """`1 workflow item remain` is a grammar bug in a sentence about counts."""
    plan = {"plan_start_scores": {"strict": 75.0}}
    breakdown = QueueBreakdown(queue_total=1, subjective=0, workflow=1)
    with patch(
        "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
        return_value=breakdown,
    ):
        print_execution_or_reveal({}, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "1 workflow item remains." in output
    assert "remain." not in output.replace("remains.", "")


def test_reveal_hides_completion_banner_while_objective_work_is_open(capsys) -> None:
    """An open objective backlog means the queue has not drained.

    Measured: 11 open objective issues, 2 unassessed subjective dimensions,
    lifecycle phase ``review_initial`` printed "Objective queue complete"
    directly above "open (in-scope): 11".  The reveal now takes the frozen
    path, which names the scan after the queue clears as the final verified
    measurement without claiming the score is pinned meanwhile (a review import
    recomputes strict mid-queue).
    """
    plan = {"plan_start_scores": {"strict": 75.0}}
    breakdown = QueueBreakdown(
        queue_total=2, subjective=2, lifecycle_phase="review_initial", objective_backlog=11
    )
    mock_mod = _mock_score_update_module()
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            return_value=breakdown,
        ),
        patch.dict(
            "sys.modules",
            {"amussis.app.commands.helpers.score_update": mock_mod},
        ),
    ):
        print_execution_or_reveal({}, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "Objective queue complete" not in output
    assert "Score will not update until" not in output
    assert "final verified score is measured" in output
    mock_mod.print_score_update.assert_not_called()


def test_reveal_shows_frozen_when_objective_remains(capsys):
    """When objective items remain, frozen score is still shown."""
    plan = {"plan_start_scores": {"strict": 80.0}}
    breakdown = QueueBreakdown(queue_total=5, subjective=2, workflow=0)
    with patch(
        "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
        return_value=breakdown,
    ):
        print_execution_or_reveal({}, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "80.0" in output
    assert "Queue:" in output
    assert "Objective queue complete" not in output


def test_frozen_reveal_with_live_delta_does_not_claim_score_is_pinned(capsys):
    """A live score that moved since plan start must not sit above "will not update".

    Measured: a review import recomputes strict immediately, so the block shows
    ``Score: strict 82.8/100 (plan start: 97.1, -14.3)`` while the old guidance
    sentence claimed the score would not update until a scan. The guidance now
    names what actually locks in: the final verified measurement at scan time.
    """
    plan = {"plan_start_scores": {"strict": 97.1}}
    breakdown = QueueBreakdown(
        queue_total=2, subjective=2, lifecycle_phase="review_initial", objective_backlog=3
    )
    state = {"last_scan": "2026-01-02", "strict_score": 82.8}
    with patch(
        "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
        return_value=breakdown,
    ):
        print_execution_or_reveal(state, MagicMock(), plan)
    output = capsys.readouterr().out
    assert "Score: strict 82.8/100 (plan start: 97.1, -14.3)" in output
    assert "Score will not update until" not in output
    assert "final verified score is measured" in output

    # Without movement the guidance must still not claim the score is pinned:
    # the not-yet-moved state is exactly the state every cycle starts in, and a
    # review import moves strict while the queue is open (measured: 97.2 -> 82.8
    # with 4 items open in the final loop verification).
    with patch(
        "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
        return_value=breakdown,
    ):
        print_execution_or_reveal(
            {"last_scan": "2026-01-02", "strict_score": 97.1}, MagicMock(), plan
        )
    unchanged = capsys.readouterr().out
    assert "Score will not update until" not in unchanged
    assert "final verified score is measured" in unchanged


def test_reveal_uses_live_path_when_queue_empty():
    plan = {"plan_start_scores": {"strict": 80.0}}
    mock_mod = _mock_score_update_module()
    breakdown = QueueBreakdown(queue_total=0)
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            return_value=breakdown,
        ),
        patch.dict(
            "sys.modules",
            {"amussis.app.commands.helpers.score_update": mock_mod},
        ),
    ):
        prev = MagicMock()
        print_execution_or_reveal({}, prev, plan)
        mock_mod.print_score_update.assert_called_once_with({}, prev)


# ── show_score_with_plan_context ─────────────────────────────


def test_show_score_loads_plan_and_delegates():
    mock_plan = {"plan_start_scores": {"strict": 75.0}}
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.load_plan",
            return_value=mock_plan,
        ),
        patch(
            "amussis.app.commands.helpers.queue_progress.print_execution_or_reveal"
        ) as mock_reveal,
    ):
        prev = MagicMock()
        show_score_with_plan_context({}, prev)
        mock_reveal.assert_called_once_with({}, prev, mock_plan)


def test_show_score_handles_plan_load_failure():
    with (
        patch(
            "amussis.app.commands.helpers.queue_progress.load_plan",
            side_effect=OSError("no plan"),
        ),
        patch(
            "amussis.app.commands.helpers.queue_progress.print_execution_or_reveal"
        ) as mock_reveal,
    ):
        prev = MagicMock()
        show_score_with_plan_context({}, prev)
        mock_reveal.assert_called_once_with({}, prev, None)
