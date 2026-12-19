"""Direct tests for status command flow helpers."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import amussis.app.commands.status.flow as flow_mod
from amussis.app.commands.helpers.queue_progress import QueueBreakdown
from amussis.app.commands.status.render_io import show_tier_progress_table
from amussis.base.config import ConfigView


def test_print_score_section_frozen_mode_uses_frozen_renderer(monkeypatch) -> None:
    frozen_calls: list[tuple[float, float]] = []
    breakdown = QueueBreakdown(queue_total=3, subjective=1)
    monkeypatch.setattr(flow_mod, "get_plan_start_strict", lambda _plan: 80.0)
    monkeypatch.setattr(flow_mod, "plan_aware_queue_breakdown", lambda *_a, **_k: breakdown)
    monkeypatch.setattr(
        flow_mod,
        "print_frozen_score_with_queue_context",
        lambda _breakdown, frozen_strict, live_score, frozen_qualification=None: frozen_calls.append((frozen_strict, live_score)),
    )

    result = flow_mod.print_score_section(
        state={},
        scores=SimpleNamespace(overall=90.0, objective=95.0, strict=85.0, verified=84.0),
        plan={},
        target_strict_score=95.0,
        ctx=SimpleNamespace(),
    )

    assert result is breakdown
    assert result.queue_total == 3
    assert result.subjective == 1
    assert result.objective_actionable == 2
    assert frozen_calls == [(80.0, 85.0)]


def test_print_score_section_phase_transition_renders_live_scores(capsys, monkeypatch) -> None:
    breakdown = QueueBreakdown(queue_total=2, subjective=1, workflow=1)
    monkeypatch.setattr(flow_mod, "get_plan_start_strict", lambda _plan: 80.0)
    monkeypatch.setattr(flow_mod, "plan_aware_queue_breakdown", lambda *_a, **_k: breakdown)
    monkeypatch.setattr(flow_mod, "colorize", lambda text, _style=None: text)

    result = flow_mod.print_score_section(
        state={},
        scores=SimpleNamespace(overall=90.0, objective=95.0, strict=85.0, verified=84.0),
        plan={},
        target_strict_score=95.0,
        ctx=SimpleNamespace(),
    )

    out = capsys.readouterr().out
    assert result == breakdown
    assert "Scores: strict 85/100" in out
    assert "overall 90/100" in out
    assert "objective 95/100" in out
    assert "verified 84/100" in out
    assert "Queue: 2 items" in out
    assert "Objective queue complete (plan-start was 80.0)." in out
    assert "subjective + workflow items remain" in out


def test_render_terminal_status_writes_query_payload_with_empty_plan(monkeypatch) -> None:
    written: list[flow_mod.StatusQueryRequest] = []
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda request: written.append(request))

    flow_mod.render_terminal_status(
        argparse.Namespace(path=".", lang=None),
        state={
            "issues": {},
            "potentials": {},
            "scan_path": ".",
            "scan_root": ".",
            "suppression": {},
            "files_scanned": 0,
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({"review_max_age_days": 7}),
        stats={"by_tier": {}},
        dim_scores={},
        scorecard_dims=[],
        subjective_measures=[],
        suppression={},
    )

    assert len(written) == 1
    payload = written[0]
    assert payload.plan is None
    assert payload.state["scan_path"] == "."
    assert payload.stats["by_tier"] == {}
    assert payload.by_tier == {}
    assert payload.dim_scores == {}
    assert payload.scorecard_dims == []
    assert payload.subjective_measures == []

def test_render_terminal_status_never_prints_placeholder_scores_on_plan_reconstruction(
    capsys, monkeypatch
) -> None:
    """A plan_reconstruction state has issues but no scan -- its score fields are
    the ``empty_state()`` placeholder zeros, and rendering them as
    ``overall 0.0/100`` claims a measurement nobody made. The header must
    report scores as unavailable, matching the metrics line beneath it."""
    state = {
        "issues": {},
        "potentials": {},
        "scan_path": ".",
        "scan_root": ".",
        "suppression": {},
        "files_scanned": 0,
        "scan_count": 0,
        "overall_score": 0,
        "objective_score": 0,
        "strict_score": 0,
        "verified_strict_score": 0,
        "scan_metadata": {
            "source": "plan_reconstruction",
            "reconstructed_issue_count": 3,
        },
    }
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda request: None)
    monkeypatch.setattr(flow_mod, "colorize", lambda text, _style=None: text)

    flow_mod.render_terminal_status(
        argparse.Namespace(path=".", lang=None),
        state=state,
        config=ConfigView.from_mapping({}),
        stats={"by_tier": {}},
        dim_scores={},
        scorecard_dims=[],
        subjective_measures=[],
        suppression={},
    )

    out = capsys.readouterr().out
    assert "Scores unavailable" in out
    assert "0.0/100" not in out

def test_tier_progress_table_renders_na_for_unmeasured_tiers(capsys) -> None:
    """A tier absent from ``by_tier`` was never measured -- it is not 100%.

    The fallback row read ``by_tier.get(str(tier), {})``, whose zero total fell
    through to ``100%`` and a full green bar: an ambiguous-empty state
    (``{"dimension_scores": {}, "stats": {}}``) printed four perfect tiers while
    the same screen said the score was unavailable and ``--json`` wrote
    ``score_breakdown: null``.
    """
    show_tier_progress_table(
        {
            "2": {
                "open": 1,
                "fixed": 3,
                "auto_resolved": 0,
                "false_positive": 0,
                "wontfix": 0,
            }
        }
    )

    out = capsys.readouterr().out
    assert "100%" not in out
    unmeasured = next(line for line in out.splitlines() if line.startswith("Tier 1"))
    measured = next(line for line in out.splitlines() if line.startswith("Tier 2"))
    assert unmeasured.count("n/a") == 4
    assert "█" not in unmeasured
    assert "75.0%" in measured
    assert "3" in measured.split("75.0%")[1]

def test_render_terminal_status_tail_carries_triage_state_line(
    monkeypatch, capsys
) -> None:
    """Status tail must name pending triage instead of a bare Next command."""
    from amussis.engine._plan.schema import empty_plan

    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    issues = {
        "obj::1": {
            "id": "obj::1",
            "status": "open",
            "detector": "complexity",
            "summary": "Objective work still open",
            "tier": 1,
            "file": "src/a.py",
        },
        "review::old": {
            "id": "review::old",
            "status": "open",
            "detector": "review",
            "summary": "Previously triaged review issue",
            "tier": 1,
            "file": "src/b.py",
            "detail": {"dimension": "naming"},
        },
        "review::new": {
            "id": "review::new",
            "status": "open",
            "detector": "review",
            "summary": "New review issue",
            "tier": 1,
            "file": "src/c.py",
            "detail": {"dimension": "naming"},
        },
    }
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: plan)
    monkeypatch.setattr(flow_mod, "write_status_query", lambda request: None)

    flow_mod.render_terminal_status(
        argparse.Namespace(path=".", lang=None),
        state={
            "issues": issues,
            "work_items": dict(issues),
            "potentials": {},
            "scan_path": ".",
            "scan_root": ".",
            "dimension_scores": {},
            "suppression": {},
            "files_scanned": 0,
            "scan_count": 5,
            "last_scan": "2026-01-01T00:00:00Z",
        },
        config=ConfigView.from_mapping({}),
        stats={"by_tier": {}},
        dim_scores={},
        scorecard_dims={},
        subjective_measures=[],
        suppression={},
    )

    out = capsys.readouterr().out
    assert (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage" in out
    )
