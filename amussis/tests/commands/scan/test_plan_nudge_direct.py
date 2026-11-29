"""The post-scan frozen-score nudge must count what it claims to count.

``score_display_mode`` can return FROZEN on the phase-independent objective
backlog, in phases where ``QueueBreakdown.objective_actionable`` is zero by
design.  The nudge read that field, so a workflow-phase cycle with three open
objective issues printed

    Workflow: 0 queue items. Score is frozen until the queue is clear

-- a self-contradicting sentence.  The count now comes from the same fact that
froze the score.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from amussis.app.commands.helpers.queue_progress import QueueBreakdown
from amussis.app.commands.scan import plan_nudge

_PLAN = {"plan_start_scores": {"strict": 75.0}}


def _run(monkeypatch: pytest.MonkeyPatch, breakdown: QueueBreakdown, capsys) -> str:
    monkeypatch.setattr(plan_nudge, "load_plan", lambda: dict(_PLAN))
    monkeypatch.setattr(
        plan_nudge, "plan_aware_queue_breakdown", lambda state, plan: breakdown
    )
    plan_nudge.print_plan_workflow_nudge({})
    return capsys.readouterr().out


def test_frozen_workflow_phase_reports_the_objective_backlog(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """FROZEN here comes from the backlog, so the backlog is the count."""
    breakdown = QueueBreakdown(
        queue_total=1, workflow=1, objective_backlog=3, lifecycle_phase="workflow"
    )
    assert breakdown.objective_actionable == 0, "fixture must exercise the zeroed field"

    out = _run(monkeypatch, breakdown, capsys)

    assert "Workflow: 3 objective items remaining." in out
    assert "0 queue items" not in out


def test_frozen_nudge_uses_the_singular_for_one_item(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    breakdown = QueueBreakdown(queue_total=1, workflow=1, objective_backlog=1)

    out = _run(monkeypatch, breakdown, capsys)

    assert "Workflow: 1 objective item remaining." in out


def test_no_nudge_when_the_objective_queue_is_drained(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A phase transition is not a frozen score; the nudge stays silent."""
    breakdown = QueueBreakdown(
        queue_total=1, workflow=1, objective_backlog=0, lifecycle_phase="workflow"
    )

    assert _run(monkeypatch, breakdown, capsys) == ""


def test_frozen_execute_phase_with_nothing_objective_left_omits_the_count(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """``execute`` freezes unconditionally; it must not then report zero work."""
    breakdown = QueueBreakdown(
        queue_total=1, subjective=1, objective_backlog=0, lifecycle_phase="execute"
    )

    out = _run(monkeypatch, breakdown, capsys)

    assert "Score is frozen until the objective queue is clear" in out
    assert "0 objective" not in out


def test_no_nudge_without_a_plan_cycle(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(plan_nudge, "load_plan", lambda: {})
    plan_nudge.print_plan_workflow_nudge({})

    assert capsys.readouterr().out == ""
