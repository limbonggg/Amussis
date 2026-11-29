"""The unassessed-dimension callout must describe the score actually computed.

The scanner stores ``configured_weight = 0`` on a placeholder, so the scoring
engine excludes an unassessed dimension from its pool rather than blending in a
zero.  A callout claiming those dimensions are "scored as 0" therefore reports
a score the engine never computed -- and contradicts the recipe printed beside
it.  These tests drive the message and the engine from the same payload, so the
sentence cannot drift from the number.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.scan.reporting.summary import (
    _subjective_score_composition,
    _subjective_unscored_counts,
    _unscored_subjective_message,
)
from amussis.engine._scoring.results.health import compute_health_breakdown


def _mechanical(name: str, score: float) -> dict[str, object]:
    return {
        "score": score,
        "checks": 10,
        "failing": 0,
        "detectors": {"unused": {"potential": 10, "failing": 0}},
    }


def _subjective(
    score: float, *, placeholder: bool, configured_weight: float
) -> dict[str, object]:
    return {
        "score": score,
        "checks": 10,
        "failing": 0,
        "detectors": {
            "subjective_assessment": {
                "potential": 10,
                "score": score,
                "assessment_score": score,
                "placeholder": placeholder,
                "configured_weight": configured_weight,
            }
        },
    }


def _message(dim_scores: dict[str, object]) -> str:
    total, unscored = _subjective_unscored_counts(dim_scores)
    return _unscored_subjective_message(dim_scores, total, unscored)


def test_fully_unassessed_callout_matches_engine_and_never_claims_a_zero() -> None:
    dim_scores = {
        "Code quality": _mechanical("Code quality", 80.0),
        "Abstraction fit": _subjective(0.0, placeholder=True, configured_weight=0.0),
        "Naming quality": _subjective(0.0, placeholder=True, configured_weight=0.0),
    }
    breakdown = compute_health_breakdown(dim_scores)
    # The engine's own answer: subjectives carry no weight, so the score is
    # mechanical-only.  A "scored as 0" claim would require the opposite.
    assert breakdown["mechanical_fraction"] == 1.0
    assert breakdown["subjective_fraction"] == 0.0
    assert breakdown["subjective_avg"] is None

    msg = _message(dim_scores)
    assert "scored as 0" not in msg
    assert "excluded from the subjective pool" in msg
    assert "mechanical detectors only" in msg
    assert "amussis review --prepare" in msg


def test_partial_callout_reports_the_weight_the_engine_used() -> None:
    dim_scores = {
        "Code quality": _mechanical("Code quality", 80.0),
        "Abstraction fit": _subjective(60.0, placeholder=False, configured_weight=1.0),
        "Naming quality": _subjective(60.0, placeholder=False, configured_weight=1.0),
        "Logic clarity": _subjective(0.0, placeholder=True, configured_weight=0.0),
    }
    breakdown = compute_health_breakdown(dim_scores)
    expected_pct = round(float(breakdown["subjective_fraction"]) * 100)
    assert expected_pct == _subjective_score_composition(dim_scores)[0]

    msg = _message(dim_scores)
    assert "scored as 0" not in msg
    assert "1 of 3 subjective" in msg
    assert "2 assessed" in msg
    assert "excluded from the subjective pool" in msg
    assert f"Subjective weight in the score: {expected_pct}%" in msg
    # The old wording asserted the score was damaged by not-yet-reviewed
    # dimensions; the engine simply leaves them out.
    assert "lower than expected" not in msg


def test_a_placeholder_that_still_carries_weight_is_reported_as_a_zero() -> None:
    """The exclusion is measured, not assumed: weight > 0 really does mean 0."""
    dim_scores = {
        "Code quality": _mechanical("Code quality", 80.0),
        "Abstraction fit": _subjective(60.0, placeholder=False, configured_weight=1.0),
        # Hand-edited state: placeholder flag kept, weight not zeroed.
        "Naming quality": _subjective(0.0, placeholder=True, configured_weight=1.0),
    }
    composition = _subjective_score_composition(dim_scores)
    assert composition[1:] == (1, 0)
    assert composition[0] == round(
        float(compute_health_breakdown(dim_scores)["subjective_fraction"]) * 100
    )

    msg = _message(dim_scores)
    assert "1 carries weight and counts as 0 in the blend" in msg
    assert "excluded from the subjective pool" not in msg


def test_singular_grammar() -> None:
    dim_scores = {
        "Only dimension": _subjective(0.0, placeholder=True, configured_weight=0.0),
    }
    msg = _message(dim_scores)
    assert "1 subjective dimension is unassessed" in msg
    assert "dimensions are" not in msg


def test_unreadable_breakdown_stays_neutral(monkeypatch) -> None:
    """A failed composition read must not be reported as an exclusion.

    ``compute_health_breakdown`` raising used to collapse to ``(0, 0, n)``,
    which made the message assert "excluded from the subjective pool" and
    "mechanical detectors only" — claims about a number that was never read.
    The callout must say only that the dimensions are unassessed.
    """
    import amussis.engine._scoring.results.core as core_mod

    def _boom(*_a, **_k):
        raise ValueError("unreadable")

    # ``core`` binds the name at import time, so patching ``health`` would miss
    # the call this code actually makes.
    monkeypatch.setattr(core_mod, "compute_health_breakdown", _boom)

    dim_scores = {
        "Abstraction fit": _subjective(0.0, placeholder=True, configured_weight=0.0),
        "Naming quality": _subjective(0.0, placeholder=True, configured_weight=0.0),
    }
    assert _subjective_score_composition(dim_scores) == (None, 0, 0)

    msg = _message(dim_scores)
    assert "2 subjective dimensions are unassessed" in msg
    assert "excluded" not in msg
    assert "mechanical detectors only" not in msg
    assert "amussis review --prepare" in msg


@pytest.mark.parametrize("assessed", [0.0, 40.0, 100.0])
def test_no_assessed_score_can_make_the_callout_contradict_the_engine(
    assessed: float,
) -> None:
    dim_scores = {
        "Code quality": _mechanical("Code quality", 90.0),
        "Abstraction fit": _subjective(
            assessed, placeholder=False, configured_weight=1.0
        ),
        "Naming quality": _subjective(0.0, placeholder=True, configured_weight=0.0),
    }
    breakdown = compute_health_breakdown(dim_scores)
    msg = _message(dim_scores)
    assert "scored as 0" not in msg
    if breakdown["subjective_fraction"] == 0.0:
        assert "mechanical detectors only" in msg
    else:
        assert (
            f"Subjective weight in the score: "
            f"{round(float(breakdown['subjective_fraction']) * 100)}%" in msg
        )
