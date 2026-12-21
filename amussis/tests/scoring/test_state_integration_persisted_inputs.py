"""Persisted-input tolerance on the scoring write path.

State is JSON, so every field a scan writes back can be any JSON value.  The
read path already tolerated the two shapes below (``scan_path_of`` coerces the
scope, ``coerce_number`` drops a non-finite potential); the write path did not,
so a state file that the read path was tested to survive crashed ``scan``,
``resolve`` and ``suppress``.  These tests pin the four fixed edges:

* ``recompute_stats`` forwards a non-string ``scan_path`` instead of raising;
* ``rebuild_strict_dimension_payload`` reads ``NaN``/``Infinity`` potentials as
  absent, matching ``merge_potentials`` on the same field;
* the two "nothing measured" exits mark prior scores as carried exactly like
  the third one, instead of leaving the previous scan's numbers unmarked;
* the health aggregation's pool fractions take only what they read.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.policy.core import (
    MECHANICAL_WEIGHT_FRACTION,
    SUBJECTIVE_WEIGHT_FRACTION,
)
from amussis.engine._scoring.results.health import (
    _pool_fractions,
    compute_health_breakdown,
)
from amussis.engine._scoring.state_integration import (
    _coerce_potential,
    _update_objective_health,
    rebuild_strict_dimension_payload,
    recompute_stats,
)
from amussis.engine._scoring.state_integration_dimensions import _aggregate_scores
from amussis.engine._state.persistence import save_state
from amussis.engine._state.schema import (
    empty_state,
    ensure_state_defaults,
)

_PRIOR_FILE_HEALTH = {
    "score": 40.0,
    "strict": 30.0,
    "verified_strict_score": 25.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {"structural": {"potential": 400}},
}

_OPEN_ISSUE = {
    "unused_1": {
        "id": "unused_1",
        "detector": "unused",
        "status": "open",
        "confidence": "high",
        "file": "a.py",
        "zone": "production",
        "tier": 2,
    }
}


def _state_with_prior_file_health(potentials: dict) -> dict:
    state = empty_state()
    state["potentials"] = potentials
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}
    return state


@pytest.mark.parametrize("scan_path", [7, ["src"], {"prefix": "src"}, True, 3.5])
def test_recompute_stats_tolerates_a_non_string_scan_path(scan_path):
    """Every save path forwards the persisted scope; a non-string must not raise.

    ``recompute_stats`` used to hand the raw value to ``path_scoped_issues``,
    whose ``.rstrip`` raised ``AttributeError`` on an ``int``/``list``/``dict``
    — a traceback out of ``scan``, ``resolve`` and ``suppress`` for a state the
    read path (``scan_path_of``) was already tested to survive.
    """
    state = {
        "work_items": {"unused_1": dict(_OPEN_ISSUE["unused_1"])},
        "potentials": {"python": {"unused": 1}},
        "lang": "python",
        "scan_path": scan_path,
    }
    ensure_state_defaults(state)

    recompute_stats(state, scan_path=scan_path)

    assert state["stats"]["total"] == 1
    assert "Code quality" in state["dimension_scores"]


def test_recompute_stats_counts_full_inventory_regardless_of_scan_path():
    """A real string scope must not filter the headline population.

    The headline scores the full known-open inventory -- in-scope refreshed
    plus out-of-scope carried. Filtering to the persisted scope let a
    narrowed re-scan raise the score by washing carried findings out of the
    division, so ``scan_path`` no longer scopes recompute at all.
    """
    state = {
        "work_items": {
            "in_scope": {**_OPEN_ISSUE["unused_1"], "id": "in_scope", "file": "src/a.py"},
            "out_of_scope": {**_OPEN_ISSUE["unused_1"], "id": "out_of_scope", "file": "other/b.py"},
        },
        "potentials": {"python": {"unused": 1}},
        "lang": "python",
        "scan_path": "src",
    }
    ensure_state_defaults(state)

    recompute_stats(state, scan_path="src")

    assert state["stats"]["total"] == 2


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_coerce_potential_reads_non_finite_as_absent(value):
    """``NaN``/``Infinity`` are JSON-encodable numbers, and ``int()`` raises."""
    assert _coerce_potential(value) == 0


def test_coerce_potential_still_reads_the_readable_values():
    assert _coerce_potential(10) == 10
    assert _coerce_potential("10") == 10
    assert _coerce_potential(10.9) == 10
    assert _coerce_potential(-5) == 0
    assert _coerce_potential(True) == 0
    assert _coerce_potential(None) == 0
    assert _coerce_potential("x") == 0


@pytest.mark.parametrize("potential", [float("nan"), float("inf"), float("-inf")])
def test_rebuild_strict_dimension_payload_tolerates_a_non_finite_potential(
    potential,
):
    """The strict rebuild must match ``merge_potentials`` on the same field.

    ``merge_potentials`` skips a non-finite count; ``_coerce_potential`` raised
    ``ValueError``/``OverflowError`` inside ``rebuild_strict_dimension_payload``,
    so a status render traced back instead of falling back to the stored channel.
    """
    state = {
        "work_items": {"unused_1": dict(_OPEN_ISSUE["unused_1"])},
        "potentials": {"python": {"unused": 1}},
        "lang": "python",
    }
    ensure_state_defaults(state)
    recompute_stats(state)
    stored = state["dimension_scores"]["Code quality"]
    legacy = {
        key: value
        for key, value in stored.items()
        if key not in ("strict_failing", "strict_detectors")
    }
    legacy["detectors"] = {"unused": {"potential": potential}}

    assert rebuild_strict_dimension_payload(state, legacy) is None


@pytest.mark.parametrize("potentials", [{"python": {"unused": 0}}, {"python": {}}])
def test_both_nothing_measured_exits_mark_prior_scores_carried(potentials):
    """``{unused: 0}`` and ``{}`` are the same fact: this scan measured nothing.

    Both used to reset the integrity record and return, leaving the previous
    scan's ``dimension_scores`` and aggregates verbatim and unmarked while the
    third "no active checks" branch stamped ``carried_forward``.  The status
    table then printed the old numbers as a fresh measurement.
    """
    state = _state_with_prior_file_health(potentials)

    _update_objective_health(state, {})

    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["score"] == 40.0
    assert state["overall_score"] == 40.0
    assert state["strict_score"] == 30.0
    assert state["verified_strict_score"] == 25.0
    assert state["objective_score"] == 40.0
    assert state["overall_score"] == compute_health_breakdown(
        state["dimension_scores"]
    )["overall_score"]


@pytest.mark.parametrize("potentials", [{"python": {"unused": 0}}, {"python": {}}])
def test_nothing_measured_without_prior_scores_still_reads_perfect(potentials):
    """No prior dimension to carry means 100 is the honest first-scan answer."""
    state = _state_with_prior_file_health(potentials)
    state["dimension_scores"] = {}

    _update_objective_health(state, {})

    assert state["dimension_scores"] == {}
    assert state["overall_score"] == 100.0
    assert state["objective_score"] == 100.0
    assert state["strict_score"] == 100.0
    assert state["verified_strict_score"] == 100.0


@pytest.mark.parametrize("potentials", [{"python": {"unused": 0}}, {"python": {}}])
def test_nothing_measured_clears_the_integrity_record(potentials):
    """The reset side effect the early exits existed for must survive the fix."""
    state = _state_with_prior_file_health(potentials)
    state["scoring_integrity"] = {"degraded": True, "unscored_detectors": {"x": 1}, "reason": "x"}

    _update_objective_health(state, {})

    assert state["scoring_integrity"]["degraded"] is False
    assert state["scoring_integrity"]["unscored_detectors"] == {}


@pytest.mark.parametrize("potentials", [{"python": {"unused": 0}}, {"python": {}}])
def test_nothing_measured_does_not_score_an_unassessed_subjective_dimension(
    potentials,
):
    """Subjective entries are still not carried by the objective path."""
    state = _state_with_prior_file_health(potentials)
    state["dimension_scores"]["Naming quality"] = {
        "score": 64.0,
        "detectors": {"subjective_assessment": {"configured_weight": 3.0, "placeholder": True}},
    }
    state["subjective_assessments"] = {}

    _update_objective_health(state, {})

    assert "Naming quality" not in state["dimension_scores"]
    assert state["dimension_scores"]["File health"]["carried_forward"] is True


@pytest.mark.parametrize("potentials", [{"python": {"unused": 0}}, {"python": {}}])
def test_a_scanned_state_with_nothing_to_carry_abstains_instead_of_perfect(
    potentials,
):
    """100 is a default, not a measurement, once the state has been scanned.

    ``scan_metrics_available`` only asks whether ``scan_source`` is ``"scan"``
    (a truthy ``last_scan``), not whether any score exists.  A legacy/edge
    payload with ``last_scan`` set, open work items and no potentials has no
    prior dimension to carry, so the perfect fallback would publish
    overall/strict 100.0 beside open issues — the "measured less raised the
    headline" failure.  It must leave the previous aggregate untouched.
    """
    state = _state_with_prior_file_health(potentials)
    state["dimension_scores"] = {}
    state["last_scan"] = "2026-11-21T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["overall_score"] = 42.0
    state["objective_score"] = 42.0
    state["strict_score"] = 41.0
    state["verified_strict_score"] = 40.0

    _update_objective_health(state, {})

    assert state["dimension_scores"] == {}
    assert state["overall_score"] == 42.0
    assert state["objective_score"] == 42.0
    assert state["strict_score"] == 41.0
    assert state["verified_strict_score"] == 40.0


def test_a_never_scanned_state_with_nothing_to_carry_reads_perfect():
    """The documented first-scan answer survives when there was never a scan."""
    state = _state_with_prior_file_health({"python": {}})
    state["dimension_scores"] = {}

    _update_objective_health(state, {})

    assert state["dimension_scores"] == {}
    assert state["overall_score"] == 100.0
    assert state["verified_strict_score"] == 100.0


@pytest.mark.parametrize(
    "potentials",
    [None, {}, {"python": {}}, {"python": {"unused": "x"}}, {"python": {"unused": None}}],
)
def test_every_empty_potential_spelling_reaches_the_carry_path(potentials):
    """Exit 1 (no mapping) and exit 2 (nothing mergeable) must agree.

    ``None``/``{}`` are exit 1; ``{"python": {}}`` and a corrupt count are
    exit 2, where ``merge_potentials`` drops the unreadable value and leaves
    nothing to score.  All of them must mark the prior dimension carried.
    """
    state = _state_with_prior_file_health(potentials)

    _update_objective_health(state, {})

    assert state["dimension_scores"]["File health"]["carried_forward"] is True
    assert state["dimension_scores"]["File health"]["status"] == "carried_forward"
    assert state["overall_score"] == 40.0


def test_pool_fractions_signature_has_no_dead_weight_parameter():
    """No subjective average means no subjective pool; full coverage is 25/75.

    Coverage scaling replaced the fixed split: the subjective
    share is ``0.75 * assessed_weight / 123``. With the default assessed
    weight of 0 there is no subjective pool (the historical empty-pool
    rule), with no mechanical weight the score is 100% subjective, and
    with the full configured weight assessed the fractions are exactly
    the configured budget.
    """
    assert _pool_fractions(1.0, None) == (1.0, 0.0)
    assert _pool_fractions(1.0, 50.0) == (1.0, 0.0)
    assert _pool_fractions(
        0.0, 50.0, assessed_subjective_weight=123.0
    ) == (0.0, 1.0)
    assert _pool_fractions(
        1.0, 50.0, assessed_subjective_weight=123.0
    ) == (
        MECHANICAL_WEIGHT_FRACTION,
        SUBJECTIVE_WEIGHT_FRACTION,
    )
    assert _pool_fractions(
        1.0, 50.0, assessed_subjective_weight=2.0
    ) == pytest.approx((1.0 - 0.75 * 2.0 / 123.0, 0.75 * 2.0 / 123.0))


def test_save_state_tolerates_a_non_string_scan_path(tmp_path):
    """``_serialize_state`` forwards the persisted scope on every write.

    This is the only test that exercises the real save path; a future caller
    that bypasses ``recompute_stats`` would leave ``status``/``next`` render
    still vulnerable (they pass ``state.get("scan_path")`` straight through,
    which ``issue_in_scan_scope`` now tolerates too).
    """
    state = empty_state()
    state["scan_path"] = 7
    state["work_items"] = {"unused_1": dict(_OPEN_ISSUE["unused_1"])}
    state["potentials"] = {"python": {"unused": 1}}
    state["lang"] = "python"
    path = tmp_path / "state.json"

    save_state(state, path)

    assert state["stats"]["total"] == 1


def test_placeholder_only_assessments_with_zero_checks_preserve_the_prior_aggregate():
    """Kills: a placeholder counted as an assessment, so an empty measurement
    published 100 over a real aggregate."""
    state = empty_state()
    state["potentials"] = {"python": {"unused": 0}}
    state["subjective_assessments"] = {
        "design_coherence": {"score": 50.0, "placeholder": True}
    }
    for key in (
        "overall_score",
        "objective_score",
        "strict_score",
        "verified_strict_score",
    ):
        state[key] = 42.0

    _update_objective_health(state, {})

    assert state["overall_score"] == 42.0
    assert state["objective_score"] == 42.0
    assert state["strict_score"] == 42.0
    assert state["verified_strict_score"] == 42.0


def test_work_items_without_scan_metadata_are_not_a_perfect_score():
    """Kills: 100 published for a document that holds open work but no scan."""
    state = empty_state()
    state["work_items"] = {"unused_1": dict(_OPEN_ISSUE["unused_1"])}

    recompute_stats(state)

    assert state["overall_score"] == 0.0
    assert state["objective_score"] == 0.0
    assert state["strict_score"] == 0.0
    assert state["verified_strict_score"] == 0.0


def test_scalar_dimension_row_is_ignored_by_the_aggregate():
    """Kills: AttributeError on a hand-edited scalar row during recompute."""
    valid = {
        "score": 100.0,
        "strict_score": 100.0,
        "verified_strict_score": 100.0,
        "detectors": {"subjective_assessment": {"weight": 1.0}},
    }

    assert _aggregate_scores(
        {"design_coherence": valid, "security": 5}
    ) == _aggregate_scores({"design_coherence": valid})
