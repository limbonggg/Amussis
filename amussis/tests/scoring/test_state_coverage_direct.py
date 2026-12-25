"""Direct coverage tests for scan-coverage scoring projection helpers."""

from __future__ import annotations

from types import SimpleNamespace

import amussis.engine._scoring.state_coverage as coverage_mod
from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types_shared import DetectorCoverageStatus


def test_active_scan_coverage_selects_the_language_written_most_recently() -> None:
    """``state["lang"]`` is never written; the persisted stamp decides."""
    state = {
        "scan_coverage": {
            "python": {
                "updated_at": "2026-01-02T00:00:00+00:00",
                "detectors": {"security": {"status": "reduced"}},
            },
            "typescript": {
                "updated_at": "2026-01-03T00:00:00+00:00",
                "detectors": {"smells": {"status": "full"}},
            },
        },
    }

    payload = coverage_mod._active_scan_coverage(state)

    assert payload == {
        "updated_at": "2026-01-03T00:00:00+00:00",
        "detectors": {"smells": {"status": "full"}},
    }


def test_active_scan_coverage_falls_back_to_the_latest_history_language() -> None:
    """Payloads written before the stamp use the last scanned language."""
    state = {
        "scan_coverage": {
            "python": {"detectors": {"security": {"status": "reduced"}}},
            "typescript": {"detectors": {"smells": {"status": "full"}}},
        },
        "scan_history": [{"lang": "python"}],
    }

    payload = coverage_mod._active_scan_coverage(state)

    assert payload == {"detectors": {"security": {"status": "reduced"}}}


def test_apply_scan_coverage_does_not_publish_full_for_a_reduced_latest_scan() -> None:
    """The reported bug: a multi-language state must not degrade silently."""
    state = {
        "scan_coverage": {
            "python": {
                "updated_at": "2026-01-02T00:00:00+00:00",
                "status": "full",
                "confidence": 1.0,
                "detectors": {},
            },
            "typescript": {
                "updated_at": "2026-01-03T00:00:00+00:00",
                "status": "reduced",
                "confidence": 0.6,
                "detectors": {"smells": {"status": "reduced", "confidence": 0.6}},
            },
        },
    }
    dimension_scores = {"Code quality": {"detectors": {"smells": {}}}}

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    assert state["score_confidence"]["status"] == "reduced"
    assert dimension_scores["Code quality"]["coverage_status"] == "reduced"


def test_active_scan_coverage_falls_back_when_only_one_entry() -> None:
    payload = coverage_mod._active_scan_coverage(
        {"scan_coverage": {"python": {"detectors": {"unused": {"status": "full"}}}}}
    )

    assert payload == {"detectors": {"unused": {"status": "full"}}}


def test_collect_reduced_detectors_filters_full_confident_entries() -> None:
    reduced = coverage_mod._collect_reduced_detectors(
        {
            "security": {"status": "reduced", "confidence": 0.72},
            "smells": {"status": "full", "confidence": 1.0},
            "unused": {"status": "full", "confidence": 0.9},
            "bad": "nope",
        }
    )

    assert reduced == {
        "security": {"status": "reduced", "confidence": 0.72},
        "unused": {"status": "full", "confidence": 0.9},
    }


def test_score_confidence_detector_entry_normalizes_and_rounds_fields() -> None:
    entry = coverage_mod._score_confidence_detector_entry(
        "security",
        {
            "status": "REDUCED",
            "confidence": 0.666,
            "summary": None,
            "impact": "x",
            "remediation": None,
            "tool": "bandit",
            "reason": 42,
        },
    )

    assert entry == {
        "detector": "security",
        "status": "REDUCED",
        "confidence": 0.67,
        "summary": "",
        "impact": "x",
        "remediation": "",
        "tool": "bandit",
        "reason": "42",
    }


def test_apply_scan_coverage_sets_full_payload_when_detector_map_missing() -> None:
    state = {"lang": "python", "scan_coverage": {"python": {"detectors": []}}}
    dimension_scores = {"Security": {"detectors": {"security": {}}}}

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    assert state["score_confidence"] == {
        "status": "full",
        "confidence": 1.0,
        "detectors": [],
        "dimensions": [],
    }


def test_apply_scan_coverage_projects_reduced_detector_into_dimensions() -> None:
    state = {
        "lang": "python",
        "scan_coverage": {
            "python": {
                "detectors": {
                    "security": {
                        "status": "reduced",
                        "confidence": 0.61,
                        "summary": "bandit unavailable",
                        "impact": "security checks reduced",
                        "remediation": "install bandit",
                        "tool": "bandit",
                        "reason": "missing dependency",
                    },
                    "dupes": {"status": "full", "confidence": 1.0},
                    "structural": {"status": "full", "confidence": 1.0},
                }
            }
        },
    }
    dimension_scores = {
        "Security": {"detectors": {"security": {}}},
        "Duplication": {"detectors": {"dupes": {}}},
        "File health": {"detectors": {"structural": {}}},
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    security = dimension_scores["Security"]
    security_meta = security["detectors"]["security"]
    assert security_meta["coverage_status"] == "reduced"
    assert security_meta["coverage_confidence"] == 0.61
    assert security_meta["coverage_summary"] == "bandit unavailable"
    assert security["coverage_status"] == "reduced"
    assert security["coverage_confidence"] == 0.61

    duplication_meta = dimension_scores["Duplication"]["detectors"]["dupes"]
    assert "coverage_status" not in duplication_meta
    assert state["score_confidence"]["status"] == "reduced"
    # Only the materialized detectors participate: the whole Security
    # dimension (1.0) is reduced against Duplication (1.0) and File health
    # (2.0) full -> 1 - 1.0 / 4.0 == 0.75.
    assert state["score_confidence"]["confidence"] == 0.75
    assert state["score_confidence"]["dimensions"] == ["Security"]


def test_only_participating_detector_carries_whole_dimension_weight() -> None:
    """A language-subset dimension gives its full weight to its participants."""
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "structural": {"status": "full", "confidence": 1.0},
                    "security": {"status": "full", "confidence": 1.0},
                    "cycles": {"status": "full", "confidence": 1.0},
                    "dupes": {"status": "full", "confidence": 1.0},
                    "boilerplate_duplication": {
                        "status": "full",
                        "confidence": 1.0,
                    },
                    "test_coverage": {"status": "reduced", "confidence": 0.4},
                }
            }
        }
    }
    dimension_scores = {
        "File health": {"detectors": {"structural": {}}},
        "Security": {"detectors": {"security": {}, "cycles": {}}},
        "Duplication": {
            "detectors": {
                "dupes": {},
                "boilerplate_duplication": {},
            }
        },
        "Test health": {"detectors": {"test_coverage": {}}},
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    score_confidence = state["score_confidence"]
    assert score_confidence["confidence"] == 0.8
    entry = score_confidence["detectors"][0]
    assert entry["detector"] == "test_coverage"
    assert entry["weight"] == 1.0
    assert entry["weight_share"] == 0.2


def test_partial_dimension_participation_splits_weight_between_participants() -> None:
    """Two of Test health's four static detectors each get half the dimension."""
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "structural": {"status": "full", "confidence": 1.0},
                    "security": {"status": "full", "confidence": 1.0},
                    "cycles": {"status": "full", "confidence": 1.0},
                    "dupes": {"status": "full", "confidence": 1.0},
                    "boilerplate_duplication": {
                        "status": "full",
                        "confidence": 1.0,
                    },
                    "test_coverage": {"status": "full", "confidence": 1.0},
                    "rustdoc_warning": {"status": "reduced", "confidence": 0.5},
                }
            }
        }
    }
    dimension_scores = {
        "File health": {"detectors": {"structural": {}}},
        "Security": {"detectors": {"security": {}, "cycles": {}}},
        "Duplication": {
            "detectors": {
                "dupes": {},
                "boilerplate_duplication": {},
            }
        },
        "Test health": {
            "detectors": {"test_coverage": {}, "rustdoc_warning": {}}
        },
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    score_confidence = state["score_confidence"]
    # File health 2.0 + Security 1.0 + Duplication 1.0 + Test health 1.0;
    # rustdoc_warning takes 0.5 of the 5.0 participating total.
    assert score_confidence["confidence"] == 0.9
    entry = score_confidence["detectors"][0]
    assert entry["detector"] == "rustdoc_warning"
    assert entry["weight"] == 0.5
    assert entry["weight_share"] == 0.1


def test_excluded_zero_weight_detectors_do_not_shrink_participating_share() -> None:
    """Backlog pseudo-detectors weigh zero and never split a dimension's vote."""
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "test_coverage": {"status": "full", "confidence": 1.0},
                    "rustdoc_warning": {"status": "reduced", "confidence": 0.5},
                    "clippy_pedantic": {"status": "reduced", "confidence": 0.0},
                    "signature": {"status": "reduced", "confidence": 0.0},
                }
            }
        }
    }
    dimension_scores = {
        "Test health": {
            "detectors": {"test_coverage": {}, "rustdoc_warning": {}}
        }
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    score_confidence = state["score_confidence"]
    entries = {
        entry["detector"]: entry for entry in score_confidence["detectors"]
    }
    assert score_confidence["confidence"] == 0.5
    assert entries["rustdoc_warning"]["weight"] == 0.5
    assert entries["rustdoc_warning"]["weight_share"] == 0.5
    assert entries["clippy_pedantic"]["weight"] == 0.0
    assert entries["signature"]["weight"] == 0.0


def test_aggregate_uses_configured_weights_not_minimum() -> None:
    """One reduced detector must not flatten the whole scan to its confidence."""
    from amussis.engine._scoring.policy.core import DIMENSIONS

    detectors = {
        "structural": {"status": "full", "confidence": 1.0},
        "security": {"status": "full", "confidence": 1.0},
        "dupes": {"status": "full", "confidence": 1.0},
        "boilerplate_duplication": {"status": "full", "confidence": 1.0},
        "cycles": {
            "status": "reduced",
            "confidence": 0.4,
            "summary": "clippy unavailable",
            "tool": "clippy",
            "reason": "tool_missing",
        },
    }
    code_quality = next(d for d in DIMENSIONS if d.name == "Code quality")
    for detector in code_quality.detectors:
        detectors[detector] = {"status": "full", "confidence": 1.0}

    state = {"scan_coverage": {"python": {"detectors": detectors}}}
    dimension_scores = {
        dim.name: {"detectors": {det: {} for det in dim.detectors}}
        for dim in DIMENSIONS
        if dim.name in {"File health", "Security", "Duplication", "Code quality"}
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    # File health 2.0 + Security 1.0 + Duplication 1.0 + Code quality 1.0
    # configured weight, with one Security detector (0.5) reduced:
    # 1 - 0.5 / 5.0 == 0.9. The minimum-confidence formula would say 0.4.
    assert state["score_confidence"]["confidence"] == 0.9
    assert state["score_confidence"]["status"] == "reduced"
    assert [entry["detector"] for entry in state["score_confidence"]["detectors"]] == [
        "cycles"
    ]


def test_all_reduced_publishes_zero() -> None:
    """All measured weight reduced means no full-confidence measurement."""
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "structural": {"status": "reduced", "confidence": 0.0},
                    "security": {"status": "reduced", "confidence": 0.0},
                    "dupes": {"status": "reduced", "confidence": 0.0},
                }
            }
        }
    }
    dimension_scores = {
        "File health": {"detectors": {"structural": {}}},
        "Security": {"detectors": {"security": {}}},
        "Duplication": {"detectors": {"dupes": {}}},
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    assert state["score_confidence"]["status"] == "reduced"
    assert state["score_confidence"]["confidence"] == 0.0
    assert [entry["detector"] for entry in state["score_confidence"]["detectors"]] == [
        "structural",
        "security",
        "dupes",
    ]


def test_aggregate_includes_measured_detectors_without_full_coverage_records() -> None:
    """Full dimension rows and declarations count even when no full record was written."""
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "boilerplate_duplication": {
                        "status": "reduced",
                        "confidence": 0.0,
                        "summary": "jscpd unavailable",
                        "tool": "jscpd",
                        "reason": "jscpd_unavailable",
                    }
                }
            }
        },
        "scan_metadata": {
            "python": {
                "declared_detectors": [
                    "boilerplate_duplication",
                    "dupes",
                    "structural",
                    "security",
                    "cycles",
                ]
            }
        },
        "potentials": {
            "python": {
                "dupes": 10,
                "structural": 20,
                "security": 10,
                "cycles": 10,
            }
        },
    }
    dimension_scores = {
        "File health": {"detectors": {"structural": {"potential": 20}}},
        "Duplication": {
            "detectors": {
                "boilerplate_duplication": {},
                "dupes": {"potential": 10},
            }
        },
        "Security": {
            "detectors": {
                "security": {"potential": 10},
                "cycles": {"potential": 10},
            }
        },
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=dimension_scores,
    )

    # Configured weights: File health 2 + Duplication 1 + Security 1.
    # Only boilerplate_duplication (half of Duplication) is reduced:
    # 1 - 0.5 / 4.0 = 0.875, persisted with the existing two-decimal rule.
    assert state["score_confidence"]["confidence"] == 0.88
    assert state["score_confidence"]["detectors"][0]["weight_share"] == 0.125
    assert state["scan_coverage"]["python"]["detectors"][
        "boilerplate_duplication"
    ] == {
        "status": "reduced",
        "confidence": 0.0,
        "summary": "jscpd unavailable",
        "tool": "jscpd",
        "reason": "jscpd_unavailable",
    }


def test_scan_coverage_rollup_compatibility_matches_ledger_status_and_rounding() -> None:
    assert coverage_mod.scan_coverage_rollup(
        {"full": {"status": "full", "confidence": 0.25}}
    ) == ("full", 1.0)
    assert coverage_mod.scan_coverage_rollup(
        {
            "full": {"status": "full", "confidence": 0.25},
            "reduced": {"status": "reduced", "confidence": 0.555},
        }
    ) == ("reduced", 0.56)


def test_scan_coverage_rollup_treats_boolean_confidence_like_coerce_confidence() -> None:
    assert coverage_mod.scan_coverage_rollup(
        {"reduced": {"status": "reduced", "confidence": False}}
    ) == ("reduced", 0.0)
    assert coverage_mod.scan_coverage_rollup(
        {"reduced": {"status": "reduced", "confidence": True}}
    ) == ("reduced", 0.99)


def test_scan_coverage_rollup_keeps_near_full_reduced_confidence_below_one() -> None:
    assert coverage_mod.scan_coverage_rollup(
        {"reduced": {"status": "reduced", "confidence": 0.996}}
    ) == ("reduced", 0.99)


def test_reduced_confidence_never_rounds_to_full_confidence() -> None:
    assert coverage_mod._rounded_confidence(0.995) == 0.99
    assert coverage_mod._rounded_confidence(0.999) == 0.99
    assert coverage_mod._rounded_confidence(1.0) == 1.0
    assert coverage_mod._rounded_confidence(1.0, status="reduced") == 0.99
    assert coverage_mod._rounded_confidence(0.001) == 0.01
    assert coverage_mod._rounded_confidence(0.0) == 0.0
    assert "scan_coverage_rollup" in coverage_mod.__all__


def test_unweighted_score_confidence_rounds_raw_near_full_confidence_below_one() -> None:
    for raw in (0.996, 0.999):
        payload = coverage_mod._score_confidence_payload(
            {"smells": {"status": "reduced", "confidence": raw}},
            [],
            weighted=False,
        )

        assert payload["status"] == "reduced"
        assert payload["confidence"] == 0.99
        assert payload["detectors"][0]["confidence"] == 0.99


def test_persisted_reduced_full_confidence_clamps_in_application_paths() -> None:
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "smells": {"status": "reduced", "confidence": 1.0},
                    "unused": {"status": "full", "confidence": 1.0},
                }
            }
        }
    }
    legacy_dimensions = {"Legacy": {"detectors": {"smells": {}}}}
    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=legacy_dimensions
    )

    legacy = legacy_dimensions["Legacy"]
    assert legacy["coverage_status"] == "reduced"
    assert legacy["coverage_confidence"] == 0.99
    assert legacy["detectors"]["smells"]["coverage_confidence"] == 0.99
    assert legacy["coverage_impacts"][0]["confidence"] == 0.99
    assert state["score_confidence"]["status"] == "reduced"
    assert state["score_confidence"]["confidence"] == 0.99
    assert state["score_confidence"]["detectors"][0]["confidence"] == 0.99

    weighted_dimensions = {
        "Code quality": {"detectors": {"smells": {}, "unused": {}}}
    }
    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=weighted_dimensions
    )

    weighted = weighted_dimensions["Code quality"]
    assert weighted["coverage_status"] == "reduced"
    assert weighted["coverage_confidence"] == 0.99
    assert weighted["detectors"]["smells"]["coverage_confidence"] == 0.99
    weighted_entries = {
        entry["detector"]: entry for entry in state["score_confidence"]["detectors"]
    }
    assert weighted_entries["smells"]["confidence"] == 0.99
    assert state["score_confidence"]["confidence"] < 1.0


def test_recorded_reduced_confidence_roundtrips_below_full_in_unweighted_fallback() -> None:
    lang = SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
    )
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector="smells",
            status="reduced",
            confidence=0.996,
            summary="ruff partially failed",
        ),
    )
    state: dict = {}
    persist_scan_coverage(state, lang)

    persisted = state["scan_coverage"]["python"]
    assert persisted["status"] == "reduced"
    assert persisted["confidence"] == 0.99
    assert persisted["detectors"]["smells"]["confidence"] == 0.99

    dimension_scores = {"Legacy": {"detectors": {"smells": {}}}}
    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    assert state["score_confidence"]["status"] == "reduced"
    assert state["score_confidence"]["confidence"] == 0.99
    assert state["score_confidence"]["detectors"][0]["confidence"] == 0.99
    assert dimension_scores["Legacy"]["coverage_status"] == "reduced"
    assert dimension_scores["Legacy"]["coverage_confidence"] == 0.99


def test_persist_scan_coverage_rounds_and_clamps_reduced_confidence() -> None:
    near_full = SimpleNamespace(
        name="python",
        detector_coverage={
            "smells": {
                "detector": "smells",
                "status": "reduced",
                "confidence": 0.996,
                "summary": "partial",
            }
        },
        coverage_warnings=[],
    )
    state: dict = {}
    persist_scan_coverage(state, near_full)
    coverage = state["scan_coverage"]["python"]
    assert coverage["status"] == "reduced"
    assert coverage["confidence"] == 0.99

    legacy_full = SimpleNamespace(
        name="python",
        detector_coverage={
            "smells": {
                "detector": "smells",
                "status": "reduced",
                "confidence": 1.0,
                "summary": "legacy",
            }
        },
        coverage_warnings=[],
    )
    legacy_state: dict = {}
    persist_scan_coverage(legacy_state, legacy_full)
    legacy_coverage = legacy_state["scan_coverage"]["python"]
    assert legacy_coverage["confidence"] == 0.99
    assert legacy_coverage["detectors"]["smells"]["confidence"] == 0.99
    assert legacy_coverage["warnings"][0]["confidence"] == 0.99


def test_zero_weight_reduced_detectors_publish_full_confidence() -> None:
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "security": {"status": "full", "confidence": 1.0},
                    "clippy_pedantic": {"status": "reduced", "confidence": 0.0},
                    "signature": {"status": "reduced", "confidence": 0.0},
                }
            }
        }
    }
    dimension_scores = {"Security": {"detectors": {"security": {}}}}

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    assert state["score_confidence"] == {
        "status": "full",
        "confidence": 1.0,
        "detectors": [],
        "dimensions": [],
    }


def test_subjective_assessment_does_not_shrink_mechanical_weight_share() -> None:
    state = {
        "scan_coverage": {
            "python": {
                "detectors": {
                    "security": {"status": "reduced", "confidence": 0.0},
                    "structural": {"status": "full", "confidence": 1.0},
                    "cycles": {"status": "full", "confidence": 1.0},
                    "dupes": {"status": "full", "confidence": 1.0},
                    "boilerplate_duplication": {
                        "status": "full",
                        "confidence": 1.0,
                    },
                }
            }
        }
    }
    dimension_scores = {
        "File health": {"detectors": {"structural": {}}},
        "Security": {"detectors": {"security": {}, "cycles": {}}},
        "Duplication": {
            "detectors": {"boilerplate_duplication": {}, "dupes": {}}
        },
        "Naming quality": {"detectors": {"subjective_assessment": {}}},
    }

    coverage_mod.apply_scan_coverage_to_dimension_scores(
        state, dimension_scores=dimension_scores
    )

    score_confidence = state["score_confidence"]
    assert score_confidence["status"] == "reduced"
    assert score_confidence["confidence"] == 0.88
    assert score_confidence["detectors"][0]["detector"] == "security"
    assert score_confidence["detectors"][0]["weight_share"] == 0.125
