"""Direct coverage for the public state scoring facade."""

from __future__ import annotations

import amussis.state_score_snapshot as state_score_snapshot_mod
import amussis.state_scoring as state_scoring_mod
from amussis.engine._state.scoring import suppression_metrics as engine_suppression_metrics
from amussis.tests.scoring._score_snapshot_helpers import (
    assert_canonical_score_snapshot,
    patch_canonical_score_getters,
)


def test_score_snapshot_reads_the_canonical_snapshot_seam(monkeypatch) -> None:
    """``state_scoring`` must delegate the four-score read, not re-implement it.

    The getters live in ``amussis.state_score_snapshot``; patching them there is
    the one seam. A second implementation inside ``state_scoring`` ignored that
    patch and could drift from the canonical read.
    """
    state = {"issues": {}}
    patch_canonical_score_getters(monkeypatch)

    snapshot = state_scoring_mod.score_snapshot(state)

    assert_canonical_score_snapshot(snapshot, state_scoring_mod)
    assert state_scoring_mod.score_snapshot is state_score_snapshot_mod.score_snapshot
    assert (
        state_scoring_mod.measured_score_snapshot
        is state_score_snapshot_mod.measured_score_snapshot
    )
    assert "score_snapshot" in state_scoring_mod.__all__
    assert "measured_score_snapshot" in state_scoring_mod.__all__


def test_measured_score_snapshot_abstains_through_the_scoring_facade() -> None:
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["scan_metadata"] = {"source": "empty"}

    assert state_scoring_mod.measured_score_snapshot(state) == (None, None, None, None)


def test_state_scoring_reexports_suppression_metrics() -> None:
    assert state_scoring_mod.suppression_metrics is engine_suppression_metrics
