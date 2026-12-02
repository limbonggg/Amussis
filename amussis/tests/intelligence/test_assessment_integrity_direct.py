"""Direct tests for subjective at-target integrity helpers, driven unstubbed."""

from __future__ import annotations

from amussis.app.commands.review.importing.cmd import _SCORECARD_SUBJECTIVE_AT_TARGET
from amussis.app.commands.scan.reporting import dimensions as reporting_dimensions
from amussis.intelligence import integrity as subjective_integrity
from amussis.intelligence.review.assessment_integrity import (
    bind_scorecard_subjective_at_target,
    subjective_at_target_dimensions,
)

def _scored_dim(score: float, *, strict: object = None, checks: int = 5) -> dict:
    data = {
        "score": score,
        "checks": checks,
        "failing": 1,
        "detectors": {"subjective_assessment": {}},
    }
    if strict is not None:
        data["strict"] = strict
    return data

def _at_target(dim_scores: dict, target: float) -> list[dict]:
    return subjective_at_target_dimensions(
        {"dimension_scores": dim_scores},
        dim_scores,
        target=target,
        scorecard_subjective_entries_fn=reporting_dimensions.scorecard_subjective_entries,
        matches_target_score_fn=subjective_integrity.matches_target_score,
    )

def test_threshold_keeps_only_scores_within_target_tolerance():
    dim_scores = {
        "Abstraction fit": _scored_dim(90.0, strict=90.0),
        "Test strategy": _scored_dim(74.0, strict=74.0),
        "Contracts": _scored_dim(89.5, strict=90.05),
        "Logic clarity": _scored_dim(90.1, strict=90.1),
    }

    rows = _at_target(dim_scores, target=90.0)

    assert [row["name"] for row in rows] == ["Abstraction fit", "Contracts"]
    assert rows[1]["score"] == 90.05

def test_strict_score_decides_not_display_score():
    dim_scores = {
        "Contracts": _scored_dim(75.0, strict=90.0),
        "Abstraction fit": _scored_dim(90.0, strict=40.0),
    }

    rows = _at_target(dim_scores, target=90.0)

    assert [row["name"] for row in rows] == ["Contracts"]
    assert rows[0]["score"] == 90.0

def test_placeholder_and_unreadable_strict_rows_are_skipped():
    dim_scores = {
        "Abstraction fit": {
            "score": 90.0,
            "strict": 90.0,
            "checks": 3,
            "failing": 0,
            "detectors": {"subjective_assessment": {"placeholder": True}},
        },
        "Test strategy": _scored_dim(90.0, strict="n/a"),
        "Contracts": _scored_dim(90.0, strict=90.0),
    }

    rows = _at_target(dim_scores, target=90.0)

    assert [row["name"] for row in rows] == ["Contracts"]
    assert rows[0]["cli_keys"] == ["contract_coherence"]

def test_rows_without_strict_fall_back_to_score_and_corrupt_scores_are_dropped():
    dim_scores = {
        "Contracts": {"score": 90.0, "checks": 5, "detectors": {"subjective_assessment": {}}},
        "Type safety": {"checks": 5, "detectors": {"subjective_assessment": {}}},
        "Dep health": {"score": 500, "strict": 500, "checks": 5, "detectors": {"subjective_assessment": {}}},
    }

    rows = _at_target(dim_scores, target=90.0)
    assert [row["name"] for row in rows] == ["Contracts"]

    # A persisted 500 is corrupt, not a measurement: it must not count as
    # at-target even when it equals the configured target.
    assert _at_target(dim_scores, target=500.0) == []

def test_single_argument_form_treats_input_as_bare_dim_scores():
    """The ``dim_scores=None`` branch synthesizes state from the first argument:
    it must be bare ``{dimension: row}``, not a full state dict."""
    dim_scores = {"Abstraction fit": _scored_dim(90.0, strict=90.0)}

    rows = subjective_at_target_dimensions(
        dim_scores,
        None,
        target=90.0,
        scorecard_subjective_entries_fn=reporting_dimensions.scorecard_subjective_entries,
        matches_target_score_fn=subjective_integrity.matches_target_score,
    )

    assert [row["name"] for row in rows] == ["Abstraction fit"]
    assert rows[0]["cli_keys"] == ["abstraction_fitness"]

def test_bind_wires_the_declared_real_dependencies():
    bound = bind_scorecard_subjective_at_target(
        reporting_dimensions_mod=reporting_dimensions,
        subjective_integrity_mod=subjective_integrity,
    )
    state = {"dimension_scores": {"Contracts": _scored_dim(90.0, strict=90.0)}}

    rows = bound(state, state["dimension_scores"], target=90.0)

    assert [row["name"] for row in rows] == ["Contracts"]

def test_import_cmd_binding_resolves_the_real_scorecard_pipeline():
    state = {
        "dimension_scores": {
            "Abstraction fit": _scored_dim(90.0, strict=90.0),
            "Test strategy": _scored_dim(12.0, strict=12.0),
        }
    }

    rows = _SCORECARD_SUBJECTIVE_AT_TARGET(
        state, state["dimension_scores"], target=90.0
    )

    assert [row["name"] for row in rows] == ["Abstraction fit"]
    assert rows[0]["cli_keys"] == ["abstraction_fitness"]
