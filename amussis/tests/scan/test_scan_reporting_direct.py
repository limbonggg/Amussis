"""Direct tests for scan reporting presentation helpers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import amussis.app.commands.scan.reporting.agent_context as scan_reporting_llm_mod
import amussis.app.output.dimensions as scan_reporting_dimensions_mod
import amussis.app.commands.scan.reporting.integrity_report as integrity_report_mod
import amussis.app.commands.scan.reporting.summary as scan_reporting_summary_mod
import amussis.state as state_mod

_BLIND_PACKET_POINTER = (
    "Use a blind, isolated reviewer on the packet `amussis review --prepare`"
    " prints (`Blind packet: <path>`) to avoid score anchoring."
)


def test_both_scan_integrity_notices_point_at_the_published_blind_packet(
    monkeypatch, capsys
):
    """Neither scan notice names a file; both carry the same pointer sentence."""
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=89.0,
            objective=92.0,
            strict=89.0,
            verified=88.0,
        ),
    )
    monkeypatch.setattr(state_mod, "path_scoped_issues", lambda *_a, **_k: {})

    scan_reporting_summary_mod.show_score_delta(
        state={
            "stats": {"open": 2, "total": 10, "wontfix": 0},
            "subjective_integrity": {
                "status": "penalized",
                "target_score": 95.0,
                "matched_count": 2,
            },
        },
        prev_overall=90.0,
        prev_objective=92.0,
        prev_strict=90.0,
        prev_verified=89.0,
    )
    score_delta_out = capsys.readouterr().out

    scan_reporting_dimensions_mod.show_subjective_paths_section(
        {
            "issues": {},
            "scan_path": ".",
            "strict_score": 94.0,
            "subjective_integrity": {
                "status": "penalized",
                "target_score": 95.0,
                "matched_count": 2,
                "matched_dimensions": ["naming_quality", "logic_clarity"],
                "reset_dimensions": ["naming_quality", "logic_clarity"],
            },
        },
        {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
            "Logic clarity": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
        },
    )
    paths_out = capsys.readouterr().out

    for out in (score_delta_out, paths_out):
        assert _BLIND_PACKET_POINTER in out
        assert "Blind packet:" in out
        assert "review_packet_blind" not in out


def test_show_diff_summary_prints_changes_and_suspects(capsys):
    scan_reporting_summary_mod.show_diff_summary(
        {
            "new": 2,
            "auto_resolved": 1,
            "reopened": 3,
            "suspect_detectors": ["unused", "smells"],
        }
    )
    out = capsys.readouterr().out
    assert "+2 new" in out
    assert "-1 resolved" in out
    assert "3 reopened" in out
    assert "Skipped auto-resolve for: unused, smells" in out
    assert "scan --force-resolve" in out
    assert "does not bypass" in out
    assert "stays OPEN" in out
    assert "retires the finding" not in out


def test_show_score_delta_handles_unavailable_scores(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=None,
            objective=None,
            strict=None,
            verified=None,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={"stats": {"open": 1, "total": 2}},
        prev_overall=80.0,
        prev_objective=80.0,
        prev_strict=80.0,
        prev_verified=80.0,
    )
    assert "Scores unavailable" in capsys.readouterr().out


def test_show_score_delta_prints_scores_and_wontfix_gap(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=90.0,
            objective=88.0,
            strict=80.0,
            verified=79.0,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={"stats": {"open": 4, "total": 10, "wontfix": 12}},
        prev_overall=85.0,
        prev_objective=85.0,
        prev_strict=79.0,
        prev_verified=78.0,
    )
    out = capsys.readouterr().out
    assert "overall 90.0/100" in out
    assert "objective 88.0/100" in out
    assert "strict 80.0/100" in out
    assert "verified 79.0/100" in out
    assert "gap between overall and strict" in out


def test_show_score_delta_renders_blocker_warning_beside_target(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=90.0,
            objective=88.0,
            strict=90.0,
            verified=89.0,
        ),
    )
    state = {
        "stats": {"open": 1, "total": 5, "wontfix": 0},
        "scan_count": 5,
        "work_items": {
            "security::a.py::sqli": {
                "status": "open",
                "detector": "security",
                "tier": 2,
                "file": "a.py",
            },
        },
    }

    scan_reporting_summary_mod.show_score_delta(
        state,
        prev_overall=89.0,
        prev_objective=87.0,
        prev_strict=89.0,
        prev_verified=88.0,
        target_strict=85.0,
    )

    out = capsys.readouterr().out
    assert "1 blocker still open" in out
    assert "Strict target: 85.0/100" in out
    assert "above target" not in out
    assert "on target" not in out


def test_show_score_delta_without_blockers_keeps_the_nudge(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=90.0,
            objective=88.0,
            strict=90.0,
            verified=89.0,
        ),
    )
    state = {
        "stats": {"open": 1, "total": 5, "wontfix": 0},
        "scan_count": 5,
        "work_items": {
            "smells::a.py::style": {
                "status": "open",
                "detector": "smells",
                "tier": 3,
                "file": "a.py",
            },
        },
    }

    scan_reporting_summary_mod.show_score_delta(
        state,
        prev_overall=89.0,
        prev_objective=87.0,
        prev_strict=89.0,
        prev_verified=88.0,
        target_strict=85.0,
    )

    out = capsys.readouterr().out
    assert "Strict 90.0 — target 85.0 reached!" in out
    assert "blocker" not in out


def test_show_score_delta_prints_legend_on_first_scan(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=90.0,
            objective=88.0,
            strict=85.0,
            verified=84.0,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={"stats": {"open": 2, "total": 5, "wontfix": 0}, "scan_count": 1},
        prev_overall=None,
        prev_objective=None,
        prev_strict=None,
        prev_verified=None,
    )
    out = capsys.readouterr().out
    assert "Score guide:" in out
    assert "your north star" in out
    assert "25% mechanical + 75% subjective" in out


def test_show_score_delta_hides_legend_on_subsequent_scans(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=95.0,
            objective=94.0,
            strict=93.0,
            verified=92.0,
        ),
    )
    monkeypatch.setattr(scan_reporting_summary_mod, "is_agent_environment", lambda: False)

    scan_reporting_summary_mod.show_score_delta(
        state={"stats": {"open": 1, "total": 5, "wontfix": 0}, "scan_count": 5},
        prev_overall=94.0,
        prev_objective=93.0,
        prev_strict=92.0,
        prev_verified=91.0,
    )
    out = capsys.readouterr().out
    assert "Score guide:" not in out


def test_show_score_delta_shows_legend_in_agent_environment(monkeypatch, capsys):
    """Agent environments always see the score legend, even on subsequent scans."""
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=95.0,
            objective=94.0,
            strict=93.0,
            verified=92.0,
        ),
    )
    monkeypatch.setattr(scan_reporting_summary_mod, "is_agent_environment", lambda: True)

    scan_reporting_summary_mod.show_score_delta(
        state={"stats": {"open": 1, "total": 5, "wontfix": 0}, "scan_count": 5},
        prev_overall=94.0,
        prev_objective=93.0,
        prev_strict=92.0,
        prev_verified=91.0,
    )
    out = capsys.readouterr().out
    assert "Score guide:" in out
    assert "your north star" in out


def test_show_score_delta_prints_scores_without_open_breakdown(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=95.0,
            objective=95.0,
            strict=94.0,
            verified=93.0,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={
            "scan_path": "src",
            "stats": {"open": 1, "total": 1, "wontfix": 0},
            "issues": {
                "a": {"status": "open", "file": "src/a.py"},
                "b": {"status": "open", "file": "scripts/b.py"},
            },
        },
        prev_overall=90.0,
        prev_objective=90.0,
        prev_strict=90.0,
        prev_verified=90.0,
    )
    out = capsys.readouterr().out
    assert "overall 95.0/100" in out
    assert "open (in-scope)" not in out


def test_show_score_delta_surfaces_subjective_integrity_penalty(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=89.0,
            objective=92.0,
            strict=89.0,
            verified=88.0,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={
            "stats": {"open": 2, "total": 10, "wontfix": 0},
            "subjective_integrity": {
                "status": "penalized",
                "target_score": 95.0,
                "matched_count": 2,
            },
        },
        prev_overall=90.0,
        prev_objective=92.0,
        prev_strict=90.0,
        prev_verified=89.0,
    )
    out = capsys.readouterr().out
    assert "Subjective integrity" in out
    assert "reset to 0.0" in out


def test_show_score_delta_escalates_repeated_subjective_integrity_penalty(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        scan_reporting_summary_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=89.0,
            objective=92.0,
            strict=89.0,
            verified=88.0,
        ),
    )

    scan_reporting_summary_mod.show_score_delta(
        state={
            "stats": {"open": 2, "total": 10, "wontfix": 0},
            "scan_history": [
                {"subjective_integrity": {"status": "penalized"}},
                {"subjective_integrity": {"status": "penalized"}},
            ],
            "subjective_integrity": {
                "status": "penalized",
                "target_score": 95.0,
                "matched_count": 2,
            },
        },
        prev_overall=90.0,
        prev_objective=92.0,
        prev_strict=90.0,
        prev_verified=89.0,
    )
    out = capsys.readouterr().out
    assert "Repeated penalty across scans" in out
    assert _BLIND_PACKET_POINTER in out
    assert "review_packet_blind" not in out


def test_show_post_scan_analysis_surfaces_warnings_and_headline(monkeypatch, capsys):
    import amussis.intelligence.narrative.core as narrative_mod

    monkeypatch.setattr(
        narrative_mod,
        "compute_narrative",
        lambda *_args, **_kwargs: {
            "headline": "Tighten structural debt first",
            "strategy": {
                "hint": "Parallelize auto-fixers and resolve highest tier issues first",
                "can_parallelize": True,
            },
            "actions": [
                {
                    "command": "amussis next",
                    "description": "Fix highest priority issue",
                }
            ],
        },
    )

    warnings, narrative = integrity_report_mod.show_post_scan_analysis(
        diff={
            "new": 12,
            "auto_resolved": 1,
            "reopened": 6,
            "chronic_reopeners": ["x", "y"],
        },
        state={"issues": {}, "scan_path": ".", "review_cache": {"files": {}}, "scan_count": 2},
        lang=SimpleNamespace(name="python"),
    )
    out = capsys.readouterr().out
    assert any("reopened" in warning for warning in warnings)
    assert any("cascading" in warning.lower() for warning in warnings)
    assert any("chronic reopener" in warning.lower() for warning in warnings)
    assert "AGENT PLAN" not in out
    assert "Tighten structural debt first" in out
    assert "amussis next" in out
    assert "amussis status" in out
    assert narrative["headline"] == "Tighten structural debt first"


def test_show_post_scan_analysis_no_committee_sections(
    monkeypatch, capsys
):
    import amussis.intelligence.narrative.core as narrative_mod

    monkeypatch.setattr(
        narrative_mod,
        "compute_narrative",
        lambda *_args, **_kwargs: {"headline": None, "strategy": {}, "actions": []},
    )

    integrity_report_mod.show_post_scan_analysis(
        diff={"new": 0, "auto_resolved": 0, "reopened": 0, "chronic_reopeners": []},
        state={"issues": {}, "scan_path": ".", "review_cache": {"files": {}}},
        lang=SimpleNamespace(name="python"),
    )
    out = capsys.readouterr().out
    assert "AGENT PLAN" not in out
    assert "Subjective integrity:" not in out
    assert "Subjective coverage:" not in out
    assert "Review:" not in out
    assert "complex files have never been reviewed" not in out
    assert "amussis next" in out
    assert "amussis status" in out


def test_show_post_scan_analysis_warns_when_scan_coverage_reduced(monkeypatch, capsys):
    import amussis.intelligence.narrative.core as narrative_mod
    import amussis.state as state_mod

    monkeypatch.setattr(
        narrative_mod,
        "compute_narrative",
        lambda *_args, **_kwargs: {"headline": None, "strategy": {}, "actions": []},
    )
    monkeypatch.setattr(
        state_mod,
        "path_scoped_issues",
        lambda *_args, **_kwargs: {},
    )

    warnings, _ = integrity_report_mod.show_post_scan_analysis(
        diff={"new": 0, "auto_resolved": 0, "reopened": 0, "chronic_reopeners": []},
        state={
            "issues": {},
            "scan_path": ".",
            "scan_coverage": {
                "python": {
                    "detectors": {
                        "security": {
                            "status": "reduced",
                            "confidence": 0.6,
                            "summary": "bandit missing",
                            "impact": "Python-specific security checks were skipped.",
                            "remediation": "Install Bandit: pip install bandit",
                        }
                    }
                }
            },
        },
        lang=SimpleNamespace(name="python"),
    )

    out = capsys.readouterr().out
    assert any("Coverage reduced (security)" in warning for warning in warnings)
    assert "Coverage reduced (security)" in out
    assert "Repercussion:" in out
    assert "Install Bandit" in out


def test_show_score_integrity_surfaces_wontfix_and_ignored(monkeypatch, capsys):
    monkeypatch.setattr(
        integrity_report_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=92.0,
            objective=None,
            strict=70.0,
            verified=None,
        ),
    )

    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 10,
                "wontfix": 30,
                "fixed": 4,
                "auto_resolved": 3,
                "false_positive": 1,
            },
            "dimension_scores": {
                "File health": {"score": 95.0, "strict": 60.0},
                "Code quality": {"score": 90.0, "strict": 80.0},
            },
        },
        diff={"ignored": 120, "ignore_patterns": 7},
    )
    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert "wontfix" in out
    assert "Biggest gaps:" in out
    assert "suppressed 120 issues" in out
    assert "still count" not in out
    assert "excluded from scoring" in out.lower()


def test_show_score_integrity_surfaces_synthesized_denominators(capsys):
    """``scoring_integrity`` is written by scoring; this is its reader."""
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 0,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "scoring_integrity": {
                "degraded": True,
                "unscored_detectors": {"mystery_detector": 3},
                "reason": "detector reported findings without a scan denominator",
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert "reported findings without a scan denominator" in out
    assert "mystery_detector" in out
    assert "lower bound" in out


def test_show_score_integrity_renders_stored_kept_denominator_reason(capsys):
    """A kept incomplete denominator is not a fresh synthesis.

    Scoring records *why* each unscored detector was degraded; a
    kept-incomplete or migrated denominator must render that stored
    reason verbatim instead of claiming no denominator existed, and
    must not advise a synthesized denominator that was never used.
    """
    reason = (
        "detector reported findings with only an incomplete "
        "scoped denominator"
    )
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 1,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "scoring_integrity": {
                "degraded": True,
                "unscored_detectors": {"dupes": 10},
                "reason": reason,
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert reason in out
    assert "dupes" in out
    assert "without a scan denominator" not in out
    assert "synthesized denominator" not in out
    assert "lower bound" not in out


def test_show_score_integrity_mixed_reason_prints_both_advice_lines(capsys):
    reason = (
        "detector reported findings without a scan denominator; "
        "detector reported findings with only an incomplete scoped denominator"
    )
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 1,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "scoring_integrity": {
                "degraded": True,
                "unscored_detectors": {"mystery": 3, "dupes": 10},
                "reason": reason,
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    out = capsys.readouterr().out
    assert reason in out
    assert "synthesized denominator" in out
    assert "recorded denominator is kept as-is" in out


def test_show_score_integrity_silent_when_scoring_is_clean(capsys):
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 0,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "scoring_integrity": {
                "degraded": False,
                "unscored_detectors": {},
                "reason": "",
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    assert capsys.readouterr().out == ""


def test_show_score_integrity_surfaces_reduced_score_confidence(capsys):
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 0,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "score_confidence": {
                "status": "reduced",
                "confidence": 0.6,
                "dimensions": ["Security"],
                "detectors": [
                    {
                        "summary": "bandit is not installed",
                        "remediation": "Install Bandit: pip install bandit",
                    }
                ],
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert "Score confidence reduced to 60%" in out
    assert "bandit is not installed" in out


def test_show_score_integrity_names_reduced_detector_and_weight_share(capsys):
    """The scan text names the reduced detector and its share, not just %."""
    from amussis.engine._scoring.policy.core import DIMENSIONS

    detectors = {
        "structural": {"status": "full", "confidence": 1.0},
        "security": {"status": "full", "confidence": 1.0},
        "dupes": {"status": "full", "confidence": 1.0},
        "boilerplate_duplication": {"status": "full", "confidence": 1.0},
        "cycles": {
            "status": "reduced",
            "confidence": 0.4,
            "summary": "clippy unavailable",
            "remediation": "Install Clippy",
        },
    }
    code_quality = next(d for d in DIMENSIONS if d.name == "Code quality")
    for detector in code_quality.detectors:
        detectors[detector] = {"status": "full", "confidence": 1.0}

    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 0,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "scan_coverage": {"python": {"detectors": detectors}},
            "score_confidence": {
                "status": "reduced",
                "confidence": 0.9,
                "dimensions": ["Security"],
                "detectors": [
                    {
                        "detector": "cycles",
                        "status": "reduced",
                        "confidence": 0.4,
                        "weight": 0.5,
                        "weight_share": 0.1,
                        "summary": "clippy unavailable",
                        "remediation": "Install Clippy",
                    }
                ],
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )
    out = capsys.readouterr().out
    assert "Score confidence reduced to 90%" in out
    assert "cycles" in out
    # One Security detector (0.5 of a 1.0 dimension) against 5.0 total
    # configured weight: 10.0% of measured weight.
    assert "10.0% of measured weight" in out
    assert "clippy unavailable" in out


def test_show_score_integrity_uses_persisted_weight_share(capsys):
    integrity_report_mod.show_score_integrity(
        state={
            "stats": {
                "open": 0,
                "wontfix": 0,
                "fixed": 0,
                "auto_resolved": 0,
                "false_positive": 0,
            },
            "score_confidence": {
                "status": "reduced",
                "confidence": 0.88,
                "dimensions": ["Duplication"],
                "detectors": [
                    {
                        "detector": "boilerplate_duplication",
                        "status": "reduced",
                        "confidence": 0.0,
                        "weight": 0.5,
                        "weight_share": 0.125,
                        "summary": "jscpd unavailable",
                        "remediation": "Install jscpd",
                    }
                ],
            },
        },
        diff={"ignored": 0, "ignore_patterns": 0},
    )

    out = capsys.readouterr().out
    assert "Score confidence reduced to 88%" in out
    assert "boilerplate_duplication" in out
    assert "12.5% of measured weight" in out


def test_print_llm_summary_respects_env_and_includes_dimension_table(
    monkeypatch,
    capsys,
    tmp_path,
):
    import amussis.base.registry as registry_mod
    import amussis.engine._scoring.policy.core as scoring_policy_mod
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    monkeypatch.delenv("CLAUDE_CODE", raising=False)
    monkeypatch.setattr(
        scan_reporting_llm_mod,
        "measured_score_snapshot",
        lambda _state: state_mod.ScoreSnapshot(
            overall=91.0,
            objective=90.0,
            strict=88.0,
            verified=87.0,
        ),
    )
    monkeypatch.setattr(
        scoring_policy_mod,
        "DIMENSIONS",
        [
            SimpleNamespace(name="File health"),
            SimpleNamespace(name="Code quality"),
        ],
    )
    monkeypatch.setattr(
        registry_mod, "dimension_action_type", lambda _name, *, state=None: "autofix"
    )

    badge_path = Path(tmp_path / "badge.png")
    badge_path.write_bytes(b"x")
    state = {
        "dimension_scores": {
            "File health": {
                "score": 80.0,
                "strict": 70.0,
                "failing": 2,
                "checks": 1,
                "tier": 1,
            },
            "Naming quality": {
                "score": 75.0,
                "strict": 65.0,
                "failing": 1,
                "checks": 1,
                "tier": 4,
            },
        },
        "stats": {"total": 10, "open": 4, "fixed": 3, "wontfix": 2},
    }

    scan_reporting_llm_mod.print_llm_summary(
        state=state,
        badge_path=badge_path,
        narrative={
            "headline": "Keep reducing high-tier issues",
            "strategy": {"hint": "Use fixers before manual cleanup"},
            "actions": [
                {"command": "amussis next", "description": "Resolve top issue"}
            ],
        },
        diff={"ignored": 4, "ignore_patterns": 2},
    )
    out = capsys.readouterr().out
    assert "INSTRUCTIONS FOR AGENTS" in out
    assert "Lifecycle: scan → review → workflow → triage (`amussis plan triage`) → execute via `amussis next`" in out
    assert "Strict score:    88.0/100" in out
    assert "Overall score:   91.0/100" in out
    assert "Objective score: 90.0/100" in out
    assert "Verified score:  87.0/100" in out
    assert "| Dimension | Health | Strict | Issues | Tier | Action |" in out
    assert "| **Subjective Dimensions** |" in out
    assert "Ignored: 4 (by 2 patterns)" in out
    # The served canonical re-review head outranks the narrative action.
    assert "Top action: `amussis next` — Naming quality — re-review recommended" in out
    assert "A scorecard image was saved to" in out
    assert "Score guide:" in out
    assert "your north star" in out


def test_show_scorecard_dimensions_and_dimension_hints(monkeypatch, capsys):
    import amussis.engine._scoring.policy.core as scoring_policy_mod
    import amussis.state as state_mod

    monkeypatch.setattr(
        scan_reporting_dimensions_mod,
        "scorecard_dimension_rows",
        lambda _state, **_kwargs: [
            (
                "File health",
                {
                    "score": 92.0,
                    "strict": 90.0,
                    "checks": 100,
                    "failing": 10,
                    "detectors": {},
                },
            ),
            (
                "Naming quality",
                {
                    "score": 88.0,
                    "strict": 85.0,
                    "checks": 10,
                    "failing": 3,
                    "detectors": {"subjective_assessment": {}},
                },
            ),
        ],
    )
    scan_reporting_dimensions_mod.show_scorecard_subjective_measures({})
    progress_out = capsys.readouterr().out
    assert (
        "Scorecard dimensions (matches scorecard.png)" in progress_out
        or "Subjective measures (matches scorecard.png)" in progress_out
    )
    assert "Naming quality" in progress_out
    if "Scorecard dimensions (matches scorecard.png)" in progress_out:
        assert "File health" in progress_out

    monkeypatch.setattr(
        scoring_policy_mod,
        "DIMENSIONS",
        [SimpleNamespace(name="File health"), SimpleNamespace(name="Code quality")],
    )
    scan_reporting_dimensions_mod.show_dimension_deltas(
        prev={
            "File health": {"score": 60.0, "strict": 55.0},
            "Code quality": {"score": 80.0, "strict": 75.0},
        },
        current={
            "File health": {"score": 65.0, "strict": 58.0},
            "Code quality": {"score": 75.0, "strict": 70.0},
        },
    )
    delta_out = capsys.readouterr().out
    assert "Moved:" in delta_out
    assert "File health" in delta_out
    assert "Code quality" in delta_out

    scan_reporting_dimensions_mod.show_low_dimension_hints(
        {
            "File health": {"score": 52.0, "strict": 40.0},
            "Naming quality": {"score": 55.0, "strict": 45.0},
        }
    )
    hint_out = capsys.readouterr().out
    assert "Needs attention:" in hint_out
    assert "run `amussis show structural`" in hint_out
    assert "run `amussis review --prepare`" in hint_out

    monkeypatch.setattr(
        state_mod,
        "path_scoped_issues",
        lambda *_args, **_kwargs: {
            "sr1": {
                "detector": "subjective_review",
                "status": "open",
                "detail": {"reason": "changed"},
            },
            "sr2": {
                "detector": "subjective_review",
                "status": "open",
                "detail": {"reason": "unreviewed"},
            },
        },
    )
    monkeypatch.setattr(
        scan_reporting_dimensions_mod,
        "scorecard_dimension_rows",
        lambda _state, **_kwargs: [
            (
                "High Level Elegance",
                {
                    "score": 78.0,
                    "strict": 78.0,
                    "failing": 0,
                    "checks": 10,
                    "detectors": {"subjective_assessment": {}},
                },
            ),
            (
                "Mid Level Elegance",
                {
                    "score": 72.0,
                    "strict": 72.0,
                    "failing": 0,
                    "checks": 10,
                    "detectors": {"subjective_assessment": {}},
                },
            ),
        ],
    )
    scan_reporting_dimensions_mod.show_subjective_paths_section(
        {
            "issues": {
                "sr1": {
                    "detector": "subjective_review",
                    "status": "open",
                    "detail": {"reason": "changed"},
                },
                "sr2": {
                    "detector": "subjective_review",
                    "status": "open",
                    "detail": {"reason": "unreviewed"},
                },
            },
            "scan_path": ".",
            "strict_score": 90.0,
        },
        {
            "High Level Elegance": {
                "score": 78.0,
                "strict": 78.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
            "Mid Level Elegance": {
                "score": 72.0,
                "strict": 72.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
        },
    )
    subjective_out = capsys.readouterr().out
    assert "Subjective:" in subjective_out
    assert "2 below target (85%)" in subjective_out
    assert "2 assessment requests need review" in subjective_out
    assert "show subjective" in subjective_out

    scan_reporting_dimensions_mod.show_subjective_paths_section(
        {"issues": {}, "scan_path": ".", "strict_score": 96.0},
        {
            "High Level Elegance": {
                "score": 96.0,
                "strict": 96.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
        },
        threshold=97.0,
    )
    subjective_custom_target = capsys.readouterr().out
    assert "Subjective:" in subjective_custom_target
    assert "below target (97%)" in subjective_custom_target
    assert "show subjective" in subjective_custom_target


def test_show_scorecard_dimensions_uses_scorecard_rows(monkeypatch, capsys):
    monkeypatch.setattr(
        scan_reporting_dimensions_mod,
        "scorecard_dimension_rows",
        lambda _state, **_kwargs: [
            ("File health", {"score": 90.0, "strict": 88.0, "detectors": {}}),
            (
                "Naming quality",
                {
                    "score": 96.0,
                    "strict": 94.0,
                    "detectors": {"subjective_assessment": {}},
                },
            ),
            (
                "Elegance",
                {
                    "score": 82.0,
                    "strict": 80.0,
                    "detectors": {"subjective_assessment": {}},
                },
            ),
        ],
    )
    scan_reporting_dimensions_mod.show_scorecard_subjective_measures({})
    out = capsys.readouterr().out
    assert (
        "Scorecard dimensions (matches scorecard.png):" in out
        or "Subjective measures (matches scorecard.png):" in out
    )
    assert "Naming quality" in out
    assert "96.0%" in out
    assert "strict  94.0%" in out
    assert "Elegance" in out
    if "Scorecard dimensions (matches scorecard.png):" in out:
        assert "File health" in out

def _integrity_state(dim_scores: dict) -> dict:
    return {
        "stats": {
            "open": 10,
            "wontfix": 30,
            "fixed": 4,
            "auto_resolved": 3,
            "false_positive": 1,
        },
        "dimension_scores": dim_scores,
        "overall_score": 90.0,
        "strict_score": 70.0,
    }

def test_show_score_integrity_skips_an_unreadable_dimension_gap(capsys):
    """A null dimension score is unreadable, not a zero.

    ``gap = score - strict`` ran on the raw persisted values, so a ``null``
    raised TypeError out of the post-scan report -- before ``query.json`` was
    written and before the degraded exit code was decided -- for a state the
    scan had already merged and saved.
    """
    integrity_report_mod.show_score_integrity(
        state=_integrity_state({"Code quality": {"score": None, "strict": None}}),
        diff={"ignored": 0, "ignore_patterns": 0},
    )

    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert "Biggest gaps" not in out

def test_show_score_integrity_does_not_invent_a_gap_from_a_missing_score(capsys):
    """A missing lenient score used to default to 100 and fabricate a gap.

    The row read ``Biggest gaps: Code quality (−15.0 pts)`` for a dimension
    whose lenient score was never stored -- a suppression finding built from a
    number nobody measured.
    """
    integrity_report_mod.show_score_integrity(
        state=_integrity_state({"Code quality": {"strict": 85.0}}),
        diff={"ignored": 0, "ignore_patterns": 0},
    )

    out = capsys.readouterr().out
    assert "Score Integrity" in out
    assert "Biggest gaps" not in out
    assert "pts)" not in out

def test_subjective_callout_tolerates_malformed_dimension_entry() -> None:
    """A non-mapping dimension entry must not crash the unscored callout.

    The placeholder dimension still reports as unassessed, the malformed
    entry is skipped by the breakdown, and the composition stays a real
    read rather than a crash or a fabricated exclusion.
    """
    from amussis.app.commands.scan.reporting.unscored_callout import (
        _subjective_score_composition,
        _subjective_unscored_counts,
        _unscored_subjective_message,
    )
    from amussis.engine._scoring.results.health import compute_health_breakdown

    dim_scores = {
        "naming": {
            "detectors": {"subjective_assessment": {"placeholder": True}}
        },
        "broken": 42,
    }

    composition = _subjective_score_composition(dim_scores)
    assert composition[0] is not None
    assert composition[1] + composition[2] == 1

    breakdown = compute_health_breakdown(dim_scores)  # type: ignore[arg-type]
    assert [entry["name"] for entry in breakdown["entries"]] == ["naming"]

    total, unscored = _subjective_unscored_counts(dim_scores)
    msg = _unscored_subjective_message(dim_scores, total, unscored)
    assert "1 subjective dimension is unassessed" in msg
    assert "amussis review --prepare" in msg


def test_show_score_integrity_reports_a_readable_dimension_gap(capsys):
    integrity_report_mod.show_score_integrity(
        state=_integrity_state(
            {
                "Code quality": {"score": 90.0, "strict": 80.0},
                "File health": {"score": "88", "strict": "80"},
            }
        ),
        diff={"ignored": 0, "ignore_patterns": 0},
    )

    out = capsys.readouterr().out
    assert "Biggest gaps: Code quality (−10.0 pts), File health (−8.0 pts)" in out


