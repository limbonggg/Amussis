"""Score-channel regression pins.

Each pin failed on the pre-fix base and passes after its fix. The
documentation pin below passes before and after by design — it pins the
current loc-unit charge in ``docs/scoring.md`` so a future
confidence-folding change must update the pin and the docs deliberately
together.
"""
from __future__ import annotations

import copy

import pytest

from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.results.core import compute_score_bundle
from amussis.engine._scoring.results.health import (
    compute_health_breakdown,
    compute_health_score,
)
from amussis.engine._scoring.results.impact import (
    channel_scoring_view,
    compute_score_impact,
)
from amussis.engine._scoring.state_integration import recompute_stats
from amussis.engine._state.schema import empty_state

_BASE = {"checks": 400, "detectors": {"structural": {"potential": 400}}}


def _item(item_id, *, detector="unused", status="open", confidence="high", **extra):
    item = {
        "id": item_id,
        "detector": detector,
        "tier": 2,
        "status": status,
        "file": "a.py",
        "confidence": confidence,
        "summary": "s",
        "zone": "production",
    }
    item.update(extra)
    return item


def _scored(potentials, items=(), assessments=None):
    state = empty_state()
    state["potentials"] = potentials
    state["work_items"] = {i["id"]: i for i in items}
    if assessments is not None:
        state["subjective_assessments"] = assessments
    recompute_stats(state)
    return state


# ---------------------------------------------------------------- Unverified-resolution denominators

@pytest.mark.parametrize("status", ["fixed", "false_positive"])
def test_unverified_resolution_only_detector_gets_a_denominator(status):
    """An unverified fixed/false_positive is strict debt and needs a denominator.

    The detector published no potential, so without synthesis it was skipped
    in every channel: strict read a perfect 100 with no integrity warning
    even though the strict channels exist to charge exactly these records.
    """
    state = _scored(
        {"python": {"logs": 100}},
        (_item("a", status=status),),
    )
    assert state["scoring_integrity"]["unscored_detectors"] == {"unused": 1}
    assert state["scoring_integrity"]["degraded"] is True
    assert state["verified_strict_score"] < 100.0
    assert state["overall_score"] == 100.0
    assert state["strict_score"] == state["verified_strict_score"]


def test_loc_weighted_verified_only_debt_synthesizes_loc_denominator():
    """The loc-weighted detector synthesizes in its own unit too.

    ``_loc_weight_denominator`` gates on its modes' failure sums and counts
    findings per mode; with ``verified_strict`` in the synthesis modes a
    verified-only ``fixed`` test_coverage finding synthesizes the file's loc
    weight as the denominator and charges the verified channel.
    """
    issue = _item(
        "a",
        detector="test_coverage",
        status="fixed",
        file="src/a.py",
        detail={"loc_weight": 10},
    )
    state = _scored({"python": {"logs": 100}}, (issue,))
    assert state["scoring_integrity"]["unscored_detectors"] == {
        "test_coverage": 10
    }
    assert state["scoring_integrity"]["degraded"] is True
    assert state["verified_strict_score"] < 100.0
    assert state["strict_score"] == state["verified_strict_score"]


def test_scan_corroborated_resolution_does_not_synthesize():
    """A scan-corroborated fixed passes verified, so it is not counted debt."""
    issue = _item(
        "a",
        status="fixed",
        resolution_kind="scan_corroborated",
        resolution_attestation={"scan_verified": True},
    )
    state = _scored({"python": {"logs": 100}}, (issue,))
    assert state["scoring_integrity"]["degraded"] is False
    assert state["verified_strict_score"] == 100.0
    assert state["strict_score"] == 100.0


def test_verified_only_charge_matches_open_sibling_denominator():
    """The verified charge is per-record: a fixed-only detector charges its
    one unverified resolution against its synthesized denominator, and an
    added open sibling charges both records (denominator 2, verified debt 2).
    The point of the fix is that the fixed-only case is charged at all:
    before it read a perfect 100 because no denominator existed."""
    fixed_only = _scored(
        {"python": {"logs": 100}}, (_item("a", status="fixed"),)
    )
    with_open = _scored(
        {"python": {"logs": 100}},
        (_item("a", status="fixed"), _item("b", status="open", file="b.py")),
    )
    # Dimension scores are per-detector means: the clean ``logs`` detector
    # (pass rate 1.0) and the synthesized ``unused`` detector (0.0) mean to
    # 50.0 in both cases — the second record deepens ``unused``'s own rate,
    # which is already saturated, so the mean does not move.
    assert fixed_only["verified_strict_score"] == 50.0
    assert with_open["verified_strict_score"] == 50.0
    assert fixed_only["strict_score"] == fixed_only["verified_strict_score"]
    assert with_open["strict_score"] == with_open["verified_strict_score"]
    assert fixed_only["verified_strict_score"] < 100.0
    assert with_open["scoring_integrity"]["unscored_detectors"] == {"unused": 2}


@pytest.mark.parametrize(
    "status,scan_verified,expected_strict_failing",
    [
        ("open", None, 2),
        ("wontfix", None, 2),
        ("fixed", False, 2),
        ("false_positive", False, 2),
        ("fixed", True, 1),
        ("false_positive", True, 1),
    ],
)
def test_suppressed_findings_count_in_strict_channels_only(
    status, scan_verified, expected_strict_failing
):
    """Suppression alone does not settle strict debt.

    Lenient scoring excludes suppressed findings; strict and verified
    include them and let the evidence predicate decide, so a suppressed
    open/wontfix or unverified resolution still charges both strict
    channels while a scan-corroborated suppressed resolution passes.
    """
    suppressed = _item("b", status=status, file="b.py", suppressed=True)
    if scan_verified is not None:
        suppressed["resolution_attestation"] = {"scan_verified": scan_verified}
    issues = {"a": _item("a"), "b": suppressed}
    stats = detector_stats_by_mode("unused", issues, 10)
    assert stats["strict"][1] == expected_strict_failing
    assert stats["verified_strict"] == stats["strict"]
    assert stats["lenient"][1] == 1

    state = _scored({"python": {"unused": 10}}, tuple(issues.values()))
    assert state["strict_score"] == state["verified_strict_score"]
    assert state["overall_score"] == 90.0
    assert (state["strict_score"] == 80.0) == (expected_strict_failing == 2)


def test_suppressed_only_strict_debt_synthesizes_a_denominator():
    """A detector whose only strict debt is suppressed still gets scored."""
    state = _scored(
        {"python": {"logs": 100}},
        (_item("a", status="wontfix", suppressed=True),),
    )
    assert state["scoring_integrity"]["unscored_detectors"] == {"unused": 1}
    assert state["strict_score"] == state["verified_strict_score"] < 100.0
    assert state["overall_score"] == 100.0


def test_legacy_strict_payload_stays_until_full_recompute():
    """Cached strict channels are not migrated in place.

    A stored payload written before unverified resolutions charged strict
    keeps its old strict value: the rebuild-from-findings refuses it
    because it cannot reproduce the stored score under the current
    predicate, so the caller keeps the trusted stored channel. A full
    recompute then publishes strict equal to verified below 100.
    """
    from amussis.engine._scoring.state_integration import (
        rebuild_strict_dimension_payload,
    )

    state = _scored({"python": {"unused": 10}}, (_item("a", status="fixed"),))
    assert state["strict_score"] == state["verified_strict_score"] < 100.0

    dimension = state["dimension_scores"]["Code quality"]
    legacy = {
        key: value
        for key, value in dimension.items()
        if key not in ("strict_failing", "strict_detectors")
    }
    legacy["strict"] = 100.0
    state["dimension_scores"]["Code quality"] = legacy
    state["strict_score"] = 100.0

    assert rebuild_strict_dimension_payload(state, legacy) is None
    assert state["dimension_scores"]["Code quality"]["strict"] == 100.0
    assert state["strict_score"] == 100.0

    recompute_stats(state)
    assert state["strict_score"] == state["verified_strict_score"] < 100.0
    assert state["dimension_scores"]["Code quality"]["strict"] == state["strict_score"]


# ---------------------------------------------------------------- Aggregate channel clamp

@pytest.mark.parametrize(
    "dim",
    [
        {"score": 40.0, "strict": "x", "verified_strict_score": 10.0},
        {"score": "x", "strict": 90.0, "verified_strict_score": 80.0},
        {"score": 90.0, "strict": "x", "verified_strict_score": 95.0},
        {"score": 90.0, "strict": 50.0, "verified_strict_score": "x"},
        {"score": 90.0, "verified_strict_score": 10.0},
        {"score": 90.0, "strict": 50.0},
        {"score": 90.0},
    ],
)
def test_aggregate_ordering_holds_for_corrupt_and_missing_fields(dim):
    """verified <= strict <= overall at the aggregate, whatever the payload.

    The missing-key ladder is fixed. The remaining gap was a
    present-but-corrupt field resolving to 0.0 in its own channel while a
    neighbouring channel kept a readable value, inverting the tuple. The
    aggregate now clamps each channel to the channel below it.
    """
    dims = {"Dim": {**dim, **_BASE}}
    overall = compute_health_score(dims)
    strict = compute_health_score(dims, score_key="strict")
    verified = compute_health_score(dims, score_key="verified_strict_score")
    assert verified <= strict <= overall


def test_corrupt_strict_clamps_verified_but_keeps_lenient():
    dims = {
        "Dim": {
            "score": 40.0,
            "strict": "x",
            "verified_strict_score": 10.0,
            **_BASE,
        }
    }
    assert compute_health_score(dims) == 40.0
    assert compute_health_score(dims, score_key="strict") == 0.0
    assert (
        compute_health_score(dims, score_key="verified_strict_score") == 0.0
    )


@pytest.mark.parametrize(
    "dim",
    [
        {"score": 100.0, "strict": "x", "verified_strict_score": 10.0},
        {"score": "x", "strict": 90.0, "verified_strict_score": 80.0},
        {"score": "x", "strict": "y", "verified_strict_score": 80.0},
    ],
)
def test_breakdown_entries_reconcile_with_clamped_headline(dim):
    """Entries carry the clamped row score, so they sum to the headline.

    The aggregate-only clamp left the verified breakdown printing a 0.0
    headline above entries contributing 10.0 — a headline its own rows
    contradicted. Row-level clamping (verified → strict → lenient,
    transitively) makes entries and headline tell one story.
    """
    dims = {"Dim": {**dim, **_BASE}}
    for key in ("score", "strict", "verified_strict_score"):
        bd = compute_health_breakdown(dims, score_key=key)
        entries_sum = sum(e["overall_contribution"] for e in bd["entries"])
        assert entries_sum == pytest.approx(bd["overall_score"], abs=0.15), key


def test_every_corrupt_spelling_clamps_not_just_strings():
    for corrupt in ("x", None, True, float("nan"), float("inf"), 150, -5):
        dims = {
            "Dim": {
                "score": 100.0,
                "strict": corrupt,
                "verified_strict_score": 10.0,
                **_BASE,
            }
        }
        assert (
            compute_health_score(dims, score_key="verified_strict_score") == 0.0
        ), corrupt


# ---------------------------------------------------------------- Bundle mutation

def test_bundle_matches_persisted_path_for_unassessed_pool():
    bundle = compute_score_bundle(
        {"a": _item("a", status="open")}, {"unused": 100}
    )
    state = _scored({"python": {"unused": 100}}, (_item("a", status="open"),))
    assert compute_health_score(bundle.dimension_scores) == state["overall_score"] == 99.0
    assert state["objective_score"] == 99.0
    assert compute_health_score(bundle.strict_dimension_scores) == 99.0
    assert compute_health_score(bundle.verified_strict_dimension_scores) == 99.0


def test_first_review_on_an_unscanned_project_scores_its_assessment() -> None:
    """Kills: the empty-potentials early return discarding a measured review."""
    state = _scored({}, assessments={"naming_quality": {"score": 80}})

    assert state["overall_score"] == 80.0
    assert state["strict_score"] == 80.0
    assert "Naming quality" in state["dimension_scores"]


def test_placeholder_only_assessment_keeps_the_unscanned_perfect_default() -> None:
    state = _scored(
        {}, assessments={"naming_quality": {"score": 80, "placeholder": True}}
    )

    assert state["overall_score"] == 100.0
    assert state["dimension_scores"] == {}


def test_empty_inventory_bundle_reads_perfect_not_zero():
    bundle = compute_score_bundle({}, {})
    assert compute_health_score(bundle.dimension_scores) == 100.0
    assert compute_health_score({}) == 100.0


def test_bundle_placeholder_rows_carry_zero_weight():
    bundle = compute_score_bundle(
        {"a": _item("a", status="open")},
        {"unused": 10},
        subjective_assessments={"naming_quality": {"score": 80}},
    )
    meta = bundle.dimension_scores["High elegance"]["detectors"][
        "subjective_assessment"
    ]
    assert meta["placeholder"] is True
    assert meta["configured_weight"] == 0.0
    naming = bundle.dimension_scores["Naming quality"]["detectors"][
        "subjective_assessment"
    ]
    assert naming["placeholder"] is False
    assert naming["configured_weight"] == 2.0


def test_materialize_does_not_mutate_the_bundle():
    from amussis.engine._scoring.state_integration_dimensions import (
        _materialize_dimension_scores,
    )

    state = _scored({"python": {"unused": 100}}, (_item("a", status="open"),))
    bundle = compute_score_bundle(
        {"a": _item("a", status="open")}, {"unused": 100}
    )
    before = copy.deepcopy(bundle.dimension_scores)
    _materialize_dimension_scores(state, bundle)
    assert bundle.dimension_scores == before
    assert compute_health_score(bundle.dimension_scores) == 99.0


# ---------------------------------------------------------------- Verified-channel impact

# ---------------------------------------------------------------- Impact fixtures

def _impact_dims():
    return {
        "Code quality": {
            "score": 90.0,
            "strict": 40.0,
            "verified_strict_score": 10.0,
            "checks": 1000,
            "detectors": {
                "unused": {
                    "potential": 1000,
                    "weighted_failures": 100.0,
                    "failing": 100,
                    "count": 100,
                }
            },
            "strict_detectors": {
                "unused": {
                    "potential": 1000,
                    "weighted_failures": 600.0,
                    "failing": 600,
                    "count": 600,
                }
            },
        }
    }


def test_verified_impact_refuses_until_verified_payloads_exist():
    dims = _impact_dims()
    assert (
        compute_score_impact(
            dims, {"unused": 1000}, "unused", 100,
            score_key="verified_strict_score",
        )
        == 0.0
    )
    assert (
        compute_score_impact(
            dims, {"unused": 1000}, "unused", 100, score_key="strict"
        )
        > 0.0
    )
    assert (
        compute_score_impact(
            dims, {"unused": 1000}, "unused", 100, score_key="score"
        )
        > 0.0
    )
    view = channel_scoring_view(dims, score_key="verified_strict_score")
    assert view["Code quality"]["detectors"]["unused"]["weighted_failures"] == 100.0


# ---------------------------------------------------------------- Coverage scaling

def _blend(subj_rows, mech_score=80.0):
    dims = {
        "Code quality": {
            "score": mech_score,
            "strict": mech_score,
            "verified_strict_score": mech_score,
            "checks": 400,
            "detectors": {"unused": {"potential": 400}},
        }
    }
    for name, weight, score in subj_rows:
        dims[name] = {
            "score": score,
            "strict": score,
            "verified_strict_score": score,
            "checks": 10,
            "detectors": {
                "subjective_assessment": {
                    "configured_weight": weight,
                    "placeholder": False,
                    "dimension_key": name,
                }
            },
        }
    return compute_health_breakdown(dims)


def test_dc_single_low_weight_dimension_stays_near_mechanical():
    """1/20 dims assessed at 100, mech 80 -> strict <= mech + small epsilon."""
    bd = _blend([("Naming quality", 2.0, 100.0)])
    assert bd["subjective_fraction"] == pytest.approx(0.75 * 2.0 / 123.0)
    assert bd["overall_score"] <= 80.0 + 1.0
    assert bd["overall_score"] > 80.0


def test_dc_fraction_is_monotone_in_assessed_coverage():
    fractions = [
        _blend([("Naming quality", 2.0, 50.0)])["subjective_fraction"],
        _blend([("Naming quality", 2.0, 50.0), ("Logic clarity", 6.0, 50.0)])[
            "subjective_fraction"
        ],
        _blend(
            [
                ("High elegance", 22.0, 50.0),
                ("Mid elegance", 22.0, 50.0),
                ("Low elegance", 12.0, 50.0),
                ("Contracts", 12.0, 50.0),
            ]
        )["subjective_fraction"],
    ]
    assert fractions[0] < fractions[1] < fractions[2]


def test_dc_configured_total_matches_the_registry():
    """Ratchet: the hardcoded coverage-scaling denominator must track the scorecard.

    ``SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL`` is a constant because the
    aggregate has no language to resolve per-lang weights against; if the
    registry weights change, this pin fails and the constant must move with
    them — otherwise the coverage-scaled share silently rots.
    """
    from amussis.engine._scoring.policy.core import (
        SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL,
    )
    from amussis.engine.contracts.review_dimensions.metadata import (
        DISPLAY_NAMES,
        dimension_weight,
    )

    registry_total = sum(
        dimension_weight(key) for key in DISPLAY_NAMES
    )
    assert registry_total == pytest.approx(
        SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL
    )


def test_dc_all_dimensions_assessed_keeps_full_fraction():
    from amussis.engine.contracts.review_dimensions.metadata import (
        DISPLAY_NAMES,
        dimension_weight,
    )

    # Built from the registry (display name -> configured weight) so a
    # weight change flows into both the fixture and the ratchet above.
    weights = [
        (display, dimension_weight(key))
        for key, display in DISPLAY_NAMES.items()
    ]
    assert len(weights) == 20
    bd = _blend([(name, w, 100.0) for name, w in weights], mech_score=100.0)
    assert bd["subjective_fraction"] == pytest.approx(0.75)
    assert bd["mechanical_fraction"] == pytest.approx(0.25)
    assert bd["overall_score"] == 100.0


def test_dc_zero_assessed_weight_means_no_subjective_pool():
    bd = _blend([])
    assert bd["subjective_fraction"] == 0.0
    assert bd["overall_score"] == 80.0


def test_dc_partial_zero_no_longer_caps_headline_at_mechanical_fraction():
    """Naming @ 0 with mech 100: overall stays near 100, not 25."""
    bd = _blend([("Naming quality", 2.0, 0.0)], mech_score=100.0)
    assert bd["overall_score"] > 98.0


def test_dc_end_to_end_single_assessment_moves_headline_only_slightly():
    state = _scored(
        {"python": {"dupes": 50}},
        assessments={"naming_quality": {"score": 0}},
    )
    assert state["overall_score"] > 98.0
    assert state["overall_score"] < 100.0


# ---------------------------------------------------------------- Loc-unit charge (doc pin)

def test_loc_weighted_charge_ignores_confidence_by_design():
    """test_coverage charges the file's loc weight; confidence does not fold in.

    Pinned so the documented exemption in docs/scoring.md stays true: if a
    future change folds confidence into the loc charge, this pin and the
    docs must change together.
    """
    high = {
        "id": "a", "detector": "test_coverage", "status": "open",
        "file": "a.py", "confidence": "high", "detail": {"loc_weight": 10},
    }
    low = {**high, "confidence": "low"}
    assert detector_stats_by_mode(
        "test_coverage", {"a": high}, 100
    )["lenient"] == detector_stats_by_mode(
        "test_coverage", {"a": low}, 100
    )["lenient"] == (0.9, 1, 10.0)


def test_quarantined_counts_against_score_in_every_mode():
    """A quarantined finding is unresolved work, not a resolution.

    Review-import quarantine means "the reviewer went silent, deletion is
    suspected but unconfirmed" — nothing was fixed, verified, or attested.
    Score-free quarantine would let reviewer omission launder open debt out
    of the strict score, so it is charged in every mode exactly like open.
    """
    from amussis.base.enums import Status
    from amussis.engine._scoring.policy.core import (
        FAILURE_STATUSES_BY_MODE,
        is_failure,
    )

    issue = {"status": Status.QUARANTINED}
    for mode in ("lenient", "strict", "verified_strict"):
        assert Status.QUARANTINED in FAILURE_STATUSES_BY_MODE[mode]
        assert is_failure(issue, mode) is True
