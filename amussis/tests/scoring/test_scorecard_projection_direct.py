"""Direct tests for scorecard projection helpers."""

from __future__ import annotations

from amussis.engine.scorecard.projection import (
    all_subjective_entries,
    dimension_cli_key,
    scorecard_dimension_cli_keys,
    scorecard_dimensions_payload,
    scorecard_subjective_entries,
)


def test_dimension_cli_key_maps_display_name():
    assert dimension_cli_key("Logic clarity") == "logic_clarity"
    assert dimension_cli_key("Custom Dimension!") == "custom_dimension"


def test_elegance_dimension_cli_keys_use_components():
    keys = scorecard_dimension_cli_keys(
        "Elegance",
        {
            "detectors": {
                "subjective_assessment": {
                    "components": ["High elegance", "Mid elegance"],
                }
            }
        },
    )
    assert keys == ["high_level_elegance", "mid_level_elegance"]


def test_abstraction_dimension_cli_keys_use_components():
    keys = scorecard_dimension_cli_keys(
        "Abstraction fit",
        {
            "detectors": {
                "subjective_assessment": {
                    "components": [
                        "Abstraction Leverage",
                        "Delegation Density",
                        "Definition Directness",
                        "Type Discipline",
                    ],
                }
            }
        },
    )
    assert keys == ["abstraction_fitness"]


def test_scorecard_payload_includes_subjective_rows():
    state = {
        "scan_history": [{"lang": "python"}],
        "dimension_scores": {
            "File health": {
                "score": 98.0,
                "strict": 98.0,
                "checks": 10,
                "failing": 1,
                "tier": 3,
                "detectors": {"structural": {}},
            },
            "Naming quality": {
                "score": 96.0,
                "strict": 95.0,
                "checks": 50,
                "failing": 2,
                "tier": 4,
                "detectors": {
                    "subjective_assessment": {
                        "potential": 50,
                        "pass_rate": 0.96,
                        "failing": 2,
                        "weighted_failures": 2.0,
                        "components": [],
                    }
                },
            },
        },
    }
    entries = scorecard_subjective_entries(state)
    assert any(entry["name"] == "Naming quality" for entry in entries)

    payload = scorecard_dimensions_payload(state)
    naming = next(row for row in payload if row["name"] == "Naming quality")
    assert naming["subjective"] is True
    assert naming["cli_keys"] == ["naming_quality"]


def test_nonzero_assessment_stays_measured_when_placeholder_flag_is_persisted():
    """A non-zero score is a real measurement, never hidden by a stale flag."""
    for metadata in (
        {"placeholder": True},
        {
            "dimension_key": "naming_quality",
            "components": ["Naming", "API"],
            "placeholder": True,
        },
    ):
        data = {
            "Naming quality": {
                "score": 80.0,
                "strict": 80.0,
                "checks": 10,
                "failing": 0,
                "detectors": {"subjective_assessment": metadata},
            }
        }
        state = {"dimension_scores": data}

        for entries in (
            all_subjective_entries(state, dim_scores=data),
            scorecard_subjective_entries(state, dim_scores=data),
        ):
            assert [entry["placeholder"] for entry in entries] == [False]

        payload = scorecard_dimensions_payload(state, dim_scores=data)
        naming = next(row for row in payload if row["name"] == "Naming quality")
        assert naming["placeholder"] is False


def test_corrupt_strict_never_borrows_the_lenient_channel():
    """A present-but-corrupt ``strict`` is unknown, not the lenient score.

    Strict is at most lenient, so substituting the lenient number for an
    unreadable strict would report a better-than-real measurement — the same
    channel mix ``merge_history._history_score_row`` and ``next/render_scoring``
    refuse. The two projections answer differently on purpose: the entry
    carries ``None`` so ranking/filter consumers skip it, while the JSON payload
    keeps its declared numeric shape and degrades to the 0.0 absent default an
    unreadable ``score`` gets. An *absent* ``strict`` keeps the stored
    convention (the lenient score) in both.
    """
    detectors = {"subjective_assessment": {"dimension_key": "naming_quality"}}
    for corrupt in ("x", 500, -5, float("nan"), True):
        data = {"Naming quality": {"score": 80.0, "strict": corrupt, "checks": 10, "failing": 2, "detectors": detectors}}
        state = {"dimension_scores": data}

        entry = all_subjective_entries(state, dim_scores=data)[0]
        assert entry["strict"] is None, corrupt

        payload = scorecard_dimensions_payload(state, dim_scores=data)[0]
        assert payload["strict"] == 0.0, corrupt

    absent = {"Naming quality": {"score": 80.0, "checks": 10, "failing": 2, "detectors": detectors}}
    state = {"dimension_scores": absent}
    assert all_subjective_entries(state, dim_scores=absent)[0]["strict"] == 80.0
    assert scorecard_dimensions_payload(state, dim_scores=absent)[0]["strict"] == 80.0
