"""The scan query payload is a typed contract; a corrupt state must not violate it.

``query.json`` is consumed by ``review --prepare``/``--prepare`` and by the
scan reporting path, so a field written as a ``dict`` is read as one. The
builder copies several persisted ``state`` fields straight through, and a
persisted ``null``/list/number would otherwise land in ``query.json`` under a
contract that says ``dict`` — the reader then calls ``.get``/``.items`` on a
list. These cases pin the coercion at the boundary.
"""

from __future__ import annotations

from amussis.app.commands.scan.artifacts import build_scan_query_payload
from amussis.app.commands.scan.workflow import ScanMergeResult, ScanNoiseSnapshot


def _merge() -> ScanMergeResult:
    return ScanMergeResult(
        diff={},
        prev_overall=None,
        prev_objective=None,
        prev_strict=None,
        prev_verified=None,
        prev_dim_scores={},
    )


def _noise() -> ScanNoiseSnapshot:
    return ScanNoiseSnapshot(
        noise_budget=0,
        global_noise_budget=0,
        budget_warning=None,
        hidden_by_detector={},
        hidden_total=0,
    )


def _build(state: dict[str, object]) -> dict[str, object]:
    return build_scan_query_payload(
        state,
        {},
        "standard",
        {},
        [],
        {},
        _merge(),
        _noise(),
    )


def test_null_optional_mappings_stay_none() -> None:
    payload = _build(
        {
            "stats": {},
            "issues": {},
            "dimension_scores": None,
            "subjective_integrity": None,
            "score_confidence": None,
            "potentials": None,
            "scan_coverage": None,
            "zone_distribution": None,
        }
    )
    # None means "not captured"; it must survive as None, not become {}.
    for key in (
        "dimension_scores",
        "subjective_integrity",
        "score_confidence",
        "potentials",
        "scan_coverage",
        "zone_distribution",
    ):
        assert payload[key] is None, key


def test_corrupt_mappings_degrade_to_empty_dict_not_the_raw_value() -> None:
    payload = _build(
        {
            "stats": ["not", "a", "dict"],
            "issues": {},
            "dimension_scores": [1, 2, 3],
            "subjective_integrity": "corrupt",
            "score_confidence": 7,
            "potentials": [],
            "scan_coverage": "corrupt",
            "zone_distribution": 3,
        }
    )
    for key in (
        "stats",
        "dimension_scores",
        "subjective_integrity",
        "score_confidence",
        "potentials",
        "scan_coverage",
        "zone_distribution",
    ):
        assert payload[key] == {}, key


def test_absent_stats_reads_as_empty_mapping() -> None:
    payload = _build({"issues": {}})
    assert payload["stats"] == {}

def test_unmeasured_state_writes_no_health_breakdown() -> None:
    """No measured dimension means no breakdown, matching ``status``.

    ``compute_health_breakdown({})`` returns the *empty* breakdown whose
    ``overall_score`` is 100.0, so one query.json carried top-level
    ``overall_score: null`` beside ``score_breakdown.overall_score: 100.0`` --
    a perfect score for a state nothing measured.
    """
    payload = _build({"issues": {}, "stats": {}})
    assert payload["dimension_scores"] is None
    assert payload["score_breakdown"] is None

def test_empty_dimension_scores_mapping_writes_no_health_breakdown() -> None:
    payload = _build({"issues": {}, "stats": {}, "dimension_scores": {}})
    assert payload["score_breakdown"] is None

def test_measured_state_still_writes_a_health_breakdown() -> None:
    payload = _build(
        {
            "issues": {},
            "stats": {},
            "dimension_scores": {
                "Code quality": {"score": 80.0, "checks": 5, "failing": 1},
            },
        }
    )
    breakdown = payload["score_breakdown"]
    assert isinstance(breakdown, dict)
    assert breakdown["entries"]
    assert breakdown["overall_score"] == 80.0


def test_external_test_file_count_survives_the_query_payload():
    state = {
        "scan_coverage": {
            "python": {
                "status": "full",
                "confidence": 1.0,
                "detectors": {},
                "warnings": [],
                "external_test_file_count": 4,
            }
        }
    }

    payload = _build(state)

    coverage = payload["scan_coverage"]["python"]
    assert coverage["external_test_file_count"] == 4


def test_legacy_scan_coverage_without_external_count_stays_absent():
    state = {
        "scan_coverage": {
            "python": {
                "status": "full",
                "confidence": 1.0,
                "detectors": {},
                "warnings": [],
            }
        }
    }

    payload = _build(state)

    coverage = payload["scan_coverage"]["python"]
    assert "external_test_file_count" not in coverage
