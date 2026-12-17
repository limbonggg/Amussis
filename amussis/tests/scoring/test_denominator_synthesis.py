"""Denominator-synthesis regressions.

Three defects in the step that decides which detectors get a score at all:

* a scoring-excluded potential (``stale_wontfix``, ``review``,
  ``concerns``, ...) gated the whole computation, so the same findings scored
  100 or 25 depending on whether an unscored potential was non-zero.
* the synthesis counted only *unresolved* findings, but ``strict`` scores
  ``wontfix``/``auto_resolved`` as failures: a wontfix-only detector with no
  scan denominator contributed nothing to strict.
* the synthesis ignored the detector's zone policy, so a file-based
  detector with findings only in test/vendor zones got a denominator with zero
  failures — a 100% pass rate that diluted real failures in sibling detectors.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.state_integration import (
    _active_findings_by_detector,
    _synthesize_denominators,
    recompute_stats,
)
from amussis.engine.contracts.issues import SCORING_EXCLUDED_DETECTORS
from amussis.engine._state.schema import empty_state

_MISSING = object()

def _item(
    item_id: str,
    *,
    detector: str = "unused",
    status: str = "open",
    file: str = "a.py",
    zone: object = "production",
    detail: object = _MISSING,
    confidence: object = "high",
) -> dict:
    item = {
        "id": item_id,
        "detector": detector,
        "tier": 2,
        "status": status,
        "file": file,
        "confidence": confidence,
        "summary": "s",
    }
    if zone is not None:
        item["zone"] = zone
    if detail is not _MISSING:
        item["detail"] = detail
    return item

def _scored(
    potentials: dict,
    items: tuple[dict, ...] = (),
    *,
    assessments: dict | None = None,
) -> dict:
    """Run the real recompute path over a state carrying the given inputs."""
    state = empty_state()
    state["potentials"] = potentials
    state["work_items"] = {item["id"]: item for item in items}
    if assessments is not None:
        state["subjective_assessments"] = assessments
    recompute_stats(state)
    return state

def _scores(state: dict) -> dict[str, float]:
    return {
        "overall": state["overall_score"],
        "strict": state["strict_score"],
        "objective": state["objective_score"],
        "verified_strict": state["verified_strict_score"],
    }

def _subjective_meta(state: dict) -> dict[str, dict]:
    """Every rendered subjective dimension, keyed by its dimension key."""
    return {
        data["detectors"]["subjective_assessment"]["dimension_key"]: data[
            "detectors"
        ]["subjective_assessment"]
        for data in state["dimension_scores"].values()
        if "subjective_assessment" in data.get("detectors", {})
    }

def _subjective_keys(state: dict) -> set[str]:
    """Subjective dimensions that carry evidence and therefore weight."""
    return {
        key for key, meta in _subjective_meta(state).items() if not meta["placeholder"]
    }


def _detector_payload(state: dict, detector: str) -> dict:
    matches = [
        data["detectors"][detector]
        for data in state["dimension_scores"].values()
        if detector in data.get("detectors", {})
    ]
    assert len(matches) == 1, f"{detector} appears in {len(matches)} dimensions"
    return matches[0]


def test_excluded_potential_cannot_flip_the_score_branch():
    """Only-excluded vs. excluded+real potentials must not move the score.

    Before: the first input took the perfect-score branch (100/100) and the
    second ran the full computation, where the 20 unassessed subjective
    dimensions were appended at 0 and capped the score at 25.0.
    """
    only_excluded = _scored({"python": {"stale_wontfix": 3}})
    with_real = _scored({"python": {"stale_wontfix": 3, "dupes": 50}})

    assert _scores(only_excluded) == _scores(with_real)
    assert with_real["overall_score"] == 100.0

def test_scoring_excluded_detectors_never_gate_the_score():
    """Every scoring-excluded detector is invisible to the gate."""
    for detector in sorted(SCORING_EXCLUDED_DETECTORS):
        state = _scored({"python": {detector: 5}})
        assert state["dimension_scores"] == {}, detector
        assert state["overall_score"] == 100.0, detector

def test_unassessed_subjective_dimensions_are_not_scored():
    """The computed branch applies the same rule as the perfect-score branch.

    Nothing is assessed, so no subjective dimension carries weight and the
    mechanical result stands: 100 for a detector with no findings. The
    dimensions are still rendered as unscored placeholders — the review queue
    reads them to know what still needs review — but a placeholder weighs 0, so
    it cannot drag the score. Before, the 20 placeholders carried full weight at
    score 0 and the same clean scan scored 25.
    """
    state = _scored({"python": {"dupes": 50}})

    assert _subjective_keys(state) == set()
    assert state["overall_score"] == 100.0
    meta = _subjective_meta(state)
    assert meta, "unassessed dimensions must stay visible to the review queue"
    assert all(m["placeholder"] for m in meta.values())
    assert all(m["configured_weight"] == 0.0 for m in meta.values())

def test_unassessed_dimensions_remain_queued_for_review():
    """Excluding a dimension from the score must not hide it from the queue."""
    from amussis.engine._plan.policy.stale import current_unscored_ids
    from amussis.base.text_utils import slugify

    state = _scored({"python": {"dupes": 50}})

    assert current_unscored_ids(state) == {
        f"subjective::{slugify(key)}" for key in _subjective_meta(state)
    }

def test_partially_assessed_state_still_queues_the_unassessed_dimensions():
    """A single reviewed dimension must not make the rest look scored.

    Real writer path: ``recompute_stats`` materializes one ``dimension_scores``
    entry per default subjective dimension, flagging every unassessed one as a
    placeholder, while ``subjective_assessments`` holds only the reviewed
    payload. ``current_unscored_ids`` must read both sources, or the plan never
    queues the initial review for the dimensions nobody has reviewed.
    """
    from amussis.engine._plan.policy.stale import current_unscored_ids
    from amussis.base.text_utils import slugify

    state = _scored(
        {"python": {"dupes": 50}},
        assessments={"naming_quality": {"score": 80}},
    )
    meta = _subjective_meta(state)
    expected = {
        f"subjective::{slugify(key)}" for key, m in meta.items() if m["placeholder"]
    }

    assert "naming_quality" not in {
        key for key, m in meta.items() if m["placeholder"]
    }
    assert len(expected) == len(meta) - 1
    assert current_unscored_ids(state) == expected

def test_assessed_dimensions_are_the_whole_subjective_pool():
    """An assessed dimension forms the pool; unassessed ones stay out.

    The pool's *share* of the headline is scaled by the assessed
    weight fraction (naming_quality is 2/123, so ~1.2% of the headline),
    while the pool average itself still renormalizes over assessed
    dimensions only. The headline therefore moves only slightly from the
    mechanical 100, not to the old full-budget 85.
    """
    state = _scored(
        {"python": {"dupes": 50}},
        assessments={"naming_quality": {"score": 80}},
    )

    assert _subjective_keys(state) == {"naming_quality"}
    assert state["overall_score"] == 99.8

def test_assessed_at_zero_still_counts():
    """Explicit zero is evidence; absence is not.

    Guards the rule from being implemented as "drop dimensions that score 0",
    which would silently ignore a review that rated a dimension at 0. A
    single weight-2 zero costs only its coverage-scaled share (~1.2
    points), but it still counts: the row carries weight and the headline
    moves, where an absent assessment would leave it at 100.
    """
    state = _scored(
        {"python": {"dupes": 50}},
        assessments={"naming_quality": {"score": 0}},
    )

    assert _subjective_keys(state) == {"naming_quality"}
    assert state["overall_score"] == 98.8

def test_assessment_key_outside_the_scorecard_is_not_scored():
    """Assessment keys come from review payloads, so the scorecard is a whitelist.

    Without the intersection a stray key became a scored dimension and moved the
    overall score on its own.
    """
    state = empty_state()
    state["potentials"] = {"python": {"dupes": 50}}
    state["lang_capabilities"] = {"python": {}}
    state["subjective_assessments"] = {
        "naming_quality": {"score": 80},
        "totally_made_up": {"score": 0},
    }
    recompute_stats(state)

    assert _subjective_keys(state) == {"naming_quality"}
    assert state["overall_score"] == 99.8


@pytest.mark.parametrize("status", ["wontfix", "auto_resolved"])
def test_strict_failure_statuses_get_a_synthesized_denominator(status):
    """wontfix/auto_resolved fail strict, so strict must have a denominator.

    Before: the synthesis used ``resolved_statuses()``, so these findings
    produced no denominator; ``compute_score_bundle`` skipped the detector and
    the strict failure vanished.
    """
    state = _scored(
        {"python": {"dupes": 0}},
        (_item("a", detector="dupes", status=status),),
    )

    assert state["scoring_integrity"]["unscored_detectors"] == {"dupes": 1}
    duplication = state["dimension_scores"]["Duplication"]
    assert duplication["detectors"]["dupes"]["potential"] == 1

    pass_rate, failing, weighted = detector_stats_by_mode(
        "dupes",
        state["work_items"],
        duplication["detectors"]["dupes"]["potential"],
    )["strict"]
    assert (pass_rate, failing, weighted) == (0.0, 1, 1.0)
    assert state["strict_score"] == 0.0

def test_synthesize_denominators_recognizes_wontfix_findings():
    """A wontfix finding is counted debt and gets the constant lower bound."""
    merged, synthesized = _synthesize_denominators(
        {"dupes": 0},
        {"a": _item("a", detector="dupes", status="wontfix")},
    )

    assert merged == {"dupes": 1}
    assert synthesized == {"dupes": 1}

@pytest.mark.parametrize("status", ["fixed", "false_positive"])
def test_verified_only_resolutions_synthesize(status):
    """Unverified resolutions are strict-channel debt and need a denominator.

    ``is_failure(issue, "strict")`` charges a ``fixed``/
    ``false_positive`` record until a scan corroborates it, so the synthesis
    (which keys on ``is_failure`` across all three modes) counts it: without
    a denominator the detector is skipped in every channel and strict
    reads a perfect 100 over unattested debt. A *scan-corroborated*
    resolution passes both strict channels and synthesizes nothing — see
    ``test_scan_corroborated_resolution_does_not_synthesize`` in
    ``test_channel_correctness.py``.
    """
    state = _scored(
        {"python": {"dupes": 0}},
        (_item("a", detector="dupes", status=status),),
    )

    assert state["scoring_integrity"]["unscored_detectors"] == {"dupes": 1}
    assert state["verified_strict_score"] < 100.0
    assert state["overall_score"] == 100.0
    assert state["strict_score"] == state["verified_strict_score"]

@pytest.mark.parametrize("status", ["open", "wontfix", "fixed", "false_positive"])
def test_suppressed_strict_debt_synthesizes(status):
    """Suppressed findings that strict charges still need a denominator."""
    suppressed = _item("b", detector="dupes", status=status)
    suppressed["suppressed"] = True
    state = _scored({"python": {"dupes": 0}}, (suppressed,))

    assert state["scoring_integrity"]["degraded"] is True
    assert state["scoring_integrity"]["unscored_detectors"] == {"dupes": 1}
    assert state["strict_score"] == state["verified_strict_score"] < 100.0


def test_suppressed_corroborated_resolution_does_not_synthesize():
    suppressed = _item("b", detector="dupes", status="fixed")
    suppressed["suppressed"] = True
    suppressed["resolution_attestation"] = {"scan_verified": True}
    state = _scored({"python": {"dupes": 0}}, (suppressed,))

    assert state["scoring_integrity"]["degraded"] is False
    assert state["strict_score"] == 100.0
    assert state["verified_strict_score"] == 100.0


def test_excluded_zone_findings_do_not_synthesize_a_denominator():
    """A detector with only test-zone findings contributes no checks.

    Synthesizing a denominator with zero failures would fabricate a 100% pass
    rate that also diluted real failures in the same dimension.
    """
    state = _scored(
        {"python": {"smells": 0}},
        (_item("a", detector="smells", zone="test", file="t.py"),),
    )

    assert state["dimension_scores"] == {}
    assert state["scoring_integrity"]["degraded"] is False

def test_excluded_zone_detector_does_not_dilute_a_real_failure():
    """The synthetic 100% must not raise the score of a real failure."""
    state = _scored(
        {"python": {"smells": 0, "unused": 10}},
        (
            _item("a", detector="smells", zone="test", file="t.py"),
            _item("b", detector="unused", zone="production", file="s.py"),
        ),
    )

    quality = state["dimension_scores"]["Code quality"]
    assert quality["checks"] == 10
    assert quality["failing"] == 1
    assert quality["score"] == 90.0

def test_zone_policy_excludes_test_zone_findings_from_scoring():
    """Only in-scope findings reach the numerator of a synthesized detector."""
    state = _scored(
        {"python": {"smells": 0}},
        (
            _item("a", detector="smells", zone="test", file="t.py"),
            _item("b", detector="smells", zone="production", file="p.py"),
        ),
    )

    smells = state["dimension_scores"]["Code quality"]["detectors"]["smells"]
    assert smells["potential"] == 1
    assert smells["failing"] == 1

def test_active_findings_by_detector_skips_excluded_zones():
    findings = _active_findings_by_detector(
        {
            "a": _item("a", detector="smells", zone="vendor", file="v.py"),
            "b": _item("b", detector="smells", zone="production", file="p.py"),
            "c": _item("c", detector="unused", zone="production", file="p.py"),
        }
    )

    assert findings == {"smells": (1, 1), "unused": (1, 1)}


@pytest.mark.parametrize("detector", ["unused", "smells", "test_coverage"])
def test_adding_a_finding_of_any_confidence_never_raises_the_synthesized_pass_rate(
    detector,
):
    """More findings must never improve a detector scored on a synthesized denominator.

    The old count/file/loc-weight denominators grew with the findings, so
    adding a lower-confidence finding could raise the pass rate (one high
    finding scored 0%, plus one low finding scored 35%). The constant lower
    bound of 1 leaves only the numerator moving, and it can only grow.
    """
    for base_confidence in ("high", "medium", "low", None):
        baseline = _scored(
            {"python": {detector: 0}},
            (
                _item(
                    "base",
                    detector=detector,
                    file="base.py",
                    confidence=base_confidence,
                ),
            ),
        )
        baseline_payload = _detector_payload(baseline, detector)
        assert baseline_payload["potential"] == 1
        for added_confidence in ("high", "medium", "low", None):
            grown = _scored(
                {"python": {detector: 0}},
                (
                    _item(
                        "base",
                        detector=detector,
                        file="base.py",
                        confidence=base_confidence,
                    ),
                    _item(
                        "added",
                        detector=detector,
                        file="added.py",
                        confidence=added_confidence,
                    ),
                ),
            )
            grown_payload = _detector_payload(grown, detector)
            assert grown_payload["potential"] == 1
            assert grown_payload["pass_rate"] <= baseline_payload["pass_rate"], (
                f"adding a {added_confidence!r} finding to a {detector} detector "
                f"with one {base_confidence!r} finding raised the pass rate: "
                f"{baseline_payload['pass_rate']} -> {grown_payload['pass_rate']}"
            )


def test_null_detail_does_not_crash_scoring():
    """``"detail": null`` survives schema repair and used to raise AttributeError."""
    state = _scored(
        {"python": {"test_coverage": 100}},
        (_item("a", detector="test_coverage", detail=None),),
    )

    health = state["dimension_scores"]["Test health"]
    assert health["checks"] == 100
    assert health["failing"] == 1
    assert health["score"] == 99.0

def test_string_loc_weight_is_coerced_not_multiplied():
    """A numeric string weight used to raise TypeError mid-arithmetic."""
    state = _scored(
        {"python": {"test_coverage": 100}},
        (_item("a", detector="test_coverage", detail={"loc_weight": "2.5"}),),
    )

    assert state["dimension_scores"]["Test health"]["score"] == 97.5

@pytest.mark.parametrize("loc_weight", ["heavy", None, True, -3, float("nan")])
def test_invalid_loc_weight_falls_back_to_neutral(loc_weight):
    state = _scored(
        {"python": {"test_coverage": 100}},
        (_item("a", detector="test_coverage", detail={"loc_weight": loc_weight}),),
    )

    assert state["dimension_scores"]["Test health"]["score"] == 99.0

def test_holistic_issue_with_null_detail_does_not_crash():
    state = _scored(
        {"python": {"smells": 10}},
        (_item("a", detector="smells", file=".", detail=None),),
    )

    quality = state["dimension_scores"]["Code quality"]
    assert quality["checks"] == 10
    assert quality["failing"] == 1

@pytest.mark.parametrize("zone", [["x"], {"zone": "test"}, 7, ""])
def test_unhashable_or_blank_zone_is_treated_as_production(zone):
    """A corrupted zone must not raise, and must not silently exclude."""
    state = _scored(
        {"python": {"unused": 10}},
        (_item("a", detector="unused", zone=zone),),
    )

    quality = state["dimension_scores"]["Code quality"]
    assert quality["failing"] == 1
    assert quality["score"] == 90.0

def test_non_string_confidence_does_not_crash():
    state = _scored(
        {"python": {"unused": 10}},
        (_item("a", detector="unused", confidence=["high"]),),
    )

    quality = state["dimension_scores"]["Code quality"]
    assert quality["failing"] == 1
    assert quality["score"] == 93.0
