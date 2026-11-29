"""Terminal-channel sanitisation for repo-controlled strings + score-guide pin.

Wave 65 contract: every repo-controlled string (``dimension_scores`` keys in
state.json, ``active_cluster`` in plan.json, ``transition_messages`` in
.amussis/config.json, persisted issue fields) is sanitised with
``safe_display`` before it reaches a text channel — the scan LLM block above
all, where a forged newline becomes an *instruction*. And every advisory
goes to stderr so stdout stays a clean machine channel under ``--output``.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import amussis.engine._scoring.results.core as scoring_mod
from amussis.app.commands import directives as directives_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.review.preflight import review_rerun_preflight
from amussis.app.commands.scan.reporting import agent_context
from amussis.app.commands.scan.reporting import presentation as presentation_mod
from amussis.app.commands.show import render as show_render
from amussis.base.output.terminal import safe_display

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and an
# embedded newline: every class of character the sanitiser must neutralise.
_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
_CLEAN = safe_display(_HOSTILE, limit=0)


def _assert_neutralised(text: str) -> None:
    """The hostile payload must reach the channel neutralised, not raw."""
    assert _HOSTILE not in text
    assert "\x1b" not in text
    assert "\x07" not in text
    for line in text.splitlines():
        assert all(char.isprintable() for char in line)


# -- agent_context: the LLM instruction block ----------------------------------
#
# These lines print under the ``INSTRUCTIONS FOR LLM`` header — the channel
# where a forged newline or ``|`` becomes an instruction/column, not just a
# cosmetic glitch.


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
    # The name still renders as one table row — the newline cannot split it.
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
    assert f"Focused on: {_CLEAN} (1 items remaining)." in out


def test_print_llm_summary_sanitizes_every_repo_controlled_field(
    monkeypatch, capsys
):
    """End to end: hostile names from state.json + plan.json inside the
    ``INSTRUCTIONS FOR LLM`` block all reach the channel neutralised."""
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


# -- directives: .amussis/config.json transition_messages -------------------


def _directive_args(action: str, config: dict, **kwargs) -> argparse.Namespace:
    return argparse.Namespace(
        directives_action=action,
        runtime=CommandRuntime(config=config, state={}, state_path=None),
        **kwargs,
    )


def test_directives_show_sanitizes_config_directive_and_stale_key(capsys):
    config = {
        "transition_messages": {
            "execute": _HOSTILE,
            f"rogue\x1bphase\n2": "text",
        }
    }
    directives_mod.cmd_directives(_directive_args("show", config))
    out = capsys.readouterr().out
    _assert_neutralised(out)
    assert "Directive:" in out
    assert "never fire" in out


def test_directives_set_sanitizes_message_echo(monkeypatch, capsys):
    monkeypatch.setattr(directives_mod, "save_config", lambda _config: None)
    config: dict = {}
    directives_mod.cmd_directives(
        _directive_args("set", config, phase="execute", message=_HOSTILE)
    )
    out = capsys.readouterr().out
    _assert_neutralised(out)
    # Sanitisation is a display concern: the stored value is untouched.
    assert config["transition_messages"]["execute"] == _HOSTILE


# -- show render: persisted issue fields ----------------------------------------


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


# -- review preflight: advisories stay off stdout -------------------------------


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


# -- score guide: subjective-dimensions-present-and-0.0 -------------------------
#
# tests/scan/test_scan_reporting_direct.py:181 asserts the 25/75 split only on
# a state with NO dimension scores — where it comes from the configured-budget
# fallback (mode "unmeasured"). Nothing pinned the case Wave 65 actually
# changed: a subjective dimension that IS assessed but scored 0.0. It must
# read as a measured blended split — score==0 is a measurement, not an absent
# pool, or the guide would claim the objective-only recipe the run did not use.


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
    split, mode = presentation_mod.score_split_for_state(
        _zero_subjective_state(),
        scoring_mod=scoring_mod,
    )
    assert mode == "blended"
    assert split == "25% mechanical + 75% subjective"


def test_score_guide_zero_subjective_prints_measured_split_not_fallback():
    guide = presentation_mod.score_guide_lines(
        _zero_subjective_state(),
        scoring_mod=scoring_mod,
    )
    assert "25% mechanical + 75% subjective" in guide[0]
    # Neither degraded caption applies: the subjective pool was measured.
    assert not any("no subjective dimension assessed" in line for line in guide)
    assert not any("no dimension scores measured" in line for line in guide)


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
    # The sibling score guide agrees the run is unmeasured and says so.
    guide = presentation_mod.score_guide_lines(state, scoring_mod=scoring_mod)
    assert any("no dimension scores measured" in line for line in guide)
