"""Carried-forward dimensions keep their weight but must never look fresh.

A dimension whose detectors did not run this scan is re-inserted from the
previous state so the headline score stays comparable across cycles.  The
value therefore contributes to the aggregate at its recorded weight, which is
only defensible while the per-dimension structure says the value is a
prior-scan one.  These tests freeze both halves of that contract: the mark and
the reconciliation between the aggregate and the breakdown.
"""

from __future__ import annotations

import contextlib
import io

import pytest

from amussis.engine._scoring.results.core import compute_health_score
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.state_integration import _update_objective_health
from amussis.engine._state.schema import empty_state

# A prior cycle that measured File health at 40% over 400 checks.  Its
# detectors are absent from this scan's potentials, so it is carried forward.
_PRIOR_FILE_HEALTH = {
    "score": 40.0,
    "strict": 40.0,
    "verified_strict_score": 40.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {
        "structural": {
            "potential": 400,
            "pass_rate": 0.4,
            "failing": 240,
            "weighted_failures": 240.0,
        }
    },
}

def _state_with_prior_file_health() -> dict:
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}
    return state

def _open_unused_issue() -> dict:
    return {
        "unused_1": {
            "detector": "unused",
            "status": "open",
            "confidence": "high",
            "file": "a.py",
            "zone": "production",
            "tier": 2,
        }
    }

def _entry(breakdown: dict, name: str) -> dict:
    matches = [entry for entry in breakdown["entries"] if entry["name"] == name]
    assert len(matches) == 1, f"{name!r} appears {len(matches)} times in the breakdown"
    return matches[0]

def test_carried_forward_dimension_is_marked_and_stays_at_full_weight():
    state = _state_with_prior_file_health()

    _update_objective_health(state, _open_unused_issue())

    dims = state["dimension_scores"]
    carried = dims["File health"]
    # The per-dimension structure must say the value is not from this scan.
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    # A measured dimension keeps exactly the shape it had before.
    assert "carried_forward" not in dims["Code quality"]
    assert "status" not in dims["Code quality"]

    breakdown = compute_health_breakdown(dims)
    # The headline includes the carried dimension, and the breakdown over the
    # same structure reproduces it: 40 * 2/3 + 99.8 * 1/3.
    assert state["overall_score"] == breakdown["overall_score"] == 59.9
    assert state["strict_score"] == compute_health_breakdown(
        dims,
        score_key="strict",
    )["overall_score"]

    file_health = _entry(breakdown, "File health")
    assert file_health["effective_weight"] == 2.0
    assert file_health["pool_share"] == pytest.approx(2 / 3)
    assert file_health["overall_contribution"] == pytest.approx(40.0 * 2 / 3)
    # A carried 40 at full weight dominates the measured 99.8; excluding the
    # carried dimension would report 99.8 instead.
    assert state["overall_score"] < dims["Code quality"]["score"]

def test_fully_measured_cycle_carries_no_forward_markers():
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}

    _update_objective_health(state, _open_unused_issue())

    for name, data in state["dimension_scores"].items():
        assert "carried_forward" not in data, name
        assert data.get("status") != "carried_forward", name
    assert state["overall_score"] == 99.8
    assert state["overall_score"] == compute_health_breakdown(
        state["dimension_scores"]
    )["overall_score"]
    assert state["score_confidence"]["status"] == "full"

def test_carried_forward_dimension_does_not_inherit_this_scans_coverage():
    state = empty_state()
    # Security runs (and is under-sampled); structural does not run at all, so
    # File health can only come from the prior scan.
    state["potentials"] = {"python": {"security": 10}}
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}
    state["scan_coverage"] = {
        "python": {
            "detectors": {
                "security": {
                    "status": "reduced",
                    "confidence": 0.6,
                    "summary": "bandit missing",
                    "impact": "Security checks are under-sampled.",
                    "remediation": "Install bandit.",
                },
                "structural": {
                    "status": "reduced",
                    "confidence": 0.6,
                    "summary": "structural scan skipped",
                    "impact": "File health is under-sampled.",
                    "remediation": "Re-run without --skip-slow.",
                },
            }
        }
    }

    _update_objective_health(state, {})

    dims = state["dimension_scores"]
    measured = dims["Security"]
    assert measured["coverage_status"] == "reduced"
    assert measured["coverage_confidence"] == 0.6

    carried = dims["File health"]
    assert carried["carried_forward"] is True
    # This scan did not measure File health, so it must not wear this scan's
    # coverage confidence nor be listed as a dimension the scan measured.
    assert "coverage_status" not in carried
    assert "coverage_confidence" not in carried
    assert "coverage_impacts" not in carried
    assert state["score_confidence"]["dimensions"] == ["Security"]

def test_a_prior_scans_coverage_metadata_is_stripped_on_every_carry_path():
    """Both carry paths must agree: a carried value has no coverage story.

    The "scan measured nothing at all" branch re-inserts every prior dimension
    through ``_carry_prior_mechanical_dimensions`` instead of
    ``_materialize_dimension_scores``.  That branch skipped the coverage strip,
    so a carried dimension kept the *prior* scan's ``coverage_status`` /
    ``coverage_confidence`` / ``coverage_impacts`` and persisted a payload that
    claimed ``status: "carried_forward"`` and ``coverage_status: "partial"`` at
    once — "this scan under-sampled me" and "this scan did not measure me" in
    the same record.  The strip belongs in the constructor the two paths share,
    so neither can drift from the other.
    """
    state = empty_state()
    # Non-empty potentials so the scorer does not early-return, but every
    # count is zero: nothing this scan could measure, so the no-active-checks
    # branch owns the carry.  No issues, so ``_synthesize_denominators`` cannot
    # invent dimensions on top of it.
    state["potentials"] = {"python": {"unused": 0}}
    state["dimension_scores"] = {
        "File health": {
            **_PRIOR_FILE_HEALTH,
            "coverage_status": "partial",
            "coverage_confidence": 0.5,
            "coverage_impacts": [
                {"detector": "structural", "impact": "partial"}
            ],
        }
    }

    _update_objective_health(state, {})

    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["score"] == 40.0
    # The prior scan's coverage metadata describes a scan this one is not, and
    # nothing downstream can tell it apart from "this scan measured me at
    # partial coverage".
    assert "coverage_status" not in carried
    assert "coverage_confidence" not in carried
    assert "coverage_impacts" not in carried

def test_scorecard_marks_the_carried_dimension_while_the_headline_counts_it():
    from amussis.app.commands.scan.reporting.dimensions import (
        scorecard_dimension_entries,
    )

    state = _state_with_prior_file_health()
    _update_objective_health(state, _open_unused_issue())

    entries = {entry["name"]: entry for entry in scorecard_dimension_entries(state)}
    assert entries["File health"]["carried_forward"] is True
    assert entries["File health"]["score"] == 40.0
    assert entries["Code quality"]["carried_forward"] is False
    # The user-visible row and the headline agree about which value it is.
    assert state["overall_score"] == 59.9

def test_sparse_prior_entry_stays_renderable_at_the_same_weight():
    """A carried entry must be as complete as a fresh one for its consumers.

    ``compute_health_breakdown`` recovers ``checks`` from detector potentials,
    so a sparse prior payload still scores correctly — but ``status``'s
    dimension table indexes ``data["checks"]`` directly and raised
    ``KeyError: 'checks'`` on the same entry, i.e. the headline counted a
    dimension the table could not draw.
    """
    from amussis.app.commands.status.render_dimensions import (
        render_objective_dimensions,
    )

    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "detectors": {
                "structural": {
                    "potential": 400,
                    "pass_rate": 0.4,
                    "failing": 240,
                    "weighted_failures": 240.0,
                }
            },
        }
    }

    _update_objective_health(state, _open_unused_issue())

    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["checks"] == 400
    # Recovering the count must not move the weight it already implied.
    breakdown = compute_health_breakdown(state["dimension_scores"])
    file_health = _entry(breakdown, "File health")
    assert file_health["checks"] == 400.0
    assert file_health["effective_weight"] == 2.0
    assert state["overall_score"] == breakdown["overall_score"] == 59.9
    render_objective_dimensions(
        state["dimension_scores"],
        lowest_name=None,
        bar_len=5,
    )

def test_corrupt_prior_detector_payload_does_not_crash_the_carry():
    """A persisted ``detectors`` value can be any JSON, including ``null``.

    The carry loop tested membership in that value, so a ``null`` raised
    ``TypeError`` out of ``_update_objective_health`` — i.e. out of the scan's
    own state update, not just a render. Non-mapping entries inside the map are
    dropped for the same reason: ``compute_score_impact`` indexes
    ``meta["weighted_failures"]`` on every entry it finds.
    """
    from amussis.engine._scoring.results.impact import compute_score_impact

    for detectors in (None, [], "structural", 7, {"structural": "nope"}):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": 40.0,
                "checks": 400,
                "detectors": detectors,
                "strict_detectors": detectors,
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["carried_forward"] is True
        assert carried["detectors"] == {}
        assert "strict_detectors" not in carried
        # The sample size came from ``checks``, so the weight is untouched.
        assert carried["checks"] == 400
        assert _entry(compute_health_breakdown(state["dimension_scores"]), "File health")[
            "effective_weight"
        ] == 2.0
        assert state["overall_score"] == 59.9
        compute_score_impact(
            state["dimension_scores"],
            {"unused": 10},
            "unused",
            issues_to_fix=1,
        )

def test_non_numeric_prior_score_reads_the_same_on_every_surface():
    """A persisted score is a number or it is not a measurement.

    The payload used to copy whatever it found while the aggregate called
    ``float()`` and ``status``'s focus line called ``_score()``, whose default is
    100.0 — so a persisted ``"40"`` read as ``"40"`` in the payload, 40.0 in the
    aggregate and 100.0 in the focus line, and a ``null`` crashed the aggregate
    (i.e. the scan). All three now agree, and the weight the entry already
    implied is unchanged.

    A *numeric string* is a measurement (a legacy or hand-edited file stores
    ``"40"`` where the schema says ``float``), so it carries as 40.0. Everything
    that is not a number at all reads the field's documented absent default.
    """
    from amussis.app.commands.status.render import _score as focus_score

    for raw in (None, True, {}, [], "abc", "", float("nan"), float("inf")):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": raw,
                "strict": raw,
                "verified_strict_score": raw,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["score"] == 0.0
        assert carried["strict"] == 0.0
        assert carried["verified_strict_score"] == 0.0
        assert isinstance(carried["score"], float)
        # Same sample size, so the same weight: only the score was unreadable.
        assert carried["checks"] == 400
        breakdown = compute_health_breakdown(state["dimension_scores"])
        assert _entry(breakdown, "File health")["effective_weight"] == 2.0
        assert state["overall_score"] == breakdown["overall_score"]
        # The surfaces that read the field directly agree with the aggregate.
        assert focus_score(carried["score"]) == 0.0

    # A numeric string is a measurement, not junk: it carries as 40.0 and every
    # surface agrees on that number.
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": "40",
            "strict": "40",
            "verified_strict_score": "40",
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        }
    }

    _update_objective_health(state, _open_unused_issue())

    carried = state["dimension_scores"]["File health"]
    assert carried["score"] == 40.0
    assert carried["strict"] == 40.0
    assert carried["verified_strict_score"] == 40.0
    assert focus_score(carried["score"]) == 40.0
    assert _entry(compute_health_breakdown(state["dimension_scores"]), "File health")[
        "effective_weight"
    ] == 2.0

def test_valid_numeric_prior_score_is_carried_unchanged():
    """Normalizing must not move a readable score."""
    for raw, expected in ((40, 40.0), (40.5, 40.5), (0.0, 0.0), (100, 100.0)):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": raw,
                "strict": raw,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["score"] == expected
        assert carried["strict"] == expected
        # The prior entry never recorded ``verified_strict_score``, so the
        # payload does not invent one: the aggregate's own fallback chain
        # resolves an absent key to the lenient score.
        assert "verified_strict_score" not in carried
        assert (
            compute_health_score(
                {"File health": carried}, score_key="verified_strict_score"
            )
            == expected
        )
        assert carried["checks"] == 400

def test_unreadable_prior_count_is_dropped_not_zeroed():
    """A count nobody can read must not be printed as a confident zero.

    ``scan``'s scorecard did ``int(data.get("failing", 0))`` on whatever the
    carried payload held, so a persisted ``"abc"``/``null`` raised ``ValueError``
    / ``TypeError`` out of the scorecard and a ``-5`` silently printed as 0
    failing items. The payload drops the key instead, which lets each reader
    apply its own absent-field rule: the scorecard reads 0 (its documented
    default) and ``status``'s focus line reports the count as unknown rather
    than "fix 0 items".
    """
    from amussis.app.commands.scan.reporting.dimensions import (
        scorecard_dimension_entries,
    )
    from amussis.app.commands.status.render import _lowest_focus_context

    for raw in ("abc", None, {}, [], float("nan"), -5):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": 40.0,
                "checks": 400,
                "failing": raw,
                "strict_failing": raw,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert "failing" not in carried
        assert "strict_failing" not in carried
        assert carried["carried_forward"] is True
        entries = {entry["name"]: entry for entry in scorecard_dimension_entries(state)}
        # The scorecard entry is a separate layer from the payload: the payload
        # drops the key, and the entry reports "unknown" rather than collapsing
        # it to a confident 0. (This assertion used to expect 0 — it encoded the
        # fabricated-zero behaviour this test exists to forbid.)
        assert entries["File health"]["failing"] is None
        assert entries["File health"]["score"] == 40.0
        context = _lowest_focus_context("File health", state["dimension_scores"], [])
        assert context.failing is None
        assert state["overall_score"] == 59.9

def test_readable_prior_count_is_carried_as_an_int():
    """A count that *is* a number survives, including a legacy numeric string."""
    for raw, expected in ((3, 3), ("3", 3), (3.0, 3), ("0", 0)):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": 40.0,
                "checks": 400,
                "failing": raw,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["failing"] == expected
        assert isinstance(carried["failing"], int)

def test_unknowable_sample_size_keeps_the_dimension_visible():
    """An unreadable check count must not make the carried row disappear.

    ``scorecard_dimensions._has_scored_data`` hides a dimension whose ``checks``
    is *absent* ("no evidence") and keeps one whose ``checks`` is present but
    unreadable ("evidence of unknown size"), so writing ``0.0`` for an
    unrecoverable count made the carried dimension vanish from the scan
    scorecard while the value still sat in the state — the headline then read
    99.8 with nothing on screen mentioning the 40% dimension. The payload now
    keeps the unreadable value when neither it nor the detector potentials can
    supply a count, and still recovers it when the potentials can.
    """
    from amussis.app.commands.scan.reporting.dimensions import (
        scorecard_dimension_entries,
    )
    from amussis.app.commands.status.render_dimensions import (
        render_objective_dimensions,
    )

    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "checks": "x",
            "detectors": {"structural": {"potential": "x"}},
        }
    }

    _update_objective_health(state, _open_unused_issue())

    carried = state["dimension_scores"]["File health"]
    assert carried["checks"] == "x"  # preserved as unknown, not zeroed
    entries = {entry["name"]: entry for entry in scorecard_dimension_entries(state)}
    assert "File health" in entries
    assert entries["File health"]["carried_forward"] is True
    assert entries["File health"]["score"] == 40.0
    # Renderers must survive the unreadable count rather than raise on it.
    render_objective_dimensions(
        state["dimension_scores"],
        lowest_name=None,
        bar_len=5,
    )

def test_recoverable_sample_size_wins_over_an_unreadable_count():
    """Potentials are evidence: when they yield a count, it replaces the junk."""
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "checks": "x",
            "detectors": {"structural": {"potential": 400}},
        }
    }

    _update_objective_health(state, _open_unused_issue())

    carried = state["dimension_scores"]["File health"]
    assert carried["checks"] == 400
    # And the recovered count puts the dimension back at full weight.
    assert state["overall_score"] == 59.9

def test_unmeasured_cycle_carries_prior_scores_instead_of_fabricating_perfect():
    """A scan with no denominator anywhere must not report 100.

    Every detector reporting a zero denominator means nothing was measured, not
    that nothing was wrong. The "no active checks" branch used to wipe
    ``dimension_scores`` and write 100 to all four aggregates, so a carried 40%
    dimension vanished and the headline claimed perfection — measuring less
    raising the score, with an empty breakdown to hide it.
    """
    state = empty_state()
    state["potentials"] = {"python": {"unused": 0}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "checks": 400,
            "failing": 9,
            "detectors": {"structural": {"potential": 400}},
        }
    }

    _update_objective_health(state, {})

    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["score"] == 40.0
    breakdown = compute_health_breakdown(state["dimension_scores"])
    assert state["overall_score"] == breakdown["overall_score"]
    assert state["overall_score"] == 40.0
    assert state["strict_score"] != 100.0

def test_first_scan_with_no_denominators_still_reads_perfect():
    """The documented perfect-score result survives when there is nothing to carry."""
    state = empty_state()
    state["potentials"] = {"python": {"unused": 0}}

    _update_objective_health(state, {})

    assert state["dimension_scores"] == {}
    assert state["overall_score"] == 100.0
    assert state["objective_score"] == 100.0
    assert state["strict_score"] == 100.0
    assert state["verified_strict_score"] == 100.0

def test_negative_check_count_recovers_the_real_sample_size():
    """A negative count is not a sample size; the potentials still know it.

    ``max(0.0, -5)`` wrote a zero count, which the aggregate reads as no sample
    at all: the carried 40% dimension went weightless, vanished from the
    scorecard, and the headline read 99.8 instead of 59.9 — corrupt evidence
    discarding evidence that was still readable.
    """
    from amussis.app.commands.scan.reporting.dimensions import (
        scorecard_dimension_entries,
    )

    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "checks": -5,
            "detectors": {"structural": {"potential": 400}},
        }
    }

    _update_objective_health(state, _open_unused_issue())

    carried = state["dimension_scores"]["File health"]
    assert carried["checks"] == 400
    assert state["overall_score"] == 59.9
    assert "File health" in {e["name"] for e in scorecard_dimension_entries(state)}

def test_out_of_domain_prior_score_is_indistinguishable_from_absent():
    """Every corrupt spelling of a score reads the same, and never as perfect.

    ``docs/scoring.md`` promises a score from 0 to 100, and the aggregate turns
    anything outside that into its documented absent default (``0.0``) rather
    than clamping — clamping a ``500`` to ``100.0`` would present a corrupt
    value as a *perfect* dimension, the one number nobody investigates.

    The carried payload must land on that same number, not on a second opinion:
    a carried ``n/a`` next to a breakdown row that counts ``0.0`` is exactly the
    aggregate/breakdown disagreement this mission exists to remove. So ``500``,
    ``-5``, ``100.5``, ``"x"`` and ``None`` all become ``0.0`` here, and the
    entry, the breakdown, the headline and the persisted history agree on it.
    """
    from amussis.app.commands.scan.reporting.dimensions import (
        scorecard_dimension_entries,
    )
    from amussis.app.commands.status.render_dimensions import (
        render_objective_dimensions,
    )
    from amussis.engine._state.merge_history import _scan_score_snapshot

    corrupt = (500, 100.5, -5, -0.5, "x", None, True, {})
    answers = set()
    for raw in corrupt:
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": raw,
                "strict": raw,
                "verified_strict_score": raw,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["score"] == 0.0
        assert carried["strict"] == 0.0
        assert carried["verified_strict_score"] == 0.0
        # Never a ceiling: a corrupt value must not read as a perfect dimension.
        assert carried["score"] != 100.0
        breakdown = compute_health_breakdown(state["dimension_scores"])
        assert state["overall_score"] == breakdown["overall_score"]
        assert 0.0 <= state["overall_score"] <= 100.0
        assert 0.0 <= state["strict_score"] <= 100.0
        answers.add(
            (
                carried["score"],
                state["overall_score"],
                {e["name"]: e["score"] for e in scorecard_dimension_entries(state)}[
                    "File health"
                ],
                _scan_score_snapshot({**state, "stats": {"open": 0}})[
                    "dimension_scores"
                ]["File health"]["score"],
            )
        )

    # One answer for every corrupt spelling, across all four surfaces.
    assert len(answers) == 1

    # A readable score is untouched, including the legacy numeric string.
    for raw, expected in ((40, 40.0), ("40", 40.0), (100, 100.0), (0, 0.0)):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": raw,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }
        _update_objective_health(state, _open_unused_issue())
        assert state["dimension_scores"]["File health"]["score"] == expected

    # And the rendered table never shows a perfect score for a corrupt value.
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 500,
            "strict": 500,
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        }
    }
    _update_objective_health(state, _open_unused_issue())
    rendered = io.StringIO()
    with contextlib.redirect_stdout(rendered):
        render_objective_dimensions(
            state["dimension_scores"],
            lowest_name=None,
            bar_len=5,
        )
    output = rendered.getvalue()
    assert "100.0%" not in output
    assert "500" not in output

def test_corrupt_strict_score_does_not_borrow_the_lenient_score():
    """A corrupt strict value must not be replaced by the higher lenient one.

    Strict is at or below lenient by construction, so falling back to the
    lenient score for an unreadable strict value silently *raises* the strict
    channel: a corrupt field would read as a better-than-real measurement, and
    a carried dimension would answer differently from a measured one holding
    the same data. The domain rule applies instead, and the aggregate lands on
    the same absent default it uses for any other dimension.
    """
    for corrupt in ("x", None, 500, -5, 100.5):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {
            "File health": {
                "score": 40.0,
                "strict": corrupt,
                "verified_strict_score": 10.0,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["strict"] == 0.0
        # The lenient score is untouched, and the verified channel keeps its
        # own readable value.
        assert carried["score"] == 40.0
        assert carried["verified_strict_score"] == 10.0
        # The strict channel the state reports is the one the payload resolves
        # to, not an inflated one.
        assert state["strict_score"] == compute_health_score(
            state["dimension_scores"], score_key="strict"
        )
        assert state["strict_score"] < state["overall_score"]

    # A readable strict value is carried unchanged.
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "strict": 20.0,
            "verified_strict_score": 10.0,
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        }
    }
    _update_objective_health(state, _open_unused_issue())
    carried = state["dimension_scores"]["File health"]
    assert (carried["strict"], carried["verified_strict_score"]) == (20.0, 10.0)

def test_the_mark_survives_a_state_round_trip(tmp_path):
    """The disclosure must outlive the process, or a restart hides it again.

    A carried value is persisted like any other dimension.  If the mark were
    dropped on save (or stripped as an unknown key on load) the next command
    would render a prior-scan score as a fresh measurement — the exact failure
    this contract exists to prevent, just deferred by one restart.
    """
    from amussis.engine._state.persistence import load_state, save_state

    state = _state_with_prior_file_health()
    # The real flow keeps the scan's issues in the state, and ``save_state``
    # re-runs the scoring pass from them.  Leaving them out would let the save
    # recompute a different Code quality than the one measured here, so the
    # fixture models production rather than a hand-built partial state.
    state["work_items"].update(_open_unused_issue())
    _update_objective_health(state, _open_unused_issue())
    assert state["dimension_scores"]["File health"]["carried_forward"] is True
    measured_overall = state["overall_score"]

    path = tmp_path / "state.json"
    save_state(state, path)
    loaded = load_state(path)

    carried = loaded["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["score"] == 40.0
    # Saving must not change the score the user was just shown.
    assert loaded["overall_score"] == measured_overall
    # And the reloaded state still reconciles.
    assert loaded["overall_score"] == compute_health_breakdown(
        loaded["dimension_scores"]
    )["overall_score"]

def test_repeated_carries_are_idempotent():
    """A second unmeasured cycle must not drift the score or drop the mark.

    The carry reads the state it just wrote, so a bug here compounds silently:
    each cycle could re-coerce, re-round or strip the mark, and the damage
    would only show up after a few scans.
    """
    state = _state_with_prior_file_health()

    seen = []
    for _ in range(4):
        _update_objective_health(state, _open_unused_issue())
        carried = state["dimension_scores"]["File health"]
        seen.append((carried["score"], carried["checks"], state["overall_score"]))
        assert carried["carried_forward"] is True
        assert carried["status"] == "carried_forward"
        assert state["overall_score"] == compute_health_breakdown(
            state["dimension_scores"]
        )["overall_score"]

    assert seen == [(40.0, 400, 59.9)] * 4

def test_a_recovered_count_is_written_as_an_int_not_a_float():
    """A count recovered from the potentials must not be a float.

    ``_carried_forward_checks`` sums ``coerce_number`` results, so it returns a
    float.  Left unnormalised, the first carry wrote ``400.0`` and any second
    application — which is routine, because ``save_state`` re-runs the carry
    through ``normalize_and_repair`` — rewrote it as ``400``.  A count is an
    integer by contract, so it must be one from the first write.
    """
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    # No readable ``checks``; the count can only come from the detector potential.
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "strict": 40.0,
            "checks": "x",
            "detectors": {"structural": {"potential": 400}},
        }
    }

    _update_objective_health(state, _open_unused_issue())

    checks = state["dimension_scores"]["File health"]["checks"]
    assert checks == 400
    assert isinstance(checks, int), f"recovered count is {type(checks).__name__}, not int"
    # And a second application changes nothing.
    _update_objective_health(state, _open_unused_issue())
    assert state["dimension_scores"]["File health"]["checks"] == 400

    # A genuinely fractional potential is not truncated to an int.
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {
            "score": 40.0,
            "strict": 40.0,
            "checks": "x",
            "detectors": {"structural": {"potential": 400.5}},
        }
    }
    _update_objective_health(state, _open_unused_issue())
    assert state["dimension_scores"]["File health"]["checks"] == 400.5

def test_a_carried_dimension_with_no_sample_size_stays_visible():
    """A carried dimension must never vanish from the scorecard.

    ``_has_scored_data`` reads an *absent* count as "no evidence" (row hidden)
    and a *present but unreadable* one as "evidence of unknown size" (row kept,
    ``n/a``).  A sparse prior payload has no count at all, so leaving the key
    absent dropped the row while the dimension still contributed zero weight —
    the user saw a headline with no line explaining it and no way to learn a
    prior value existed.
    """
    from amussis.engine.planning.scorecard_dimensions import _has_scored_data

    for prior in (
        {"score": 40.0, "detectors": {}},          # no count key at all
        {"score": 40.0, "detectors": None},        # no count, unreadable detectors
        {"score": 40.0, "checks": -5, "detectors": {}},  # negative, unrecoverable
    ):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 400}}
        state["dimension_scores"] = {"File health": dict(prior)}

        _update_objective_health(state, _open_unused_issue())

        carried = state["dimension_scores"]["File health"]
        assert carried["carried_forward"] is True
        # The count is still honestly unknown, but the row survives.
        assert carried.get("checks") is None, carried
        assert _has_scored_data(carried) is True

    # A count the potentials *can* supply is recovered and the weight is real.
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {
        "File health": {"score": 40.0, "detectors": {"structural": {"potential": 400}}}
    }
    _update_objective_health(state, _open_unused_issue())
    carried = state["dimension_scores"]["File health"]
    assert carried["checks"] == 400
    # The recovered weight keeps the carried value in the headline.
    assert state["overall_score"] == 59.9

# --- Synthesized denominators: the promise is "never 100", not "exactly 0%" ---
#
# These two tests pin behaviour that is already correct, so they pass against
# the pre-fix tree — the defect they guard was in prose, not in code.  They are
# characterization tests: ``_synthesize_denominators``' docstring claimed a
# check-based detector "scores exactly 0%", which held only for high-confidence
# findings.  The fix was to correct the docstring, and these tests exist so a
# later reader cannot "fix" the prose by changing the code to force 0% and
# thereby bypass the confidence weighting the numerator gets everywhere else.

@pytest.mark.parametrize(
    ("confidence", "expected_pct"),
    [
        (None, 30.0),        # absent confidence is medium (0.7) everywhere else
        ("medium", 30.0),
        ("high", 0.0),       # the only weight that actually reaches 0%
        ("low", 70.0),
    ],
)
def test_a_synthesized_denominator_never_claims_a_perfect_score(confidence, expected_pct):
    state = empty_state()
    state["potentials"] = {"python": {"unused": 0}}
    issue = {
        "detector": "unused",
        "status": "open",
        "file": "a.py",
        "zone": "production",
        "tier": 2,
    }
    if confidence is not None:
        issue["confidence"] = confidence

    _update_objective_health(state, {"unused_1": issue})

    payload = state["dimension_scores"]["Code quality"]["detectors"]["unused"]
    assert payload["potential"] == 1
    # The guarantee that holds for every confidence weight.
    assert payload["pass_rate"] < 1.0
    assert payload["pass_rate"] * 100 == pytest.approx(expected_pct)

def test_the_synthesized_score_does_not_depend_on_the_finding_count():
    """``1 - mean(w)``, not "N failing out of at least N".

    A reader of the old docstring would predict that more findings push the
    rate toward 0%.  They do not: the substituted denominator grows with the
    numerator, so the rate is scale-free — 1, 10 and 1000 default-confidence
    findings all report 30%.
    """
    rates = []
    for count in (1, 10, 1000):
        state = empty_state()
        state["potentials"] = {"python": {"unused": 0}}
        issues = {
            f"unused_{index}": {
                "detector": "unused",
                "status": "open",
                "file": "a.py",
                "zone": "production",
                "tier": 2,
            }
            for index in range(count)
        }

        _update_objective_health(state, issues)

        payload = state["dimension_scores"]["Code quality"]["detectors"]["unused"]
        assert payload["potential"] == count
        rates.append(payload["pass_rate"])

    assert rates == pytest.approx([0.3, 0.3, 0.3])

