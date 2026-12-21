"""Display contracts for the combined post-scan report."""

from __future__ import annotations

import amussis.app.commands.scan.reporting.agent_context as agent_context
import amussis.app.commands.scan.reporting.summary as summary


def _measured_state() -> dict:
    return {
        "stats": {"open": 0, "total": 0, "wontfix": 0},
        "scan_count": 5,
        "last_scan": "2026-12-21T00:00:00+00:00",
        "scan_metadata": {"source": "scan"},
        "overall_score": 84.3,
        "objective_score": 83.4,
        "strict_score": 84.2,
        "verified_strict_score": 82.6,
        "work_items": {},
        "issues": {},
        "dimension_scores": {},
        "potentials": {},
    }


def test_stats_summary_labels_the_lenient_strict_delta(capsys) -> None:
    agent_context._print_stats_summary(
        {"stats": {"total": 1, "open": 0, "fixed": 1, "wontfix": 0}},
        {"ignored": 0, "ignore_patterns": 3},
        overall_score=84.3,
        strict_score=84.2,
    )

    out = capsys.readouterr().out
    assert "Ignored: 0 (by 3 patterns) | Strict vs lenient: 0.1 pts" in out
    assert "Strict gap:" not in out


def test_scan_score_summary_and_target_use_the_same_precision(capsys) -> None:
    summary.show_score_delta(
        _measured_state(),
        None,
        None,
        None,
        None,
        target_strict=95.0,
    )

    out = capsys.readouterr().out
    assert "Scores: strict 84.2/100" in out
    assert "overall 84.3/100" in out
    assert "objective 83.4/100" in out
    assert "verified 82.6/100" in out
    assert "Strict 84.2 (target: 95.0)" in out
    assert "Scores: strict 84/100" not in out


def test_agent_score_lines_use_the_same_precision(capsys) -> None:
    agent_context._print_score_lines(
        overall_score=99.96,
        objective_score=100.0,
        strict_score=99.96,
        verified_strict_score=99.95,
        state={},
    )

    out = capsys.readouterr().out
    assert "Strict score:    99.9/100" in out
    assert "Overall score:   99.9/100" in out
    assert "Objective score: 100.0/100" in out
    assert "Verified score:  99.9/100" in out
    assert "Strict score:    99/100" not in out


