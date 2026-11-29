"""Resolution-order tests for ``target_strict_for_state``.

The state file's ``config`` key is deleted by config migration, so the only
surviving per-state source of the target is the derived
``subjective_integrity.target_score`` that scan keeps in sync.
"""

from __future__ import annotations

from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE, target_strict_for_state


def test_reads_derived_integrity_target() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert target_strict_for_state(state) == 95.0


def test_explicit_config_wins_over_state() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert target_strict_for_state(state, config={"target_strict_score": 90}) == 90.0


def test_config_without_key_falls_through_to_state() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert target_strict_for_state(state, config={"ignore": []}) == 95.0


def test_legacy_state_config_channel_is_ignored() -> None:
    state = {
        "config": {"target_strict_score": 95},
        "subjective_integrity": {"target_score": 91.0},
    }

    assert target_strict_for_state(state) == 91.0
    assert target_strict_for_state({"config": {"target_strict_score": 95}}) == (
        DEFAULT_TARGET_STRICT_SCORE
    )


def test_missing_or_invalid_target_falls_back_to_default() -> None:
    assert target_strict_for_state({}) == DEFAULT_TARGET_STRICT_SCORE
    assert target_strict_for_state(None) == DEFAULT_TARGET_STRICT_SCORE
    assert (
        target_strict_for_state({"subjective_integrity": {"target_score": None}})
        == DEFAULT_TARGET_STRICT_SCORE
    )
    assert (
        target_strict_for_state({"subjective_integrity": {"target_score": "95"}})
        == DEFAULT_TARGET_STRICT_SCORE
    )
    assert (
        target_strict_for_state({"subjective_integrity": {"target_score": True}})
        == DEFAULT_TARGET_STRICT_SCORE
    )


def test_target_is_clamped_to_valid_range() -> None:
    assert target_strict_for_state({"subjective_integrity": {"target_score": 120}}) == 100.0
    assert target_strict_for_state({"subjective_integrity": {"target_score": -5}}) == 0.0
