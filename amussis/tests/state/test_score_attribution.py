"""Pure-function tests for score attribution.

The module is a diff of two work-item maps plus their denominators. These tests
pin the honesty rules it exists for: every failure decision comes from
``is_failure`` (parity with ``detector_stats_by_mode``), an unattested absence
is never called a fix, a scope resolution is not progress, and the payload is
bounded, deterministic and JSON-safe.
"""

from __future__ import annotations

import copy
import json

import pytest

from amussis.engine._scoring.attribution import (
    MAX_DETECTOR_KEY_CHARS,
    MAX_DETECTOR_ROWS,
    MAX_TOP_MOVERS,
    DetectorDelta,
    Mover,
    ScoreAttribution,
    compute_score_attribution,
    scoring_item_snapshot,
)
from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.policy.core import (
    DETECTOR_SCORING_POLICIES,
    SCORING_MODES,
)


def _item(
    issue_id: str,
    detector: str = "cycles",
    *,
    status: str = "open",
    file: str = "a.py",
    suppressed: bool = False,
    resolution_kind: str | None = None,
    scan_verified: bool = False,
    zone: str = "production",
    confidence: str = "medium",
) -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "status": status,
        "file": file,
        "zone": zone,
        "confidence": confidence,
        "suppressed": suppressed,
        "resolution_kind": resolution_kind,
        "resolution_attestation": {"scan_verified": scan_verified},
        "detail": {},
    }


def _map(*items: dict) -> dict[str, dict]:
    return {item["id"]: item for item in items}


# ---------------------------------------------------------------------------
# Absent / legacy input
# ---------------------------------------------------------------------------


def test_empty_inputs_yield_a_neutral_attribution():
    attribution = compute_score_attribution({}, {}, {}, {})

    assert attribution.score_before == 100.0
    assert attribution.score_after == 100.0
    assert attribution.net_delta == 0.0
    assert attribution.failing_delta_by_detector == {}
    assert attribution.denominator_movement == {}
    assert attribution.transitions == {}
    assert attribution.new_findings == 0
    assert attribution.resolved_findings == 0
    assert attribution.reopened == 0
    assert attribution.suppressed == 0
    assert attribution.top_movers == ()
    assert "truncated" not in attribution.to_payload()


@pytest.mark.parametrize(
    "arguments",
    [
        (None, None, None, None),
        ({"x": "junk"}, {"y": 5}, {"python": "nope"}, "nope"),
        ({"a": None}, {"b": {}}, {"python": {"cycles": "many"}}, {"python": None}),
        ({"a": {}}, {"b": {}}, {"cycles": {"python": 4}}, {"cycles": {"python": -1}}),
    ],
)
def test_malformed_input_never_raises(arguments):
    attribution = compute_score_attribution(*arguments, mode="not-a-mode")

    payload = attribution.to_payload()
    assert json.loads(json.dumps(payload)) == payload
    assert attribution.mode == "lenient"
    assert attribution.score_before == 100.0


def test_unknown_mode_falls_back_to_the_persisted_channel():
    assert compute_score_attribution({}, {}, {}, {}, mode="bogus").mode == "lenient"
    assert compute_score_attribution({}, {}, {}, {}, mode=None).mode == "lenient"


# ---------------------------------------------------------------------------
# Parity with the scoring predicate
# ---------------------------------------------------------------------------


def test_failing_counts_match_detector_stats_by_mode():
    issues = {}
    for detector in ("cycles", "unused"):
        issues.update(
            _map(
                _item(f"{detector}-open", detector),
                _item(f"{detector}-wontfix", detector, status="wontfix"),
                _item(f"{detector}-deferred", detector, status="deferred"),
                _item(f"{detector}-triaged", detector, status="triaged_out"),
                _item(f"{detector}-fixed-plain", detector, status="fixed"),
                _item(
                    f"{detector}-fixed-verified",
                    detector,
                    status="fixed",
                    scan_verified=True,
                ),
                _item(f"{detector}-fp-plain", detector, status="false_positive"),
                _item(
                    f"{detector}-vanished",
                    detector,
                    status="auto_resolved",
                    resolution_kind=None,
                ),
                _item(
                    f"{detector}-deleted",
                    detector,
                    status="auto_resolved",
                    resolution_kind="file_deleted",
                ),
                _item(
                    f"{detector}-excluded",
                    detector,
                    status="auto_resolved",
                    resolution_kind="excluded",
                ),
                _item(
                    f"{detector}-scan-excluded",
                    detector,
                    status="auto_resolved",
                    resolution_kind="scan_excluded",
                ),
                _item(
                    f"{detector}-suppressed",
                    detector,
                    suppressed=True,
                ),
                _item(f"{detector}-vendor", detector, zone="vendor"),
            )
        )
    potentials = {"cycles": 20, "unused": 20}

    for mode in SCORING_MODES:
        attribution = compute_score_attribution({}, issues, {}, potentials, mode=mode)
        for detector in ("cycles", "unused"):
            row = attribution.failing_delta_by_detector.get(detector)
            counted = row.after if row is not None else 0
            stats = detector_stats_by_mode(detector, issues, 20)[mode]
            assert counted == stats[1], (mode, detector)


def test_suppressed_and_zone_excluded_findings_do_not_move_the_score():
    before = _map(
        _item("open", "cycles"),
        _item("suppressed", "cycles", suppressed=True),
        _item("vendor", "cycles", zone="vendor"),
    )
    after = _map(
        _item("open", "cycles"),
        _item("suppressed", "cycles", suppressed=True),
        _item("vendor", "cycles", zone="vendor"),
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.failing_delta_by_detector == {}
    assert attribution.top_movers == ()
    assert attribution.net_delta == 0.0


# ---------------------------------------------------------------------------
# Status transitions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (
            {"status": "fixed"},
            {("open", "fixed_unverified"): 1},
        ),
        (
            {"status": "fixed", "scan_verified": True},
            {("open", "fixed_verified"): 1},
        ),
        (
            {"status": "false_positive", "scan_verified": True},
            {("open", "false_positive_verified"): 1},
        ),
        (
            {"status": "auto_resolved", "resolution_kind": None},
            {("open", "auto_resolved_unverified"): 1},
        ),
        (
            {"status": "auto_resolved", "resolution_kind": "excluded"},
            {("open", "auto_resolved_verified"): 1},
        ),
        (
            {"status": "auto_resolved", "resolution_kind": "file_deleted"},
            {("open", "auto_resolved_verified"): 1},
        ),
        (
            {"status": "auto_resolved", "resolution_kind": "scan_excluded"},
            {("open", "auto_resolved_scope"): 1},
        ),
        (
            {"status": "auto_resolved", "resolution_kind": "scan_out_of_scope"},
            {("open", "auto_resolved_scope"): 1},
        ),
        ({"status": "wontfix"}, {("open", "wontfix"): 1}),
        ({"status": "deferred"}, {("open", "deferred"): 1}),
    ],
)
def test_transition_tokens_carry_the_evidence(after, expected):
    before = _map(_item("a", "cycles"))
    current = _map(_item("a", "cycles", **after))

    attribution = compute_score_attribution(
        before, current, {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.transitions == expected


@pytest.mark.parametrize(
    ("resolution_kind", "is_scope"),
    [
        (None, False),
        ("excluded", True),
        ("file_deleted", True),
        ("zone_policy", True),
        ("scan_excluded", True),
        ("scan_out_of_scope", True),
    ],
)
def test_only_non_scope_resolutions_count_as_resolved(resolution_kind, is_scope):
    before = _map(_item("a", "cycles", file="billing/x.py"))
    after = _map(
        _item(
            "a",
            "cycles",
            file="billing/x.py",
            status="auto_resolved",
            resolution_kind=resolution_kind,
        )
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 6}
    )

    assert attribution.resolved_findings == (0 if is_scope else 1)
    assert attribution.denominator_movement["cycles"] == DetectorDelta(10, 6, -4)
    assert attribution.top_movers[0].kind == ("scope" if is_scope else "denominator")
    if not is_scope:
        assert set(attribution.transitions) == {("open", "auto_resolved_unverified")}


def test_exclusion_only_change_reads_as_scope_not_progress():
    """Acceptance: an exclusion with nothing else is scope, never a fix.

    The potentials do not move here, so ``denominator_movement`` is empty and
    the whole explanation is the scope bucket. The score still rose, and the
    mover must say why in words slice 2 can print.
    """
    before = _map(_item("a", "cycles", file="billing/x.py"))
    after = _map(
        _item(
            "a",
            "cycles",
            file="billing/x.py",
            status="auto_resolved",
            resolution_kind="excluded",
        )
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )
    mover = attribution.to_payload()["top_movers"][0]

    assert attribution.score_after > attribution.score_before
    assert attribution.resolved_findings == 0
    assert attribution.denominator_movement == {}
    assert attribution.failing_delta_by_detector == {"cycles": DetectorDelta(1, 0, -1)}
    assert mover["kind"] == "scope"
    assert mover["direction"] == "up"
    assert "left scan scope (excluded)" in mover["reason"]


def test_finding_absent_from_the_compared_map_is_scope_not_a_fix():
    """A narrowed comparison drops the finding without resolving it."""
    before = _map(
        _item("a", "cycles", file="sub/a.py"),
        _item("b", "cycles", file="sub/b.py"),
    )

    attribution = compute_score_attribution(
        before,
        _map(_item("b", "cycles", file="sub/b.py")),
        {"cycles": 10},
        {"cycles": 10},
    )

    assert attribution.resolved_findings == 0
    assert attribution.score_after > attribution.score_before
    mover = attribution.top_movers[0]
    assert mover.kind == "scope"
    assert mover.reason == "1 finding(s) left the scored population"


def test_suppressed_departures_do_not_inflate_the_scope_count():
    """The bucket counts what the score charged, not every absent record."""
    before = _map(
        _item("a", "cycles", file="a.py"),
        _item("b", "cycles", file="b.py", suppressed=True),
    )

    attribution = compute_score_attribution(
        before, _map(), {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.failing_delta_by_detector == {"cycles": DetectorDelta(1, 0, -1)}
    mover = attribution.top_movers[0]
    assert mover.kind == "scope"
    assert mover.reason == "1 finding(s) left the scored population"


def test_unattested_absence_is_never_called_a_fix():
    before = _map(_item("a", "cycles", file="a.py"))
    after = _map(
        _item("a", "cycles", file="a.py", status="auto_resolved", resolution_kind=None)
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )
    payload = attribution.to_payload()

    assert all("fixed" not in token for token in payload["transitions"])
    assert payload["transitions"] == {"open->auto_resolved_unverified": 1}
    assert attribution.resolved_findings == 1
    assert "vanished without verification" in payload["top_movers"][0]["reason"]
    assert payload["top_movers"][0]["direction"] == "up"


def test_reopen_is_counted_and_moves_the_score_down():
    before = _map(
        _item("a", "cycles", status="auto_resolved", resolution_kind="file_deleted")
    )
    after = _map(_item("a", "cycles"))

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.reopened == 1
    assert attribution.transitions == {("auto_resolved", "open"): 1}
    assert attribution.failing_delta_by_detector["cycles"] == DetectorDelta(0, 1, 1)
    assert attribution.score_after < attribution.score_before
    assert attribution.top_movers[0].direction == "down"


def test_corroboration_upgrade_without_a_status_change_counts_as_resolved():
    before = _map(_item("a", "cycles", status="fixed", scan_verified=False))
    after = _map(_item("a", "cycles", status="fixed", scan_verified=True))

    attribution = compute_score_attribution(
        before,
        after,
        {"cycles": 10},
        {"cycles": 10},
        mode="verified_strict",
    )

    assert attribution.transitions == {}
    assert attribution.resolved_findings == 1
    assert attribution.score_after > attribution.score_before
    assert "verified resolution" in attribution.top_movers[0].reason


# ---------------------------------------------------------------------------
# Denominators
# ---------------------------------------------------------------------------


def test_exclusion_raises_the_score_through_the_denominator():
    before = _map(
        _item("a", "cycles", file="billing/x.py"),
        _item("b", "cycles", file="billing/y.py"),
    )
    after = _map(
        _item("a", "cycles", file="billing/x.py", status="auto_resolved", resolution_kind="excluded"),
        _item("b", "cycles", file="billing/y.py", status="auto_resolved", resolution_kind="excluded"),
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 6}
    )

    assert attribution.resolved_findings == 0
    assert attribution.denominator_movement == {"cycles": DetectorDelta(10, 6, -4)}
    assert attribution.score_after > attribution.score_before
    mover = attribution.top_movers[0]
    assert mover.kind == "scope"
    assert mover.direction == "up"
    assert "left scan scope" in mover.reason
    assert "denominator 10 -> 6" in mover.reason


def test_shrinking_denominator_without_losing_failures_lowers_the_score():
    before = _map(_item("a", "cycles"))
    after = _map(_item("a", "cycles"))

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 6}
    )

    assert attribution.failing_delta_by_detector == {}
    assert attribution.denominator_movement == {"cycles": DetectorDelta(10, 6, -4)}
    assert attribution.score_after < attribution.score_before
    mover = attribution.top_movers[0]
    assert mover.kind == "denominator"
    assert mover.direction == "down"
    assert mover.reason == "denominator 10 -> 6"


def test_denominator_growth_lowers_a_clean_detector():
    before = _map()
    after = _map()
    attribution = compute_score_attribution(
        before, after, {"cycles": 6}, {"cycles": 10}
    )

    assert attribution.score_before == attribution.score_after
    assert attribution.denominator_movement == {"cycles": DetectorDelta(6, 10, 4)}
    # Nothing failed on either side, so no denominator can move the score.
    assert attribution.net_delta == 0.0
    assert attribution.top_movers == ()


# ---------------------------------------------------------------------------
# Channel selection
# ---------------------------------------------------------------------------


def test_mode_selects_which_failures_count():
    before = _map(_item("a", "cycles"))
    after = _map(_item("a", "cycles", status="wontfix"))
    potentials = {"cycles": 10}

    lenient = compute_score_attribution(before, after, potentials, potentials)
    strict = compute_score_attribution(
        before, after, potentials, potentials, mode="strict"
    )

    assert lenient.failing_delta_by_detector["cycles"] == DetectorDelta(1, 0, -1)
    assert lenient.score_after > lenient.score_before
    assert strict.failing_delta_by_detector == {}
    assert strict.score_after == strict.score_before
    assert strict.transitions == {("open", "wontfix"): 1}


def test_verified_strict_keeps_charging_an_unverified_resolution():
    before = _map(_item("a", "cycles"))
    after = _map(_item("a", "cycles", status="fixed", scan_verified=False))
    potentials = {"cycles": 10}

    lenient = compute_score_attribution(before, after, potentials, potentials)
    verified = compute_score_attribution(
        before, after, potentials, potentials, mode="verified_strict"
    )

    assert lenient.score_after > lenient.score_before
    assert verified.score_after == verified.score_before
    # 1 before, 1 after: the finding never stopped failing this channel.
    assert "cycles" not in verified.failing_delta_by_detector


# ---------------------------------------------------------------------------
# Bounds, determinism, purity
# ---------------------------------------------------------------------------


def _many_detector_state(count: int) -> tuple[dict[str, dict], dict[str, int]]:
    detectors = [
        name
        for name, policy in DETECTOR_SCORING_POLICIES.items()
        if policy.dimension is not None and policy.tier is not None
    ][:count]
    assert len(detectors) == count
    issues = _map(
        *(_item(f"{detector}::x.py", detector, file="x.py") for detector in detectors)
    )
    # One check per detector, one failing finding against it: every detector is
    # at 30% before the diff, so each disappearance is a full-point movement.
    return issues, {detector: 1 for detector in detectors}


def test_detector_rows_and_movers_are_capped_and_disclosed():
    before, potentials = _many_detector_state(MAX_DETECTOR_ROWS + 4)

    attribution = compute_score_attribution(before, {}, potentials, potentials)
    payload = attribution.to_payload()

    assert len(payload["failing_delta_by_detector"]) == MAX_DETECTOR_ROWS
    assert payload["truncated"] == {"failing_detectors": 4}
    assert len(payload["top_movers"]) == MAX_TOP_MOVERS
    assert all(mover["effect"] != 0 for mover in payload["top_movers"])
    # Deterministic: the same inputs keep the same rows every time.
    assert (
        compute_score_attribution(before, {}, potentials, potentials).to_payload()
        == payload
    )


def test_movement_that_rounds_to_zero_points_names_no_mover():
    """A sub-point effect must never surface as `direction: up, effect: 0`.

    One detector's share of a 32-detector dimension is ~0.02 points, so the
    overall score can move by a tenth while no single detector is worth a
    point. The payload must stay silent rather than contradict itself; the
    bounded rows still say which findings moved.
    """
    detectors = [
        name
        for name, policy in DETECTOR_SCORING_POLICIES.items()
        if policy.dimension == "Code quality" and policy.tier is not None
    ][:32]
    before = _map(
        *(_item(detector, detector, file=f"{detector}.py") for detector in detectors)
    )
    after = _map(
        *(_item(detector, detector, file=f"{detector}.py") for detector in detectors[3:])
    )
    potentials = {detector: 100 for detector in detectors}

    attribution = compute_score_attribution(before, after, potentials, potentials)

    assert attribution.score_after > attribution.score_before
    assert attribution.top_movers == ()
    assert len(attribution.failing_delta_by_detector) == 3


def test_inputs_are_never_mutated():
    before = _map(_item("a", "cycles", file="billing/x.py"))
    after = _map(
        _item(
            "a",
            "cycles",
            file="billing/x.py",
            status="auto_resolved",
            resolution_kind="excluded",
        )
    )
    previous_potentials = {"cycles": 10}
    current_potentials = {"cycles": 6}
    frozen = copy.deepcopy(
        (before, after, previous_potentials, current_potentials)
    )

    compute_score_attribution(
        before, after, previous_potentials, current_potentials
    )

    assert (before, after, previous_potentials, current_potentials) == frozen


# ---------------------------------------------------------------------------
# Wave-72: a carried dimension keeps the weight the persisted score gave it
# ---------------------------------------------------------------------------


def _carried_duplication_row() -> dict:
    """One mechanical dimension the current scan did not measure.

    Shape comes from ``state_integration._materialize_dimension_scores``: a
    carried row re-publishes the prior score/checks/detectors with the
    ``carried_forward`` mark.
    """
    return {
        "score": 99.0,
        "checks": 100,
        "carried_forward": True,
        "status": "carried_forward",
        "detectors": {
            "dupes": {
                "potential": 100,
                "pass_rate": 0.99,
                "failing": 1,
                "weighted_failures": 1.0,
            }
        },
    }


def test_persisted_pair_wins_over_the_derived_pair():
    """The merge published these endpoints; attribution must not re-derive.

    Without ``current_score`` the derived pair would read the unchanged
    potentials as 90.0 -> 90.0; the persisted pair is what the history entry
    beside the payload recorded.
    """
    attribution = compute_score_attribution(
        _map(_item("a", "cycles")),
        {},
        {"cycles": 10},
        {},
        previous_score=87.5,
        current_score=91.0,
    )

    assert attribution.score_before == 87.5
    assert attribution.score_after == 91.0
    assert attribution.net_delta == 3.5


def test_carried_dimension_keeps_its_weight_in_the_effects():
    """A skipped dimension is zero movement, not zero weight.

    The measured ``unused`` finding moves Code quality by the value below; the
    carried Duplication row is unchanged on both sides, so it must contribute
    no movement while still taking its 100-check share of the pool. Without the
    persisted skeleton the whole movement is projected through Code quality
    alone (-3 instead of -1), contradicting the -0.6 the pair published.
    """
    persisted = {"Duplication": _carried_duplication_row()}
    frozen = copy.deepcopy(persisted)

    attribution = compute_score_attribution(
        _map(),
        _map(_item("u", "unused")),
        {"unused": 20},
        {"unused": 20},
        previous_score=99.4,
        current_score=98.8,
        previous_dimension_scores=persisted,
        current_dimension_scores=persisted,
    )

    assert attribution.score_before == 99.4
    assert attribution.score_after == 98.8
    assert attribution.net_delta == -0.6
    (mover,) = attribution.top_movers
    assert mover.detector == "unused"
    assert mover.effect == -1
    # Every mover is rounded to a whole point, so one point is the tolerance.
    assert abs(mover.effect - attribution.net_delta) <= 1
    # The caller's persisted rows are read, never rewritten.
    assert persisted == frozen


def test_other_modes_ignore_the_lenient_persisted_rows():
    """A lenient row must not stand in for a strict dimension.

    The pair still uses the supplied endpoints (the merge only persists the
    lenient channel), but the skeleton stays derived: seeding strict with the
    lenient row would fabricate a strict measurement.
    """
    persisted = {"Duplication": _carried_duplication_row()}

    attribution = compute_score_attribution(
        _map(),
        _map(_item("u", "unused")),
        {"unused": 20},
        {"unused": 20},
        mode="strict",
        previous_score=99.4,
        current_score=98.8,
        previous_dimension_scores=persisted,
        current_dimension_scores=persisted,
    )

    assert (attribution.score_before, attribution.score_after) == (99.4, 98.8)
    assert attribution.top_movers
    assert all(mover.detector != "dupes" for mover in attribution.top_movers)


def test_snapshot_copies_the_fields_scoring_reads():
    issue = _item(
        "a",
        "cycles",
        file="billing/x.py",
        status="auto_resolved",
        resolution_kind="scan_out_of_scope",
        scan_verified=True,
    )
    issue["detail"] = {"loc": 40, "loc_weight": 3, "kind": "file", "extra": "x"}

    snapshot = scoring_item_snapshot({"a": issue})
    issue["status"] = "open"
    issue["detail"]["loc"] = 999
    issue["resolution_attestation"]["scan_verified"] = False

    assert snapshot["a"]["status"] == "auto_resolved"
    assert snapshot["a"]["detail"] == {"loc": 40, "loc_weight": 3, "kind": "file"}
    assert snapshot["a"]["resolution_attestation"] == {"scan_verified": True}
    assert snapshot["a"]["resolution_kind"] == "scan_out_of_scope"


def test_payload_is_json_safe_and_tuple_free():
    before = _map(_item("a", "cycles"))
    after = _map(_item("b", "cycles"))

    payload = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    ).to_payload()

    assert isinstance(payload["transitions"], dict)
    assert all(isinstance(key, str) for key in payload["transitions"])
    assert json.loads(json.dumps(payload, sort_keys=True)) == payload
    # An id that vanished from the map entirely is not a transition: the state
    # no longer carries any record of it to explain.
    assert payload["new_findings"] == 1
    assert payload["resolved_findings"] == 0


# ---------------------------------------------------------------------------
# Wave-72: uncharged resolutions are not progress (F6)
# ---------------------------------------------------------------------------


def _phantom_resolution(kind: str) -> tuple[dict, dict]:
    """One finding the score never charged, open then resolved."""
    if kind == "suppressed":
        before = _item("phantom", "cycles", suppressed=True)
        after = _item(
            "phantom", "cycles", status="fixed", scan_verified=True, suppressed=True
        )
    elif kind == "scoring_excluded":
        before = _item("phantom", "concerns")
        after = _item("phantom", "concerns", status="fixed", scan_verified=True)
    else:
        assert kind == "zone_excluded"
        before = _item("phantom", "cycles", zone="vendor")
        after = _item(
            "phantom", "cycles", status="fixed", scan_verified=True, zone="vendor"
        )
    return before, after


@pytest.mark.parametrize("kind", ["suppressed", "scoring_excluded", "zone_excluded"])
def test_uncharged_resolution_is_not_counted_as_resolved(kind):
    before, after = _phantom_resolution(kind)
    potentials = {"concerns": 10} if kind == "scoring_excluded" else {"cycles": 10}

    attribution = compute_score_attribution(
        _map(before), _map(after), potentials, potentials
    )
    payload = attribution.to_payload()

    assert attribution.resolved_findings == 0
    assert attribution.failing_delta_by_detector == {}
    assert attribution.top_movers == ()
    assert "verified resolution" not in json.dumps(payload)
    assert "vanished" not in json.dumps(payload)


@pytest.mark.parametrize(
    "phantom_after",
    [
        {"status": "fixed", "scan_verified": True},
        {"status": "auto_resolved"},
    ],
)
def test_phantom_resolution_leaves_no_vanished_or_verified_trace(phantom_after):
    """A genuine fix beside a suppressed phantom: only the fix is evidenced."""
    before = _map(
        _item("genuine", "cycles"),
        _item("phantom", "cycles", suppressed=True),
    )
    after = _map(
        _item("genuine", "cycles", status="fixed", scan_verified=True),
        _item("phantom", "cycles", suppressed=True, **phantom_after),
    )

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.resolved_findings == 1
    (mover,) = attribution.top_movers
    assert mover.reason == "1 fewer failing finding(s) (1 verified resolution(s))"


def test_suppression_flip_is_suppression_not_a_resolution():
    """Locks the after side of the resolution branch: `is_failure`, not the
    charged-set predicate. A finding that stays open but becomes suppressed
    left the score via suppression — counting it as resolved would claim a
    verified resolution that never happened."""
    before = _map(_item("a", "cycles"))
    after = _map(_item("a", "cycles", suppressed=True))

    attribution = compute_score_attribution(
        before, after, {"cycles": 10}, {"cycles": 10}
    )

    assert attribution.suppressed == 1
    assert attribution.resolved_findings == 0
    (mover,) = attribution.top_movers
    assert mover.reason == "1 fewer failing finding(s)"


# ---------------------------------------------------------------------------
# Wave-72: persisted detector labels are byte-bounded (F7)
# ---------------------------------------------------------------------------


def test_crafted_detector_keys_do_not_bloat_the_payload():
    huge = "K" * 10_240
    # Distinct within the first 128 chars, so all 20 survive truncation as
    # separate rows (identical prefixes would collide by design).
    detectors = [
        f"detector-{index:02d}-{huge}" for index in range(MAX_DETECTOR_ROWS + 4)
    ]
    before = _map(
        *(
            _item(f"item-{index:02d}", detector)
            for index, detector in enumerate(detectors)
        )
    )
    after = _map(
        *(
            _item(
                f"item-{index:02d}",
                detector,
                status="fixed",
                scan_verified=True,
            )
            for index, detector in enumerate(detectors)
        )
    )

    payload = compute_score_attribution(
        before,
        after,
        {detector: 10 for detector in detectors},
        {detector: 6 for detector in detectors},
    ).to_payload()
    repeat = compute_score_attribution(
        before,
        after,
        {detector: 10 for detector in detectors},
        {detector: 6 for detector in detectors},
    ).to_payload()

    assert len(payload["failing_delta_by_detector"]) == MAX_DETECTOR_ROWS
    assert len(payload["denominator_movement"]) == MAX_DETECTOR_ROWS
    assert payload["truncated"] == {"denominator_detectors": 4, "failing_detectors": 4}
    for key in (*payload["failing_delta_by_detector"], *payload["denominator_movement"]):
        assert len(key) <= MAX_DETECTOR_KEY_CHARS
    assert len(json.dumps(payload)) < 16_384
    assert repeat == payload


def test_mover_detector_label_is_capped_at_payload_assembly():
    attribution = ScoreAttribution(
        score_before=90.0,
        score_after=95.0,
        net_delta=5.0,
        failing_delta_by_detector={"K" * 10_240: DetectorDelta(1, 0, -1)},
        denominator_movement={},
        transitions={},
        new_findings=0,
        resolved_findings=1,
        reopened=0,
        suppressed=0,
        top_movers=(
            Mover(
                detector="D" * 10_240,
                direction="up",
                effect=5,
                reason="1 fewer failing finding(s)",
                kind="computed",
            ),
        ),
    )

    payload = attribution.to_payload()

    (failing_key,) = payload["failing_delta_by_detector"]
    assert len(failing_key) <= MAX_DETECTOR_KEY_CHARS
    assert len(payload["top_movers"][0]["detector"]) <= MAX_DETECTOR_KEY_CHARS
    assert len(json.dumps(payload)) < 4096
