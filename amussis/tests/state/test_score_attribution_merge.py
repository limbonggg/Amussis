"""Merge-level score attribution: persisted payload and score invariance.

Two scans, one state. The second scan fixes two findings, adds one, and excludes
a whole directory; the payload must explain exactly those three movements, keep
the exclusion out of ``resolved_findings``, and leave every computed score byte
for byte where it was.
"""

from __future__ import annotations

import copy
import json

import pytest

import amussis.engine._state.merge as merge_mod
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.merge_history import refresh_scan_history_scores
from amussis.state import MergeScanOptions, empty_state

SCAN_ONE_POTENTIALS = {"unused": 20, "cycles": 20, "dupes": 10}
SCAN_TWO_POTENTIALS = {"unused": 20, "cycles": 12, "dupes": 10}

_SCORE_KEYS = (
    "overall_score",
    "objective_score",
    "strict_score",
    "verified_strict_score",
    "dimension_scores",
    "subjective_assessments",
    "stats",
)


def _issue(detector: str, file: str, name: str) -> dict:
    return make_issue(
        detector,
        file,
        name,
        tier=3,
        confidence="medium",
        summary="synthetic finding",
    )


def _scan_one() -> list[dict]:
    return (
        [_issue("unused", "a.py", f"n{index}") for index in range(2)]
        + [_issue("unused", "b.py", f"n{index}") for index in range(2)]
        + [_issue("cycles", "billing/x.py", f"n{index}") for index in range(3)]
    )


def _scan_two() -> list[dict]:
    # a.py's two findings were edited away, one new finding appeared in dup.py,
    # and billing/ left the scan scope.
    return [_issue("unused", "b.py", f"n{index}") for index in range(2)] + [
        _issue("dupes", "dup.py", "n0")
    ]


def _merge_first(state: dict) -> dict:
    return merge_mod.merge_scan(
        state,
        _scan_one(),
        MergeScanOptions(lang="python", potentials=dict(SCAN_ONE_POTENTIALS)),
    )


def _merge_second(state: dict) -> dict:
    return merge_mod.merge_scan(
        state,
        _scan_two(),
        MergeScanOptions(
            lang="python",
            potentials=dict(SCAN_TWO_POTENTIALS),
            exclude=("billing/",),
            attested_excludes=("billing/",),
        ),
    )


def _two_scan_fixture() -> dict:
    state = empty_state()
    _merge_first(state)
    _merge_second(state)
    return state


def _score_fingerprint(state: dict) -> str:
    return json.dumps(
        {key: state.get(key) for key in _SCORE_KEYS},
        sort_keys=True,
        default=str,
    )


def _history_fingerprint(state: dict) -> str:
    history = copy.deepcopy(state["scan_history"])
    for entry in history:
        entry.pop("score_attribution", None)
        entry.pop("timestamp", None)
    return json.dumps(history, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# The acceptance fixture
# ---------------------------------------------------------------------------


def test_second_scan_names_exactly_the_three_movements():
    state = _two_scan_fixture()
    payload = state["scan_history"][-1]["score_attribution"]
    movers = {mover["detector"]: mover for mover in payload["top_movers"]}

    assert set(movers) == {"unused", "dupes", "cycles"}
    # Two findings edited away: the score rises.
    assert movers["unused"]["direction"] == "up"
    assert movers["unused"]["effect"] > 0
    # One finding appeared: the score falls.
    assert movers["dupes"]["direction"] == "down"
    assert movers["dupes"]["effect"] < 0
    # The excluded directory raised the score through the denominator.
    assert movers["cycles"]["direction"] == "up"
    assert movers["cycles"]["kind"] == "scope"

    assert payload["new_findings"] == 1
    assert payload["resolved_findings"] == 2
    assert payload["transitions"] == {
        "open->auto_resolved_unverified": 2,
        "open->auto_resolved_verified": 3,
    }
    assert payload["denominator_movement"] == {
        "cycles": {"before": 20, "after": 12, "delta": -8}
    }
    # The excluded findings left the failing set, but they are not progress.
    assert payload["failing_delta_by_detector"]["cycles"] == {
        "before": 3,
        "after": 0,
        "delta": -3,
    }
    assert all("fixed" not in key for key in payload["transitions"])
    assert "vanished without verification" in movers["unused"]["reason"]


def test_payload_scores_are_the_persisted_scores():
    state = _two_scan_fixture()
    payload = state["scan_history"][-1]["score_attribution"]

    assert payload["mode"] == "lenient"
    assert payload["score_channel"] == "mechanical"
    assert payload["score_after"] == state["objective_score"]
    assert payload["score_before"] == state["scan_history"][-2]["objective_score"]
    assert round(payload["score_after"] - payload["score_before"], 1) == payload[
        "net_delta"
    ]


def test_unmeasured_scan_does_not_fabricate_a_movement():
    """A carried score is the baseline; an unscanned state's 100 is not.

    Scan 1 measures 96.5. Scan 2 measures nothing, so the product carries 96.5
    forward. Scan 3 is the same real scan as scan 1: the score does not move,
    and `score_before` must be the carried 96.5 — not the empty-attribution
    sentinel 100.0, which would report a phantom -3.5.
    """
    state = empty_state()
    failure = _issue("unused", "a.py", "n0")
    _merge = merge_mod.merge_scan

    _merge(
        state,
        [failure],
        MergeScanOptions(lang="python", potentials={"unused": 20}),
    )
    assert state["objective_score"] == 96.5
    _merge(state, [], MergeScanOptions(lang="python", potentials={}))
    assert state["objective_score"] == 96.5
    _merge(
        state,
        [failure],
        MergeScanOptions(lang="python", potentials={"unused": 20}),
    )

    payload = state["scan_history"][-1]["score_attribution"]

    assert state["objective_score"] == 96.5
    assert payload["score_before"] == state["scan_history"][-2]["objective_score"]
    assert payload["score_after"] == 96.5
    assert payload["net_delta"] == 0.0
    assert payload["top_movers"] == []


def test_reconciled_score_drops_a_stale_attribution():
    """An explanation must not outlive the score it explained."""
    state = _two_scan_fixture()
    entry = state["scan_history"][-1]
    assert "score_attribution" in entry

    # A disposition reconcile changes the score without a scan.
    state["objective_score"] = 88.8
    refresh_scan_history_scores(state)

    assert entry["objective_score"] == 88.8
    assert "score_attribution" not in entry


def test_reconcile_that_leaves_the_score_keeps_the_attribution():
    state = _two_scan_fixture()

    refresh_scan_history_scores(state)

    assert "score_attribution" in state["scan_history"][-1]


def test_reopened_uses_the_product_vocabulary():
    """The mission and `ScanDiff` say `reopened`; the payload must too."""
    state = empty_state()
    _merge_first(state)
    issue = _scan_one()[0]
    state["work_items"][issue["id"]]["status"] = "auto_resolved"
    state["work_items"][issue["id"]]["resolution_kind"] = None
    merge_mod.merge_scan(
        state,
        [{**issue, "status": "open", "resolution_kind": None}],
        MergeScanOptions(lang="python", potentials=dict(SCAN_ONE_POTENTIALS)),
    )

    payload = state["scan_history"][-1]["score_attribution"]

    assert payload["reopened"] == 1
    assert "reopenings" not in payload


def test_first_scan_records_no_attribution():
    state = empty_state()
    _merge_first(state)

    assert "score_attribution" not in state["scan_history"][-1]
    assert len(state["scan_history"]) == 1


# ---------------------------------------------------------------------------
# Score invariance
# ---------------------------------------------------------------------------


def test_computed_scores_are_identical_with_and_without_attribution(monkeypatch):
    with_attribution = _two_scan_fixture()

    class _NeutralAttribution:
        def to_payload(self) -> dict:
            return {}

    monkeypatch.setattr(
        merge_mod,
        "compute_score_attribution",
        lambda *args, **kwargs: _NeutralAttribution(),
    )
    without_attribution = _two_scan_fixture()

    assert _score_fingerprint(with_attribution) == _score_fingerprint(
        without_attribution
    )
    assert _history_fingerprint(with_attribution) == _history_fingerprint(
        without_attribution
    )
    # The arms did differ: only one recorded a payload.
    assert with_attribution["scan_history"][-1]["score_attribution"] != {}
    assert without_attribution["scan_history"][-1]["score_attribution"] == {}


# ---------------------------------------------------------------------------
# Degenerate and edge inputs
# ---------------------------------------------------------------------------


def test_scans_without_potentials_or_items_do_not_crash():
    state = empty_state()
    merge_mod.merge_scan(state, [], MergeScanOptions())
    merge_mod.merge_scan(state, [], MergeScanOptions())

    payload = state["scan_history"][-1]["score_attribution"]

    # A state that never measured carries its persisted default (0.0), not the
    # pure function's unscanned sentinel of 100: the payload must describe the
    # numbers the entry beside it shows.
    assert payload["score_before"] == state["scan_history"][-2]["objective_score"]
    assert payload["score_after"] == state["objective_score"]
    assert payload["net_delta"] == 0.0
    assert payload["top_movers"] == []


def test_history_trim_keeps_the_payload():
    state = empty_state()
    for index in range(21):
        merge_mod.merge_scan(
            state,
            [_issue("unused", f"f{index}.py", "n0")],
            MergeScanOptions(lang="python", potentials={"unused": 20}),
        )

    assert state["scan_count"] == 21
    assert len(state["scan_history"]) == 20
    assert "score_attribution" in state["scan_history"][-1]
    assert state["scan_history"][-1]["score_attribution"]["score_after"] == state[
        "objective_score"
    ]


def test_narrowed_scan_scope_is_reported_as_scope_not_work():
    state = empty_state()
    out_of_scope = _issue("unused", "a.py", "n0")
    merge_mod.merge_scan(
        state,
        [out_of_scope, _issue("unused", "sub/b.py", "n1")],
        MergeScanOptions(lang="python", potentials={"unused": 20}),
    )
    merge_mod.merge_scan(
        state,
        [_issue("unused", "sub/b.py", "n1")],
        MergeScanOptions(lang="python", scan_path="sub", potentials={"unused": 20}),
    )

    payload = state["scan_history"][-1]["score_attribution"]

    assert payload["score_after"] == state["objective_score"]
    # a.py fell out of the compared scope; it was not resolved.
    assert payload["resolved_findings"] == 0
    assert payload["failing_delta_by_detector"]["unused"] == {
        "before": 2,
        "after": 1,
        "delta": -1,
    }
    assert payload["top_movers"][0]["kind"] == "scope"
    assert "left the scored population" in payload["top_movers"][0]["reason"]
    # The record is still open in state: nothing claimed the work was done.
    assert state["work_items"][out_of_scope["id"]]["status"] == "open"


# ---------------------------------------------------------------------------
# Wave-72: a partial scan carries the dimensions it skipped (F1)
# ---------------------------------------------------------------------------

CARRY_POTENTIALS = {"unused": 20, "dupes": 100}
CARRY_FAST_POTENTIALS = {"unused": 20}


def _carry_fixture(tmp_path) -> dict:
    """Full scan measures Duplication below 100; the fast scan carries it.

    The duplicated file is gone by the fast scan, so the open Duplication
    finding leaves the scored population as a verified ``file_deleted``
    resolution while the skipped Dupes phase cannot re-measure the dimension.
    ``_materialize_dimension_scores`` therefore carries the prior row, and the
    published ``objective_score`` does not move.
    """
    state = empty_state()
    source = tmp_path / "big.py"
    source.write_text("duplicate\n")
    merge_mod.merge_scan(
        state,
        [_issue("dupes", "big.py", "d0")],
        MergeScanOptions(lang="python", potentials=dict(CARRY_POTENTIALS)),
    )
    source.unlink()
    merge_mod.merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials=dict(CARRY_FAST_POTENTIALS),
            project_root=str(tmp_path),
            force_resolve=True,
        ),
    )
    return state


def test_skip_slow_scan_reports_the_carried_pair(tmp_path):
    """The payload endpoints are the two entries' ``objective_score`` values.

    Deriving the pair from the current potentials alone drops the carried
    Duplication row, so the same scan reads 99.4 -> 100.0 (+0.6) while the
    persisted score (and the quartet beside the payload) did not move.
    """
    state = _carry_fixture(tmp_path)
    first, second = state["scan_history"][-2], state["scan_history"][-1]
    payload = second["score_attribution"]

    # Non-vacuous fixture: the first scan measured Duplication below 100, and
    # the fast scan carried it at the same aggregate.
    assert first["objective_score"] < 100.0
    assert state["dimension_scores"]["Duplication"]["status"] == "carried_forward"
    assert second["objective_score"] == first["objective_score"]

    assert payload["score_before"] == first["objective_score"]
    assert payload["score_after"] == second["objective_score"]
    assert payload["net_delta"] == 0.0
    # A score that did not move has nothing to explain.
    assert payload["top_movers"] == []


def test_scan_after_carry_attributes_the_published_movement(tmp_path):
    """A later finding moves the full pool, not the renormalized remainder.

    The carried Duplication row keeps its weight, so the ``unused`` finding's
    one-point effect is projected through the same shares that produced the
    published 99.4 -> 98.8. Re-deriving from the fast scan's potentials alone
    projects through Code quality at full weight and reports -3 against a
    -0.6 movement.
    """
    state = _carry_fixture(tmp_path)
    before = state["objective_score"]
    merge_mod.merge_scan(
        state,
        [_issue("unused", "new.py", "u0")],
        MergeScanOptions(lang="python", potentials=dict(CARRY_FAST_POTENTIALS)),
    )
    after = state["objective_score"]
    payload = state["scan_history"][-1]["score_attribution"]

    assert after < before
    assert payload["score_before"] == before
    assert payload["score_after"] == after
    assert payload["net_delta"] == round(after - before, 1)
    # The carried row is still in the pool the pair was computed from.
    assert state["dimension_scores"]["Duplication"]["status"] == "carried_forward"

    movers = payload["top_movers"]
    assert [mover["detector"] for mover in movers] == ["unused"]
    # Every mover effect is rounded to a whole point, so one point per mover is
    # the tolerance the explanation must stay inside. The two fast scans carry
    # the same `unused` potential, so no sample-weight drift competes with the
    # projection here (weight drift is documented as a separate residual).
    assert abs(sum(mover["effect"] for mover in movers) - payload["net_delta"]) <= len(
        movers
    )
