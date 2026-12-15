"""Terminal-channel sanitisation for repo-controlled strings + score-guide pin.

Contract: every repo-controlled string (``dimension_scores`` keys in
state.json, ``active_cluster`` in plan.json, persisted issue fields) is
sanitised with ``safe_display`` before it reaches a text channel — the scan
LLM block above all, where a forged newline becomes an *instruction*. And
every advisory goes to stderr so stdout stays a clean machine channel under
``--output``.
"""

from __future__ import annotations

from types import SimpleNamespace

import amussis.engine._scoring.results.core as scoring_mod
from amussis.app.commands.review.preflight import review_rerun_preflight
from amussis.app.commands.scan.reporting import agent_context
from amussis.app.output import presentation as presentation_mod
from amussis.app.commands.show import render as show_render
from amussis.base.output.terminal import safe_display

_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
_CLEAN = safe_display(_HOSTILE, limit=0)


def _assert_neutralised(text: str) -> None:
    """The hostile payload must reach the channel neutralised, not raw."""
    assert _HOSTILE not in text
    assert "\x1b" not in text
    assert "\x07" not in text
    for line in text.splitlines():
        assert all(char.isprintable() for char in line)


def _hostile_dim_payload(**overrides) -> dict:
    payload = {
        "score": 50.0,
        "strict": 40.0,
        "checks": 5,
        "failing": 3,
        "tier": 2,
        "detectors": {"dupes": {}},
    }
    payload.update(overrides)
    return payload


def test_dimension_table_row_sanitizes_name_and_tier():
    row = agent_context._dimension_table_row(
        _HOSTILE,
        _hostile_dim_payload(tier=_HOSTILE),
        action="review",
    )
    _assert_neutralised(row)
    assert _CLEAN in row


def test_dimension_table_row_canonical_line_unchanged():
    row = agent_context._dimension_table_row(
        "Naming quality",
        _hostile_dim_payload(),
        action="review",
    )
    assert row == "| Naming quality |  50.0% |  40.0% | 3 | T2 | review |"


def test_dimension_table_sanitizes_persisted_names(capsys):
    agent_context._print_dimension_table(
        {},
        {_HOSTILE: _hostile_dim_payload()},
    )
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert f"| {_CLEAN} |" in out


def test_drag_summary_sanitizes_entry_name_and_pool(monkeypatch, capsys):
    monkeypatch.setattr(
        agent_context,
        "compute_health_breakdown",
        lambda _scores: {
            "entries": [
                {
                    "name": _HOSTILE,
                    "pool": _HOSTILE,
                    "score": 40.0,
                    "overall_drag": 12.5,
                    "pool_share": 0.5,
                }
            ]
        },
    )
    agent_context._print_drag_summary({"dim": {"score": 40.0}})
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert "score drags" in out


def test_living_plan_notice_sanitizes_active_cluster(capsys):
    agent_context._print_living_plan_notice(
        {
            "queue_order": ["fid-1"],
            "skipped": {},
            "active_cluster": _HOSTILE,
            "clusters": {_HOSTILE: {"issue_ids": ["fid-1"]}},
        }
    )
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert f"Focused on: {_CLEAN} (1 item remaining)." in out


def test_print_llm_summary_sanitizes_every_repo_controlled_field(
    monkeypatch, capsys
):
    """End to end: hostile names from state.json + plan.json inside the
    ``INSTRUCTIONS FOR AGENTS`` block all reach the channel neutralised."""
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    monkeypatch.setattr(
        agent_context,
        "load_plan",
        lambda: {
            "queue_order": ["fid-1"],
            "clusters": {_HOSTILE: {"issue_ids": ["fid-1"]}},
            "skipped": {},
            "active_cluster": _HOSTILE,
        },
    )
    state = {"dimension_scores": {_HOSTILE: _hostile_dim_payload(tier=_HOSTILE)}}
    agent_context.print_llm_summary(state, badge_path=None, narrative=None)
    captured = capsys.readouterr()
    _assert_neutralised(captured.out)


def test_print_llm_summary_prints_instructions_without_any_env_var(monkeypatch, capsys):
    """Default-on: with no agent-harness env var set at all, the full
    instruction block prints and the obsolete rescan reminder never
    appears on either channel."""
    for var in (
        "AGENT",
        "CLAUDECODE",
        "AMUSSIS_AGENT",
        "GEMINI_CLI",
        "CODEX_SANDBOX_NETWORK_DISABLED",
        "CODEX_SANDBOX",
        "CURSOR_TRACE_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    state = {"dimension_scores": {"naming_quality": _hostile_dim_payload()}}
    agent_context.print_llm_summary(state, badge_path=None, narrative=None)
    captured = capsys.readouterr()
    assert "INSTRUCTIONS FOR AGENTS" in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.err
    assert "AMUSSIS_AGENT=1" not in captured.err


def test_print_llm_summary_suppressed_by_falsey_amussis_agent(monkeypatch, capsys):
    """Explicit suppression: AMUSSIS_AGENT set to a false-y token prints
    nothing from the instruction block and no reminder on either channel."""
    state = {"dimension_scores": {"naming_quality": _hostile_dim_payload()}}
    for token in ("0", "false", "no", "off", "FALSE", "No", "OFF", " 0 ", "\toff\n"):
        monkeypatch.setenv("AMUSSIS_AGENT", token)
        agent_context.print_llm_summary(state, badge_path=None, narrative=None)
        captured = capsys.readouterr()
        assert "INSTRUCTIONS FOR AGENTS" not in captured.out
        assert "set AMUSSIS_AGENT=1 and rescan" not in captured.out
        assert "set AMUSSIS_AGENT=1 and rescan" not in captured.err


def test_print_llm_summary_prints_no_pointer_inside_agent_harness(monkeypatch, capsys):
    """Inside an agent harness the full block prints, as it always has."""
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    state = {"dimension_scores": {"naming_quality": _hostile_dim_payload()}}
    agent_context.print_llm_summary(state, badge_path=None, narrative=None)
    captured = capsys.readouterr()
    assert "INSTRUCTIONS FOR AGENTS" in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.err


def test_render_issues_sanitizes_zone_tier_confidence_detector(capsys):
    issue = {
        "id": "issue-1",
        "file": "src/app.py",
        "detector": _HOSTILE,
        "tier": _HOSTILE,
        "confidence": _HOSTILE,
        "zone": _HOSTILE,
        "status": "open",
        "summary": "a normal summary",
        "detail": {},
    }
    show_render.render_issues(
        [issue],
        pattern="*",
        status_filter="open",
        show_code=False,
        top=20,
        hidden_by_detector={_HOSTILE: 2},
        hidden_total=2,
        noise_budget=5,
        global_noise_budget=0,
        budget_warning=None,
    )
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert f"T{_CLEAN}" in out
    assert f"[{_CLEAN}]" in out
    assert f"{_CLEAN}:+2" in out


def _preflight_args(**overrides) -> SimpleNamespace:
    defaults = {"force_review_rerun": False, "dimensions": None}
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_force_review_rerun_advisory_goes_to_stderr(capsys):
    review_rerun_preflight({}, _preflight_args(force_review_rerun=True))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "bypassing rerun backlog checks" in captured.err


def test_cleared_markers_advisory_goes_to_stderr(tmp_path, capsys):
    state = {
        "subjective_assessments": {
            _HOSTILE: {
                "score": 0.0,
                "needs_review_refresh": True,
                "stale_since": "2026-01-01",
                "refresh_reason": "scan",
            }
        }
    }
    review_rerun_preflight(
        state,
        _preflight_args(),
        state_file=tmp_path / "state.json",
        save_fn=lambda *_a: None,
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_neutralised(captured.err)
    assert f"Cleared stale review markers: {_CLEAN}" in captured.err


def _zero_subjective_state() -> dict:
    return {
        "dimension_scores": {
            "Naming quality": {
                "score": 0.0,
                "detectors": {
                    "subjective_assessment": {"configured_weight": 1.0}
                },
            },
            "Code health": {
                "score": 50.0,
                "checks": 500,
                "detectors": {"dupes": {}},
            },
        }
    }


def test_score_split_zero_subjective_is_blended_not_objective_only():
    """An assessed-zero dimension is blended, at its coverage-scaled share.

    The fixture's naming row carries configured_weight 1.0 of the 123 total,
    so the measured split is 99% mechanical + 1% subjective — not the old
    fixed 25/75, and not objective-only (the dimension *was* assessed).
    """
    split, mode = presentation_mod.score_split_for_state(
        _zero_subjective_state(),
        scoring_mod=scoring_mod,
    )
    assert mode == "blended"
    assert split == "99% mechanical + 1% subjective"


def test_score_guide_zero_subjective_prints_measured_split_not_fallback():
    guide = presentation_mod.score_guide_lines(
        _zero_subjective_state(),
        scoring_mod=scoring_mod,
    )
    assert "99% mechanical + 1% subjective" in guide[0]
    assert not any("no subjective dimension assessed" in line for line in guide)
    assert not any("no dimension scores measured" in line for line in guide)


def test_score_guide_verified_line_charges_unverified_resolutions() -> None:
    """Strict also requires scan-established relief for a resolution.

    The old line implied strict credits unverified resolutions and only
    verified withheld that credit; both strict channels charge an
    unverified resolution until a scan corroborates it.
    """
    guide = presentation_mod.score_guide_lines(
        {"dimension_scores": {}},
        scoring_mod=scoring_mod,
    )
    joined = "\n".join(guide)
    assert "only credits scan-verified fixes" not in joined
    assert any(
        "verified = strict today: unverified resolutions stay charged "
        "until a scan corroborates them" in line for line in guide
    )


def test_workflow_guide_unmeasured_split_discloses_instead_of_asserting_budget(
    capsys,
):
    """A run with no measured dimension scores must not teach the 25/75 split.

    ``score_split_for_state`` reports ``("25% mechanical + 75% subjective",
    "unmeasured")`` here — the configured budget, not a measurement. The
    score guide labels that caption honestly; the workflow guide has no
    caption channel, so it must use its adaptive-disclosure fallback rather
    than assert a split the run never measured.
    """
    state = {"overall_score": 87.5, "dimension_scores": {}}

    agent_context._print_workflow_guide(state, {})

    out = capsys.readouterr().out
    assert "25% mechanical" not in out
    assert "adapts to what has been reviewed" in out
    guide = presentation_mod.score_guide_lines(state, scoring_mod=scoring_mod)
    assert any("no dimension scores measured" in line for line in guide)
