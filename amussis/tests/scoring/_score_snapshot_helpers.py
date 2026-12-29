"""Shared score-snapshot patch and assertion helpers for scoring tests."""

from __future__ import annotations

import amussis.state_score_snapshot as state_score_snapshot_mod


def patch_canonical_score_getters(monkeypatch) -> None:
    monkeypatch.setattr(
        state_score_snapshot_mod, "get_overall_score", lambda _state: 81.0
    )
    monkeypatch.setattr(
        state_score_snapshot_mod, "get_objective_score", lambda _state: 73.0
    )
    monkeypatch.setattr(
        state_score_snapshot_mod, "get_strict_score", lambda _state: 69.0
    )
    monkeypatch.setattr(
        state_score_snapshot_mod, "get_verified_strict_score", lambda _state: 64.0
    )


def assert_canonical_score_snapshot(snapshot, module) -> None:
    assert snapshot == module.ScoreSnapshot(
        overall=81.0,
        objective=73.0,
        strict=69.0,
        verified=64.0,
    )
