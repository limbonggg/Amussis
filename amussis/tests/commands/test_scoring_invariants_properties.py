"""Deterministic scoring invariants over small generated input grids.

These are property-style checks without an external property-testing
dependency: clean votes keep a positive denominator at 100, adding findings
never raises a pass rate, clean evidence does not erase a complete
measurement, and a cppcheck finding moves its Code quality dimension.
"""

from __future__ import annotations

from amussis.engine._scoring.policy.core import (
    DIMENSIONS,
    MIN_SAMPLE,
    detector_policy,
)
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.state_io import empty_state
from amussis.state_scoring import recompute_stats
from amussis.state_score_snapshot import measured_score_snapshot

_TIMESTAMP = "2026-01-01T00:00:00+00:00"
_REPRESENTATIVE_DETECTORS = tuple(
    dict.fromkeys(
        [dimension.detectors[0] for dimension in DIMENSIONS]
        + ["unused", "cppcheck_issue"]
    )
)


def _issue(detector: str, index: int) -> dict:
    return {
        "id": f"{detector}-{index}",
        "detector": detector,
        "file": f"src/{detector}_{index}.py",
        "status": "open",
        "confidence": "high",
        "tier": 3,
        "summary": "finding",
        "zone": "production",
    }


def _record(value: int, *, complete: bool = True, scope: str = "project") -> dict:
    return {
        "value": value,
        "unit": "check",
        "scope": scope,
        "scan": _TIMESTAMP,
        "complete": complete,
        "scoped": None,
    }


def _clean_state_with_unused(potential: int) -> dict:
    state = empty_state()
    state["last_scan"] = _TIMESTAMP
    state["scan_count"] = 1
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": _TIMESTAMP,
            "scan_path": ".",
        },
    }
    state["potentials"] = {"python": {"unused": _record(potential)}}
    recompute_stats(state)
    return state


def test_clean_tool_votes_score_100_with_positive_denominator() -> None:
    for dimension in DIMENSIONS:
        for detector in dimension.detectors:
            for count in (1, 6):
                for strict in (False, True):
                    scores = compute_dimension_scores(
                        {},
                        {detector: count},
                        strict=strict,
                    )
                    row = scores[dimension.name]
                    assert row["score"] == 100.0
                    assert row["checks"] == count
                    assert row["failing"] == 0
                    assert row["detectors"][detector]["potential"] == count
                    assert row["detectors"][detector]["pass_rate"] == 1.0


def test_more_findings_never_increase_pass_rate() -> None:
    for detector in _REPRESENTATIVE_DETECTORS:
        dimension = detector_policy(detector).dimension
        assert dimension is not None
        for potential in (1, 3, 7):
            for strict in (False, True):
                scores: list[float] = []
                pass_rates: list[float] = []
                for finding_count in range(0, min(potential, 5) + 2):
                    issues = {
                        f"{detector}-{index}": _issue(detector, index)
                        for index in range(finding_count)
                    }
                    row = compute_dimension_scores(
                        issues,
                        {detector: potential},
                        strict=strict,
                    )[dimension]
                    scores.append(row["score"])
                    pass_rates.append(
                        row["detectors"][detector]["pass_rate"]
                    )
                assert scores[0] == 100.0
                assert all(
                    later <= earlier
                    for earlier, later in zip(scores, scores[1:])
                ), (detector, potential, strict, scores)
                assert all(
                    later <= earlier
                    for earlier, later in zip(pass_rates, pass_rates[1:])
                ), (detector, potential, strict, pass_rates)


def test_adding_clean_evidence_preserves_complete_measurement() -> None:
    failing = {"unused-0": _issue("unused", 0)}
    for strict in (False, True):
        base_row = compute_dimension_scores(
            failing,
            {"unused": 4},
            strict=strict,
        )["Code quality"]
        for clean_potential in (1, 5, 20):
            row = compute_dimension_scores(
                failing,
                {"unused": 4, "smells": clean_potential},
                strict=strict,
            )["Code quality"]
            assert row["checks"] == 4 + clean_potential
            assert row["detectors"]["unused"] == base_row["detectors"]["unused"]
            assert row["detectors"]["smells"]["pass_rate"] == 1.0
            assert row["score"] >= base_row["score"]

    for incomplete_value in (0, 5, 50):
        state = _clean_state_with_unused(10)
        base_measured = state["score_evidence"]["measured_checks"]
        assert base_measured == 10
        assert state["strict_score"] == 100.0
        state["potentials"]["rust"] = {
            "unused": _record(
                incomplete_value,
                complete=False,
                scope="src/rust",
            )
        }
        recompute_stats(state)
        evidence = state["score_evidence"]
        assert evidence["measured_checks"] == base_measured
        assert "unused" in evidence["measured_detectors"]
        python_record = evidence["by_language"]["python"]["records"]["unused"]
        assert python_record["complete"] is True
        assert python_record["value"] == 10
        assert "unused" in evidence["incomplete_detectors"]
        assert state["strict_score"] == 100.0
        assert measured_score_snapshot(state).strict == 100.0


def test_sparse_evidence_never_gains_mechanical_pool_share() -> None:
    """Sample dampening acts inside the mechanical pool only.

    A dimension below ``MIN_SAMPLE`` checks holds less of the pool than an
    equally weighted, fully sampled one, drags the pool average less than the
    same score would at full sample, and never moves pool allocation.
    """
    for sparse_checks in (1, 5, 50, MIN_SAMPLE - 1):
        scores = {
            "code quality": {"score": 40.0, "checks": sparse_checks},
            "security": {"score": 100.0, "checks": MIN_SAMPLE},
        }
        breakdown = compute_health_breakdown(scores)
        entries = {entry["name"]: entry for entry in breakdown["entries"]}
        sparse, full = entries["code quality"], entries["security"]

        assert sparse["pool"] == full["pool"] == "mechanical"
        assert sparse["configured_weight"] == full["configured_weight"]
        assert sparse["sample_factor"] == sparse_checks / MIN_SAMPLE
        assert sparse["effective_weight"] < full["effective_weight"]
        assert sparse["pool_share"] < full["pool_share"]

        fully_sampled = compute_health_breakdown(
            {**scores, "code quality": {"score": 40.0, "checks": MIN_SAMPLE}}
        )
        assert breakdown["mechanical_avg"] > fully_sampled["mechanical_avg"]
        assert breakdown["mechanical_fraction"] == 1.0
        assert breakdown["subjective_fraction"] == 0.0
        assert (
            breakdown["mechanical_fraction"]
            == fully_sampled["mechanical_fraction"]
        )


def test_cppcheck_finding_moves_code_quality_dimension() -> None:
    policy = detector_policy("cppcheck_issue")
    assert policy.dimension == "Code quality"
    for strict in (False, True):
        clean = compute_dimension_scores(
            {},
            {"cppcheck_issue": 4},
            strict=strict,
        )["Code quality"]
        assert clean["score"] == 100.0
        assert clean["checks"] == 4

        dirty = compute_dimension_scores(
            {"cppcheck-0": _issue("cppcheck_issue", 0)},
            {"cppcheck_issue": 4},
            strict=strict,
        )["Code quality"]
        assert dirty["score"] < clean["score"]
        assert dirty["failing"] == 1
        assert dirty["detectors"]["cppcheck_issue"]["failing"] == 1
        assert dirty["detectors"]["cppcheck_issue"]["pass_rate"] < 1.0

    state = empty_state()
    state["last_scan"] = _TIMESTAMP
    state["scan_count"] = 1
    state["scan_metadata"] = {
        "source": "scan",
        "cxx": {
            "scan_count": 1,
            "last_scan": _TIMESTAMP,
            "scan_path": ".",
        },
    }
    state["potentials"] = {"cxx": {"cppcheck_issue": _record(4)}}
    recompute_stats(state)
    assert state["strict_score"] == 100.0
    assert state["dimension_scores"]["Code quality"]["score"] == 100.0

    state["work_items"]["cppcheck-0"] = _issue("cppcheck_issue", 0)
    recompute_stats(state)
    row = state["dimension_scores"]["Code quality"]
    assert row["score"] < 100.0
    assert row["detectors"]["cppcheck_issue"]["failing"] == 1
    assert state["strict_score"] < 100.0
