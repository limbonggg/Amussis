"""Score-impact guidance must report real headroom, not a silent 0.0.

``compute_score_impact`` re-scores the whole dimension view, so every caller
must supply each dimension's sample size (``checks``).  Callers that rebuilt the
view with only ``score``/``tier``/``detectors`` dropped it, the effective weight
became 0, and every estimate read 0.0 — so ``status`` never printed
"for +N pts" and the narrative leverage headline was dead.
"""

from __future__ import annotations

import re

import pytest

from amussis.app.commands.status import render as status_render
from amussis.engine._scoring.results.core import (
    compute_health_score,
    compute_score_impact,
)
from amussis.intelligence.narrative.action_engine import _impact_calculator
from amussis.intelligence.narrative.dimensions import (
    _analyze_debt,
    _analyze_dimensions,
)

# A dimension with real headroom: 30 of 400 checks failing across two detectors.
DIM_SCORES = {
    "Code quality": {
        "score": 92.5,
        "strict": 88.0,
        "verified_strict_score": 88.0,
        "checks": 400,
        "failing": 30,
        "tier": 3,
        "detectors": {
            "unused": {
                "potential": 200,
                "pass_rate": 0.9,
                "failing": 20,
                "weighted_failures": 20.0,
            },
            "logs": {
                "potential": 200,
                "pass_rate": 0.95,
                "failing": 10,
                "weighted_failures": 10.0,
            },
        },
    },
    "File health": {
        "score": 100.0,
        "strict": 100.0,
        "verified_strict_score": 100.0,
        "checks": 200,
        "failing": 0,
        "tier": 3,
        "detectors": {
            "structural": {
                "potential": 200,
                "pass_rate": 1.0,
                "failing": 0,
                "weighted_failures": 0.0,
            },
        },
    },
}

STATE = {
    "potentials": {"python": {"unused": 200, "logs": 200, "structural": 200}},
    "subjective_assessments": {},
    "work_items": {},
}


def _stripped(dim_scores: dict) -> dict:
    """Rebuild the view the way the broken callers did: no ``checks`` field."""
    return {
        key: {
            "score": value["score"],
            "tier": value.get("tier", 3),
            "detectors": value.get("detectors", {}),
        }
        for key, value in dim_scores.items()
    }


def test_sample_size_is_derived_when_a_caller_omits_checks():
    """A view without ``checks`` still scores, using detector potentials."""
    potentials = STATE["potentials"]["python"]
    full = compute_score_impact(DIM_SCORES, potentials, "unused", 10)
    stripped = compute_score_impact(_stripped(DIM_SCORES), potentials, "unused", 10)

    assert full > 0
    assert stripped == pytest.approx(full, abs=0.05)


def test_status_focus_suggestion_reports_points_for_real_headroom(capsys, monkeypatch):
    """``status`` prints "for +N pts" when the focus dimension has headroom."""
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)

    status_render.show_focus_suggestion(DIM_SCORES, STATE)

    out = capsys.readouterr().out
    match = re.search(r"for \+(\d+\.\d+) pts", out)
    assert match is not None, out
    assert float(match.group(1)) > 0.0


def test_narrative_lowest_dimension_reports_impact():
    """The leverage headline's ``lowest_dimensions[*].impact`` is nonzero."""
    analysis = _analyze_dimensions(DIM_SCORES, [], STATE)
    lowest = analysis["lowest_dimensions"]

    assert lowest, analysis
    assert lowest[0]["name"] == "Code quality"
    assert lowest[0]["impact"] > 0.0


def test_narrative_action_engine_reports_headroom():
    """The action engine's impact closure scores a view it rebuilt itself."""
    impact_for = _impact_calculator(DIM_SCORES, STATE)

    assert impact_for("unused", 10) > 0.0


def test_narrative_overall_gap_matches_the_aggregate_scores():
    """The headline gap is the same delta the printed scores show."""
    expected = round(
        compute_health_score(DIM_SCORES)
        - compute_health_score(DIM_SCORES, score_key="strict"),
        1,
    )

    assert _analyze_debt(DIM_SCORES, {}, [])["overall_gap"] == expected
    # A tier-weighted average (both dimensions are tier 3) would give 2.2,
    # so this pins the pool-weighted model the overall score uses.
    assert expected != 2.2
