"""Operator-scope resolution tests for ``target_strict_for_state``.

The strict target is operator-scoped: it resolves from explicit operator
config or the documented default, never from ``subjective_integrity`` in
the repo-writable state file. A scanned repo (or an agent inside it)
lowering that persisted value must not lower the gate.
"""

from __future__ import annotations

from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE, target_strict_for_state


def test_state_target_is_ignored_without_operator_config() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert target_strict_for_state(state) == DEFAULT_TARGET_STRICT_SCORE


def test_maliciously_lowered_state_target_does_not_lower_gate() -> None:
    state = {"subjective_integrity": {"target_score": 0}}

    assert target_strict_for_state(state) == DEFAULT_TARGET_STRICT_SCORE
    assert (
        target_strict_for_state(state, config={"target_strict_score": 90}) == 90.0
    )


def test_explicit_config_wins_over_state() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert target_strict_for_state(state, config={"target_strict_score": 90}) == 90.0


def test_config_without_key_ignores_state() -> None:
    state = {"subjective_integrity": {"target_score": 95.0}}

    assert (
        target_strict_for_state(state, config={"ignore": []})
        == DEFAULT_TARGET_STRICT_SCORE
    )


def test_legacy_state_config_channel_is_ignored() -> None:
    state = {
        "config": {"target_strict_score": 95},
        "subjective_integrity": {"target_score": 91.0},
    }

    assert target_strict_for_state(state) == DEFAULT_TARGET_STRICT_SCORE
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


def test_operator_config_file_wins_over_tampered_state(tmp_path, monkeypatch) -> None:
    operator_file = tmp_path / "operator-config.json"
    operator_file.write_text('{"target_strict_score": 95}', encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_file))
    state = {"subjective_integrity": {"target_score": 0}}

    assert target_strict_for_state(state) == 95.0
    # An explicit caller config still wins over the operator file.
    assert target_strict_for_state(state, config={"target_strict_score": 90}) == 90.0


def test_operator_config_target_is_clamped_to_valid_range() -> None:
    assert (
        target_strict_for_state({}, config={"target_strict_score": 120}) == 100.0
    )
    assert target_strict_for_state({}, config={"target_strict_score": -5}) == 0.0
