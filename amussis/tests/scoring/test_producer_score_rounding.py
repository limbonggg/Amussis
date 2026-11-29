"""The producer side must not publish a score the measurement never reached.

``base.rounding.display_score`` is the one rounding convention: the writer
applies it when it stores a score (``results.core.compute_dimension_scores_by_mode``,
``results.health._overall_health_score``) and every renderer applies it when it
formats one. Three producer paths still bypassed it:

* ``rebuild_strict_dimension_payload`` rounded the rebuilt strict score with
  plain ``round(x, 1)``, so a raw 99.97 rebuilt as ``100.0`` — and the
  function's own trust check compared it against ``round(stored, 1)``, which
  the same rounding had minted from the legacy writer's value. A strict score
  of 99.97 was republished as a perfect one, and a payload honestly stored as
  99.9 was refused because the rebuild computed 100.0 for it.
* ``integrity_report`` derived the strict gap with ``round(overall - strict,
  1)`` where ``agent_context`` derives it from the displayed pair — one
  number, two answers ((99.958, 92.9) printed "7.1 pts" and "7.0 pts").
* ``_carried_score`` re-published a carried payload's persisted score without
  the shared rounding, so a legacy raw 99.96 re-entered the pool unrounded.

Each test below feeds the discriminating value and asserts the producer-visible
result, plus a negative control that conforming values are untouched.
"""

from __future__ import annotations

import re

import pytest

from amussis.app.commands.scan.reporting import integrity_report as integrity_report_mod
from amussis.app.commands.scan.reporting.agent_context import _print_stats_summary
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.state_integration import (
    _carried_forward_dimension,
    _carried_score,
    rebuild_strict_dimension_payload,
    recompute_stats,
)
from amussis.engine._state.schema import empty_state

DETECTOR = "unused"
DIMENSION = "Code quality"

def _issue(issue_id: str, status: str) -> dict:
    return {
        "id": issue_id,
        "file": "a.py",
        "tier": 3,
        "status": status,
        "detector": DETECTOR,
        "confidence": "high",
        "summary": "finding",
        "zone": "production",
    }

def _state(*statuses: str, potential: int) -> dict:
    state = {
        "work_items": {
            f"i{index}": _issue(f"i{index}", status)
            for index, status in enumerate(statuses)
        },
        "potentials": {"python": {DETECTOR: potential}},
        "lang": "python",
    }
    recompute_stats(state)
    return state

def _legacy_payload(state: dict) -> dict:
    """A dimension payload as a pre-``strict_detectors`` writer left it."""
    stored = state["dimension_scores"][DIMENSION]
    return {
        key: value
        for key, value in stored.items()
        if key not in ("strict_failing", "strict_detectors")
    }

def _gap(text: str) -> str:
    match = re.search(r"Strict gap: (-?[0-9.]+) pts", text)
    assert match, f"no strict gap printed in: {text}"
    return match.group(1)

# ---------------------------------------------------------------------------
# rebuild_strict_dimension_payload — the strict channel the focus line reads
# ---------------------------------------------------------------------------

def test_rebuild_refuses_a_perfect_score_rounding_minted():
    """A stored strict of 100.0 the findings cannot reproduce is not blessed.

    Three wontfixed findings over 10000 checks score a raw 99.97. Plain
    ``round(x, 1)`` minted ``100.0`` from it, and the trust check — comparing
    against ``round(stored, 1)`` — accepted the payload a legacy writer had
    already minted the same way: a fabricated perfect, next to three items to
    fix. Under one rounding convention the rebuild computes 99.9, disagrees
    with the stored 100.0, and abstains.
    """
    state = _state(*(("wontfix",) * 3), potential=10000)
    # The writer stores the display value, so this state is the control: the
    # defect needs a stored strict that rounding minted.
    assert state["dimension_scores"][DIMENSION]["strict"] == 99.9

    legacy = _legacy_payload(state)
    legacy["strict"] = 100.0

    assert rebuild_strict_dimension_payload(state, legacy) is None

def test_rebuild_returns_the_displayed_strict_score():
    """A payload honestly stored as 99.9 rebuilds to 99.9, not to a minted 100.0.

    The same raw 99.97: the pre-fix rebuild computed ``round(99.97, 1) ==
    100.0``, disagreed with the stored 99.9, and refused a channel it could
    fully reproduce — while happily minting 100.0 for a payload stored as
    100.0. The rebuild now compares both sides under ``display_score``.
    """
    state = _state(*(("wontfix",) * 3), potential=10000)
    stored = state["dimension_scores"][DIMENSION]

    rebuilt = rebuild_strict_dimension_payload(state, _legacy_payload(state))

    assert rebuilt is not None
    assert rebuilt["score"] == 99.9
    assert rebuilt["failing"] == stored["strict_failing"]
    assert rebuilt["detectors"] == stored["strict_detectors"]

def test_rebuild_keeps_reproducing_an_exact_measurement():
    """Scores outside the fabrication zone rebuild exactly as before."""
    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)
    stored = state["dimension_scores"][DIMENSION]

    rebuilt = rebuild_strict_dimension_payload(state, _legacy_payload(state))

    assert rebuilt is not None
    assert rebuilt["score"] == stored["strict"] == 50.0
    assert rebuilt["failing"] == stored["strict_failing"]
    assert rebuilt["detectors"] == stored["strict_detectors"]

# ---------------------------------------------------------------------------
# integrity_report vs agent_context — one number, one derivation
# ---------------------------------------------------------------------------

def _integrity_state() -> dict:
    # 6 wontfix of 6 actionable: the section shows and prints the gap. The
    # scores are stored aggregates: 99.958 is what the writer kept, and it
    # displays 99.9 — so the gap a reader can reproduce is 7.0, not the raw
    # difference 7.1.
    return {
        "stats": {
            "open": 0,
            "wontfix": 6,
            "fixed": 0,
            "auto_resolved": 0,
            "false_positive": 0,
        },
        "overall_score": 99.958,
        "strict_score": 92.9,
        "dimension_scores": {},
    }

def test_integrity_report_strict_gap_agrees_with_agent_context(capsys):
    """Both surfaces print the same strict gap for one score pair."""
    state = _integrity_state()

    integrity_report_mod.show_score_integrity(
        state,
        {"ignored": 0, "ignore_patterns": 0},
    )
    integrity_gap = _gap(capsys.readouterr().out)

    _print_stats_summary(
        state,
        {"ignored": 0, "ignore_patterns": 0},
        overall_score=99.958,
        strict_score=92.9,
    )
    agent_gap = _gap(capsys.readouterr().out)

    assert integrity_gap == agent_gap == "7.0"

def test_strict_gap_defaults_agree_when_no_score_was_measured(capsys):
    """A state without scores prints the same absent default on both surfaces."""
    state = {
        "stats": {
            "open": 0,
            "wontfix": 6,
            "fixed": 0,
            "auto_resolved": 0,
            "false_positive": 0,
        },
        "dimension_scores": {},
    }

    integrity_report_mod.show_score_integrity(
        state,
        {"ignored": 0, "ignore_patterns": 0},
    )
    integrity_gap = _gap(capsys.readouterr().out)

    _print_stats_summary(
        state,
        {"ignored": 0, "ignore_patterns": 0},
        overall_score=None,
        strict_score=None,
    )
    agent_gap = _gap(capsys.readouterr().out)

    assert integrity_gap == agent_gap == "0.0"

# ---------------------------------------------------------------------------
# _carried_score — a carried payload conforms to the stored convention
# ---------------------------------------------------------------------------

def test_carried_score_conforms_to_the_display_rounding():
    """A carried 99.96 is republished as the 99.9 every renderer displays."""
    assert _carried_score(99.96) == 99.9
    # Conforming values are untouched: the rounding is idempotent.
    assert _carried_score(40.0) == 40.0
    assert _carried_score(100.0) == 100.0
    assert _carried_score(0.0) == 0.0
    # The documented absent and corrupt defaults are unchanged.
    assert _carried_score(None) == 0.0
    assert _carried_score(500) == 0.0

_PRIOR_FILE_HEALTH = {
    "score": 99.96,
    "strict": 99.96,
    "verified_strict_score": 99.96,
    "checks": 400,
    "failing": 3,
    "tier": 1,
    "detectors": {
        "structural": {
            "potential": 400,
            "pass_rate": 0.99,
            "failing": 3,
            "weighted_failures": 3.0,
        }
    },
}

def test_carried_forward_dimension_republishes_display_rounded_scores():
    """All three score keys of a carried payload conform to one rounding."""
    carried = _carried_forward_dimension(dict(_PRIOR_FILE_HEALTH))

    assert carried["carried_forward"] is True
    assert carried["score"] == carried["strict"] == carried["verified_strict_score"] == 99.9

    # ``save_state`` re-runs the carry through ``normalize_and_repair``, so a
    # second application is routine and must not drift.
    carried_again = _carried_forward_dimension(carried)
    assert (
        carried_again["score"]
        == carried_again["strict"]
        == carried_again["verified_strict_score"]
        == 99.9
    )

def test_carried_scores_aggregate_from_the_stored_value():
    """The headline is derived from the carried value state now holds."""
    state = empty_state()
    state["potentials"] = {"python": {DETECTOR: 400}}
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}

    recompute_stats(state)

    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["score"] == 99.9
    # The breakdown over the same structure reproduces the aggregate, so the
    # stored payload and the headline tell one story.
    assert state["overall_score"] == pytest.approx(
        compute_health_breakdown(state["dimension_scores"])["overall_score"]
    )
