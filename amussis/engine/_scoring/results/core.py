"""Dimension and overall scoring aggregation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TypedDict

from amussis.base.coercions import coerce_mapping
from amussis.engine._scoring.detection import detector_stats_by_mode, potential_value
from amussis.engine._scoring.policy.core import (
    DIMENSIONS,
    SCORING_MODES,
    ScoreMode,
    is_failure,
)
from amussis.engine._scoring.results.health import (
    compute_health_breakdown,
    compute_health_score,
)
from amussis.engine._scoring.results.impact import (
    channel_scoring_view,
    compute_score_impact,
    get_dimension_for_detector,
)
from amussis.base.rounding import display_score
from amussis.engine._scoring.subjective.core import (
    append_subjective_dimensions,
)


@dataclass(frozen=True)
class ScoreBundle:
    dimension_scores: dict[str, dict]
    strict_dimension_scores: dict[str, dict]
    verified_strict_dimension_scores: dict[str, dict]
    overall_score: float
    objective_score: float
    strict_score: float
    verified_strict_score: float


class _ModeTotals(TypedDict):
    """Per-mode totals accumulated while scoring one dimension."""

    checks: int
    failing: int
    weighted_failures: float
    pass_rates: list[float]
    detectors: dict[str, dict]


def compute_dimension_scores_by_mode(
    issues: dict,
    potentials: dict[str, int],
    *,
    subjective_assessments: dict | None = None,
    allowed_subjective_dimensions: set[str] | None = None,
) -> dict[ScoreMode, dict[str, dict]]:
    """Compute dimension scores for lenient/strict/verified_strict in one pass."""
    results: dict[ScoreMode, dict[str, dict]] = {mode: {} for mode in SCORING_MODES}

    for dim in DIMENSIONS:
        totals: dict[ScoreMode, _ModeTotals] = {
            mode: {
                "checks": 0,
                "failing": 0,
                "weighted_failures": 0.0,
                "pass_rates": [],
                "detectors": {},
            }
            for mode in SCORING_MODES
        }

        for detector in dim.detectors:
            potential = potential_value(potentials.get(detector))
            if potential <= 0:
                continue

            detector_stats = detector_stats_by_mode(detector, issues, potential)
            for mode in SCORING_MODES:
                pass_rate, failing, weighted = detector_stats[mode]
                totals[mode]["checks"] += potential
                totals[mode]["failing"] += failing
                totals[mode]["weighted_failures"] += weighted
                # Bounded per-detector pass rates enter the dimension mean;
                # raw potential units are never pooled across detectors, so
                # one detector's volume cannot swamp another's collapse.
                totals[mode]["pass_rates"].append(pass_rate)
                totals[mode]["detectors"][detector] = {
                    "potential": potential,
                    "pass_rate": pass_rate,
                    "failing": failing,
                    "weighted_failures": weighted,
                }

        for mode in SCORING_MODES:
            total_checks = totals[mode]["checks"]
            pass_rates = totals[mode]["pass_rates"]
            if total_checks <= 0 or not pass_rates:
                continue
            dim_score = (sum(pass_rates) / len(pass_rates)) * 100
            rounded_score = display_score(dim_score)
            results[mode][dim.name] = {
                "score": rounded_score,
                "tier": dim.tier,
                "checks": total_checks,
                "failing": totals[mode]["failing"],
                "detectors": totals[mode]["detectors"],
            }

    for mode in SCORING_MODES:
        append_subjective_dimensions(
            results[mode],
            issues,
            subjective_assessments,
            partial(is_failure, mode=mode),
            allowed_dimensions=allowed_subjective_dimensions,
        )
    return results


def compute_dimension_scores(
    issues: dict,
    potentials: dict[str, int],
    *,
    strict: bool = False,
    subjective_assessments: dict | None = None,
    allowed_subjective_dimensions: set[str] | None = None,
) -> dict[str, dict]:
    """Compute per-dimension scores from issues and potentials."""
    mode: ScoreMode = "strict" if strict else "lenient"
    return compute_dimension_scores_by_mode(
        issues,
        potentials,
        subjective_assessments=subjective_assessments,
        allowed_subjective_dimensions=allowed_subjective_dimensions,
    )[mode]


def compute_score_bundle(
    issues: dict,
    potentials: dict[str, int],
    *,
    subjective_assessments: dict | None = None,
    allowed_subjective_dimensions: set[str] | None = None,
) -> ScoreBundle:
    """Compute all score channels from one scoring engine pass."""
    by_mode = compute_dimension_scores_by_mode(
        issues,
        potentials,
        subjective_assessments=subjective_assessments,
        allowed_subjective_dimensions=allowed_subjective_dimensions,
    )

    lenient_scores = by_mode["lenient"]
    strict_scores = by_mode["strict"]
    verified_strict_scores = by_mode["verified_strict"]

    mechanical_lenient_scores = {
        name: data
        for name, data in lenient_scores.items()
        if "subjective_assessment" not in coerce_mapping(data.get("detectors"))
    }

    return ScoreBundle(
        dimension_scores=lenient_scores,
        strict_dimension_scores=strict_scores,
        verified_strict_dimension_scores=verified_strict_scores,
        overall_score=compute_health_score(lenient_scores),
        objective_score=compute_health_score(mechanical_lenient_scores),
        strict_score=compute_health_score(strict_scores),
        verified_strict_score=compute_health_score(verified_strict_scores),
    )


__all__ = [
    "ScoreBundle",
    "channel_scoring_view",
    "compute_dimension_scores_by_mode",
    "compute_dimension_scores",
    "compute_health_breakdown",
    "compute_health_score",
    "compute_score_bundle",
    "compute_score_impact",
    "get_dimension_for_detector",
]
