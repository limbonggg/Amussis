"""Direct tests for scorecard projection helpers."""

from __future__ import annotations

from amussis.app.output import dimensions as reporting_dimensions
from amussis.engine.scorecard.dimensions import prepare_scorecard_dimensions
from amussis.engine.scorecard.projection import (
    all_subjective_entries,
    dimension_cli_key,
    scorecard_dimension_cli_keys,
    scorecard_dimensions_payload,
    scorecard_subjective_entries,
)
from amussis.intelligence import integrity as subjective_integrity
from amussis.intelligence.review.assessment_integrity import (
    subjective_at_target_dimensions,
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


def test_nonzero_assessment_respects_persisted_placeholder_flag():
    """Persisted placeholder metadata is authoritative even on a nonzero row."""
    file_health = {
        "score": 90.0,
        "strict": 90.0,
        "checks": 4,
        "failing": 0,
        "tier": 3,
        "detectors": {"structural": {}},
    }
    for metadata in (
        {"placeholder": True},
        {
            "dimension_key": "naming_quality",
            "components": ["Naming", "API"],
            "placeholder": True,
        },
    ):
        data = {
            "File health": file_health,
            "Naming quality": {
                "score": 80.0,
                "strict": 80.0,
                "checks": 10,
                "failing": 0,
                "detectors": {"subjective_assessment": metadata},
            },
        }
        state = {"dimension_scores": data}

        entries = all_subjective_entries(state, dim_scores=data)
        assert [entry["placeholder"] for entry in entries] == [True]
        assert scorecard_subjective_entries(state, dim_scores=data) == []

        payload = scorecard_dimensions_payload(state, dim_scores=data)
        assert [row["name"] for row in payload] == ["File health"]

    for metadata in (
        {"dimension_key": "naming_quality"},
        {
            "dimension_key": "naming_quality",
            "components": ["Naming", "API"],
            "placeholder": False,
        },
    ):
        data = {
            "File health": file_health,
            "Naming quality": {
                "score": 80.0,
                "strict": 80.0,
                "checks": 10,
                "failing": 0,
                "detectors": {"subjective_assessment": metadata},
            },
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


def test_measured_zero_subjective_dimension_stays_visible():
    for metadata in ({"placeholder": False}, {}):
        data = {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "checks": 10,
                "failing": 0,
                "detectors": {"subjective_assessment": metadata},
            }
        }
        state = {"dimension_scores": data}

        assert [name for name, _ in prepare_scorecard_dimensions(state)] == [
            "Naming quality"
        ]
        entries = scorecard_subjective_entries(state, dim_scores=data)
        assert [(entry["name"], entry["placeholder"]) for entry in entries] == [
            ("Naming quality", False)
        ]


def test_collapsed_aggregate_stays_visible_only_when_a_component_is_measured():
    state = {
        "scan_history": [{"lang": "python"}],
        "dimension_scores": {
            "High elegance": {
                "score": 80.0,
                "strict": 80.0,
                "checks": 10,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
            "Mid elegance": {
                "score": 0.0,
                "strict": 0.0,
                "checks": 0,
                "failing": 0,
                "detectors": {"subjective_assessment": {"placeholder": True}},
            },
            "Low elegance": {
                "score": 0.0,
                "strict": 0.0,
                "checks": 0,
                "failing": 0,
                "detectors": {"subjective_assessment": {"placeholder": True}},
            },
        },
    }
    rows = prepare_scorecard_dimensions(state)
    assert [name for name, _ in rows] == ["Elegance"]

    state["dimension_scores"]["High elegance"] = {
        **state["dimension_scores"]["High elegance"],
        "score": 0.0,
        "strict": 0.0,
        "checks": 0,
        "detectors": {"subjective_assessment": {"placeholder": True}},
    }
    assert prepare_scorecard_dimensions(state) == []


def _at_target_rows(dim_scores: dict, target: float) -> list[dict]:
    return subjective_at_target_dimensions(
        {"dimension_scores": dim_scores},
        dim_scores,
        target=target,
        scorecard_subjective_entries_fn=reporting_dimensions.scorecard_subjective_entries,
        matches_target_score_fn=subjective_integrity.matches_target_score,
    )


def test_collapsed_aggregate_flags_unflagged_placeholder_component():
    dim_scores = {
        "High elegance": {
            "score": 90.0,
            "strict": 90.0,
            "checks": 10,
            "failing": 0,
            "detectors": {"subjective_assessment": {}},
        },
        "Mid elegance": {
            "score": 0.0,
            "strict": 0.0,
            "checks": 0,
            "failing": 0,
            "detectors": {"subjective_assessment": {}},
        },
        "Low elegance": {
            "score": 80.0,
            "strict": 80.0,
            "checks": 10,
            "failing": 0,
            "detectors": {"subjective_assessment": {"placeholder": False}},
        },
    }
    state = {"scan_history": [{"lang": "python"}], "dimension_scores": dim_scores}

    entries = scorecard_subjective_entries(state, dim_scores=dim_scores)
    assert [(entry["name"], entry["placeholder"]) for entry in entries] == [
        ("Elegance", True)
    ]
    payload = scorecard_dimensions_payload(state, dim_scores=dim_scores)
    assert [(row["name"], row["placeholder"]) for row in payload] == [
        ("Elegance", True)
    ]
    assert _at_target_rows(dim_scores, payload[0]["strict"]) == []


def test_collapsed_aggregate_ignores_malformed_truthy_placeholder_metadata():
    dim_scores = {
        "High elegance": {
            "score": 90.0,
            "strict": 90.0,
            "checks": 10,
            "failing": 0,
            "detectors": {"subjective_assessment": {"placeholder": "yes"}},
        },
        "Mid elegance": {
            "score": 80.0,
            "strict": 80.0,
            "checks": 10,
            "failing": 0,
            "detectors": {"subjective_assessment": {"placeholder": False}},
        },
        "Low elegance": {
            "score": 80.0,
            "strict": 80.0,
            "checks": 10,
            "failing": 0,
            "detectors": {"subjective_assessment": {"placeholder": False}},
        },
    }
    state = {"scan_history": [{"lang": "python"}], "dimension_scores": dim_scores}

    entries = scorecard_subjective_entries(state, dim_scores=dim_scores)
    assert [(entry["name"], entry["placeholder"]) for entry in entries] == [
        ("Elegance", False)
    ]
    payload = scorecard_dimensions_payload(state, dim_scores=dim_scores)
    assert [(row["name"], row["placeholder"]) for row in payload] == [
        ("Elegance", False)
    ]
    assert [row["name"] for row in _at_target_rows(dim_scores, 83.3)] == [
        "Elegance"
    ]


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
