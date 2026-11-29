"""The focus line must draw percentage, item count and delta from one channel.

``status`` reports the dimension's strict percentage. It used the lenient
``failing`` count next to it, so a dimension whose findings were all wontfixed
(0% strict, 0 lenient failures) printed "fix 0 items" — naming a dimension at
0% and telling the user there was nothing to fix. The point delta was lenient
too, because ``compute_score_impact`` had no way to select a channel.

These tests pin the three numbers to the same scoring mode and keep the
"nothing to focus on" case silent.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.status import render as status_render
from amussis.engine._scoring.detection import merge_potentials
from amussis.engine._scoring.results.core import (
    channel_scoring_view,
    compute_health_score,
    compute_score_impact,
)
from amussis.engine._scoring.state_integration import recompute_stats

DETECTOR = "unused"
DIMENSION = "Code quality"

def _issue(issue_id: str, status: str, *, confidence: str = "high") -> dict:
    return {
        "id": issue_id,
        "file": "a.py",
        "tier": 3,
        "status": status,
        "detector": DETECTOR,
        "confidence": confidence,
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

def _strict_view(dim_scores: dict) -> dict:
    """Rebuild the view the strict channel scores, detector payload included."""
    return {
        name: {**data, "detectors": data["strict_detectors"]}
        for name, data in dim_scores.items()
    }

def _render_focus(capsys, monkeypatch, dim_scores: dict, state: dict) -> str:
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)
    status_render.show_focus_suggestion(dim_scores, state)
    return capsys.readouterr().out

def test_all_wontfix_dimension_reports_its_strict_item_count(capsys, monkeypatch):
    """A 0% strict dimension whose findings are all wontfixed is not "nothing"."""
    state = _state(*(("wontfix",) * 4), potential=4)
    dim = state["dimension_scores"][DIMENSION]

    # The defect's inputs: the lenient channel sees no failures at all.
    assert dim["strict"] == 0.0
    assert dim["failing"] == 0

    out = _render_focus(capsys, monkeypatch, state["dimension_scores"], state)

    assert f"Focus: {DIMENSION} (0.0%)" in out
    assert "fix 4 items" in out
    assert "fix 0 items" not in out

def test_focus_line_percentage_count_and_delta_share_the_strict_channel(
    capsys, monkeypatch
):
    """Two open + three wontfixed: strict 50%, five items, strict delta."""
    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)
    dim_scores = state["dimension_scores"]

    out = _render_focus(capsys, monkeypatch, dim_scores, state)

    # The printed line is the regression surface: pre-fix it reported the
    # lenient count (2) and a lenient delta next to the strict 50.0%.
    assert f"Focus: {DIMENSION} (50.0%)" in out
    assert "fix 5 items (strict view)" in out

    dim = dim_scores[DIMENSION]
    assert dim["score"] == 80.0
    assert dim["strict"] == 50.0
    assert dim["failing"] == 2
    assert dim["strict_failing"] == 5

    potentials = merge_potentials(state["potentials"])
    strict_impact = compute_score_impact(
        _strict_view(dim_scores),
        potentials,
        DETECTOR,
        5,
        score_key="strict",
    )
    lenient_impact = compute_score_impact(dim_scores, potentials, DETECTOR, 5)
    assert strict_impact != lenient_impact
    assert f"for +{strict_impact:.1f} pts" in out

def test_stored_strict_channel_reproduces_the_strict_aggregate():
    """The strict payload the focus delta re-scores matches the strict score."""
    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)

    assert compute_health_score(
        _strict_view(state["dimension_scores"]),
        score_key="strict",
    ) == pytest.approx(state["strict_score"])

@pytest.mark.parametrize("corrupt", [float("nan"), float("inf"), -3])
def test_unreadable_strict_count_is_rebuilt_not_trusted(
    capsys, monkeypatch, corrupt
):
    """A stored NaN/Infinity crashed ``status``; a negative count degraded it.

    ``NaN`` and ``Infinity`` are valid JSON, so a state file can hold them and
    ``json.loads`` returns them unchanged. ``int()`` then raised out of the
    focus render and took the whole command down. A negative count is corrupt
    the same way but was read as "the channel exists with zero failures", which
    dropped the strict view and reported the health channel instead.
    """
    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)
    dim_scores = state["dimension_scores"]
    dim_scores[DIMENSION]["strict_failing"] = corrupt

    out = _render_focus(capsys, monkeypatch, dim_scores, state)

    # The findings still say five items in the strict view, so the rebuild
    # recovers the truthful line rather than inventing a zero.
    assert f"Focus: {DIMENSION} (50.0%)" in out
    assert "fix 5 items (strict view)" in out

def test_no_focus_line_when_the_lowest_dimension_is_perfect(capsys, monkeypatch):
    """A perfect dimension keeps the focus block silent."""
    state = _state(potential=4)
    assert state["dimension_scores"][DIMENSION]["strict"] == 100.0

    out = _render_focus(capsys, monkeypatch, state["dimension_scores"], state)

    assert out == ""

def test_health_channel_is_named_when_strict_reports_no_work(capsys, monkeypatch):
    """If only the health view has failures, the line says so instead of hiding it."""
    dim_scores = {
        DIMENSION: {
            "score": 70.0,
            "strict": 100.0,
            "checks": 10,
            "failing": 3,
            "strict_failing": 0,
            "tier": 3,
            "detectors": {
                DETECTOR: {
                    "potential": 10,
                    "pass_rate": 0.7,
                    "failing": 3,
                    "weighted_failures": 3.0,
                },
            },
            "strict_detectors": {
                DETECTOR: {
                    "potential": 10,
                    "pass_rate": 1.0,
                    "failing": 0,
                    "weighted_failures": 0.0,
                },
            },
        },
    }

    out = _render_focus(
        capsys,
        monkeypatch,
        dim_scores,
        {"potentials": {"python": {DETECTOR: 10}}},
    )

    assert f"Focus: {DIMENSION} (70.0%)" in out
    assert "fix 3 items (health view)" in out

def test_legacy_dimension_rebuilds_strict_count_from_findings(capsys, monkeypatch):
    """State written before the strict channel was stored still counts wontfixes."""
    state = _state(*(("wontfix",) * 4), potential=4)
    dim = state["dimension_scores"][DIMENSION]
    del dim["strict_failing"]
    del dim["strict_detectors"]

    out = _render_focus(capsys, monkeypatch, state["dimension_scores"], state)

    assert f"Focus: {DIMENSION} (0.0%)" in out
    assert "fix 4 items" in out
    assert "fix 0 items" not in out

def test_unknown_strict_count_reports_no_item_number(capsys, monkeypatch):
    """When the strict count cannot be derived, no zero count is invented.

    A carried-forward dimension keeps a strict score from an earlier scan whose
    findings are no longer in ``work_items``, so neither the strict count nor
    its delta can be recovered.
    """
    dim_scores = {
        DIMENSION: {
            "score": 100.0,
            "strict": 0.0,
            "checks": 10,
            "failing": 0,
            "tier": 3,
            "carried_forward": True,
            "detectors": {
                DETECTOR: {
                    "potential": 10,
                    "pass_rate": 1.0,
                    "failing": 0,
                    "weighted_failures": 0.0,
                },
            },
        },
    }

    out = _render_focus(
        capsys,
        monkeypatch,
        dim_scores,
        {"work_items": {}, "potentials": {"python": {DETECTOR: 10}}},
    )

    assert f"Focus: {DIMENSION} (0.0%)" in out
    assert "fix 0 items" not in out
    assert "strict view counts" in out

def test_rebuild_tolerates_a_corrupt_scan_path():
    """A non-string persisted scope must not raise out of the rebuild."""
    from amussis.engine._scoring.state_integration import (
        rebuild_strict_dimension_payload,
    )

    state = _state(*(("wontfix",) * 4), potential=4)
    stored = state["dimension_scores"][DIMENSION]
    legacy = {
        key: value
        for key, value in stored.items()
        if key not in ("strict_failing", "strict_detectors")
    }
    state["scan_path"] = 7

    rebuilt = rebuild_strict_dimension_payload(state, legacy)

    # The corrupt scope is read as "all findings", so the rebuild still works.
    assert rebuilt is not None
    assert rebuilt["failing"] == stored["strict_failing"]

def test_corrupt_scan_path_does_not_break_the_focus_line(capsys, monkeypatch):
    """A non-string persisted scope must not turn a render into a traceback."""
    state = _state(*(("wontfix",) * 4), potential=4)
    dim = state["dimension_scores"][DIMENSION]
    del dim["strict_failing"]
    del dim["strict_detectors"]
    state["scan_path"] = 7

    out = _render_focus(capsys, monkeypatch, state["dimension_scores"], state)

    assert f"Focus: {DIMENSION} (0.0%)" in out

def test_rebuilt_strict_channel_matches_the_persisted_one():
    """The legacy rebuild produces the same strict channel the writer stores."""
    from amussis.engine._scoring.state_integration import (
        rebuild_strict_dimension_payload,
    )

    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)
    stored = state["dimension_scores"][DIMENSION]
    legacy = {
        key: value
        for key, value in stored.items()
        if key not in ("strict_failing", "strict_detectors")
    }

    rebuilt = rebuild_strict_dimension_payload(state, legacy)

    assert rebuilt is not None
    assert rebuilt["score"] == stored["strict"]
    assert rebuilt["failing"] == stored["strict_failing"]
    assert rebuilt["detectors"] == stored["strict_detectors"]

def test_rebuild_is_refused_when_it_cannot_reproduce_the_stored_score():
    """A payload this state cannot explain keeps its stored channel untouched."""
    from amussis.engine._scoring.state_integration import (
        rebuild_strict_dimension_payload,
    )

    state = _state(potential=10)
    stored = dict(state["dimension_scores"][DIMENSION])
    stored["strict"] = 12.5  # not reproducible from this state's findings
    legacy = {
        key: value
        for key, value in stored.items()
        if key not in ("strict_failing", "strict_detectors")
    }

    assert rebuild_strict_dimension_payload(state, legacy) is None

def test_score_impact_score_key_rescores_the_selected_channel():
    """``score_key`` changes which channel's scores and weights are re-scored."""
    state = _state("open", "open", "wontfix", "wontfix", "wontfix", potential=10)
    dim_scores = state["dimension_scores"]
    potentials = merge_potentials(state["potentials"])

    strict_delta = compute_score_impact(
        _strict_view(dim_scores),
        potentials,
        DETECTOR,
        3,
        score_key="strict",
    )
    lenient_delta = compute_score_impact(dim_scores, potentials, DETECTOR, 3)
    wrong_payload = compute_score_impact(
        dim_scores,
        potentials,
        DETECTOR,
        3,
        score_key="strict",
    )

    assert strict_delta != lenient_delta
    assert strict_delta != wrong_payload

def test_score_impact_defaults_to_the_health_channel():
    """Callers that pass no ``score_key`` keep the previous behaviour."""
    state = _state("open", "wontfix", potential=10)
    dim_scores = state["dimension_scores"]
    potentials = merge_potentials(state["potentials"])

    assert compute_score_impact(
        dim_scores, potentials, DETECTOR, 1
    ) == compute_score_impact(dim_scores, potentials, DETECTOR, 1, score_key="score")

def test_score_impact_treats_a_null_detector_payload_as_no_estimate():
    """A persisted ``detectors: null`` must not crash the estimate.

    ``detectors`` comes from a state file, so any JSON value can reach here. A
    ``None`` map used to raise ``TypeError`` out of ``next``/``status``.
    """
    state = _state("open", potential=10)
    dim_scores = state["dimension_scores"]
    dim_scores[DIMENSION]["detectors"] = None

    assert compute_score_impact(
        dim_scores, merge_potentials(state["potentials"]), DETECTOR, 1
    ) == 0.0

def test_score_impact_treats_a_partial_detector_entry_as_no_estimate():
    """An entry without ``weighted_failures`` cannot be scored; no delta, no crash."""
    state = _state("open", potential=10)
    dim_scores = state["dimension_scores"]
    dim_scores[DIMENSION]["detectors"][DETECTOR] = {"potential": 10}

    assert compute_score_impact(
        dim_scores, merge_potentials(state["potentials"]), DETECTOR, 1
    ) == 0.0

def test_score_impact_treats_a_missing_detector_map_as_no_estimate():
    """A legacy dimension persisted without ``detectors`` reports no estimate."""
    state = _state("open", potential=10)
    dim_scores = state["dimension_scores"]
    del dim_scores[DIMENSION]["detectors"]

    assert compute_score_impact(
        dim_scores, merge_potentials(state["potentials"]), DETECTOR, 1
    ) == 0.0


def test_strict_view_refuses_lenient_weights_without_strict_payload():
    """A legacy dimension has no ``strict_detectors``; a strict delta must be refused.

    ``channel_scoring_view(score_key="strict")`` keeps the dimension but hands
    back its lenient detector payload when the strict one was never persisted.
    Scoring those lenient weights against the strict ``score`` would print a
    number labelled as a strict delta while built from lenient weights. The
    estimate is refused (0.0 = "no estimate"); it is not read as a real delta.
    """
    legacy = {
        DIMENSION: {
            "score": 80.0,
            "strict": 50.0,
            "failing": 2,
            "checks": 10,
            "detectors": {
                DETECTOR: {"failing": 2, "weighted_failures": 2.0, "potential": 10, "checks": 10}
            },
        }
    }
    view = channel_scoring_view(legacy, score_key="strict")
    # The dimension stays in the view so the health pools are not renormalized.
    assert DIMENSION in view
    impact = compute_score_impact(view, {DETECTOR: 10}, DETECTOR, 5, score_key="strict")
    assert impact == 0.0

    # With the strict payload persisted, the same call reports a real delta.
    full = {
        DIMENSION: {
            **legacy[DIMENSION],
            "strict_detectors": {
                DETECTOR: {"failing": 5, "weighted_failures": 5.0, "potential": 10, "checks": 10}
            },
        }
    }
    strict_impact = compute_score_impact(
        channel_scoring_view(full, score_key="strict"), {DETECTOR: 10}, DETECTOR, 5, score_key="strict"
    )
    assert strict_impact > 0


def test_mechanical_focus_impact_is_order_independent():
    """The reported "+X pts" is one detector's true delta, whichever comes first.

    The old loop charged every detector with the dimension's whole issue total
    and returned the first positive result, so the printed delta depended on
    ``target_dim.detectors`` order and was neither the dimension total nor any
    single detector's true delta. Each detector is now estimated against its own
    failing count and the largest wins; its name and count come back so the
    focus line can label the estimate's scope.
    """
    import dataclasses

    from amussis.engine._scoring.policy.core import DIMENSIONS

    dim_scores = {
        DIMENSION: {
            "score": 80.0,
            "strict": 50.0,
            "failing": 3,
            "strict_failing": 6,
            "checks": 20,
            "tier": 3,
            "detectors": {
                "unused": {"failing": 1, "weighted_failures": 4.0, "potential": 5, "checks": 5},
                "smells": {"failing": 2, "weighted_failures": 1.0, "potential": 15, "checks": 15},
            },
            "strict_detectors": {
                "unused": {"failing": 2, "weighted_failures": 4.0, "potential": 5, "checks": 5},
                "smells": {"failing": 4, "weighted_failures": 1.0, "potential": 15, "checks": 15},
            },
        }
    }
    state = {"potentials": {"python": {"unused": 5, "smells": 15}}}
    dim = next(d for d in DIMENSIONS if d.name == DIMENSION)
    index = DIMENSIONS.index(dim)

    results = {}
    try:
        for order in (["unused", "smells"], ["smells", "unused"]):
            DIMENSIONS[index] = dataclasses.replace(dim, detectors=order)
            results[tuple(order)] = status_render._mechanical_focus_impact(
                lowest_name=DIMENSION, dim_scores=dim_scores, state=state, score_key="strict"
            )
    finally:
        DIMENSIONS[index] = dim

    assert results[("unused", "smells")] == results[("smells", "unused")]
    impact, detector, count = results[("unused", "smells")]
    # It equals the best single-detector delta, not the whole-dimension total.
    view = channel_scoring_view(dim_scores, score_key="strict")
    per_detector = {
        det: compute_score_impact(view, {"unused": 5, "smells": 15}, det, cnt, score_key="strict")
        for det, cnt in (("unused", 2), ("smells", 4))
    }
    winner = max(per_detector, key=per_detector.get)
    assert (impact, detector, count) == (per_detector[winner], winner, {"unused": 2, "smells": 4}[winner])

    # Equal-scoring detectors must still pick a deterministic winner, not
    # whichever the registry lists first.
    tied = {
        DIMENSION: {
            "score": 80.0,
            "strict": 50.0,
            "failing": 4,
            "strict_failing": 4,
            "checks": 20,
            "tier": 3,
            "detectors": {
                det: {"failing": 2, "weighted_failures": 2.0, "potential": 10, "checks": 10}
                for det in ("aaa", "bbb")
            },
            "strict_detectors": {
                det: {"failing": 2, "weighted_failures": 2.0, "potential": 10, "checks": 10}
                for det in ("aaa", "bbb")
            },
        }
    }
    tied_state = {"potentials": {"python": {"aaa": 10, "bbb": 10}}}
    tied_results = {}
    try:
        for order in (["aaa", "bbb"], ["bbb", "aaa"]):
            DIMENSIONS[index] = dataclasses.replace(dim, detectors=order)
            tied_results[tuple(order)] = status_render._mechanical_focus_impact(
                lowest_name=DIMENSION, dim_scores=tied, state=tied_state, score_key="strict"
            )
    finally:
        DIMENSIONS[index] = dim
    assert tied_results[("aaa", "bbb")] == tied_results[("bbb", "aaa")]
    tied_impact, tied_detector, tied_count = tied_results[("aaa", "bbb")]
    assert (tied_detector, tied_count) == ("aaa", 2)
    assert tied_impact > 0


def test_focus_line_labels_a_single_detector_delta_with_its_scope(capsys, monkeypatch):
    """A detector-scoped delta cannot be read as the dimension-total gain.

    The dimension reports six strict failures, but the best estimate comes from
    fixing only ``unused``'s two. Pairing "+45.0 pts" with "fix 6 items" would
    mislabel the number; the line names the detector and shows both counts.
    """
    dim_scores = {
        DIMENSION: {
            "score": 80.0,
            "strict": 50.0,
            "failing": 3,
            "strict_failing": 6,
            "checks": 20,
            "tier": 3,
            "detectors": {
                "unused": {"failing": 1, "weighted_failures": 4.0, "potential": 5, "checks": 5},
                "smells": {"failing": 2, "weighted_failures": 1.0, "potential": 15, "checks": 15},
            },
            "strict_detectors": {
                "unused": {"failing": 2, "weighted_failures": 4.0, "potential": 5, "checks": 5},
                "smells": {"failing": 4, "weighted_failures": 1.0, "potential": 15, "checks": 15},
            },
        }
    }
    state = {"potentials": {"python": {"unused": 5, "smells": 15}}}
    out = _render_focus(capsys, monkeypatch, dim_scores, state)
    assert f"Focus: {DIMENSION} (50.0%)" in out
    assert "fix 2 unused issues of 6 (strict view)" in out
    assert "for +45.0 pts" in out
