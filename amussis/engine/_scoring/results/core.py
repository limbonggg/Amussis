"""Dimension and overall scoring aggregation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TypedDict

from amussis.engine._scoring.detection import detector_stats_by_mode, potential_value
from amussis.engine._scoring.policy.core import (
    DIMENSIONS,
    SCORING_MODES,
    Dimension,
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
    """Per-channel dimension maps from one engine pass.

    It deliberately carries no aggregate fields: the persisted aggregate
    (:func:`amussis.engine._scoring.state_integration_dimensions._aggregate_scores`)
    is the single source of truth and is the only one that sees carried
    forward dimensions, so a second copy here could only disagree.
    """
    dimension_scores: dict[str, dict]
    strict_dimension_scores: dict[str, dict]
    verified_strict_dimension_scores: dict[str, dict]


class _ModeTotals(TypedDict):
    """Per-mode totals accumulated while scoring one dimension."""

    checks: int
    failing: int
    weighted_failures: float
    pass_rates: list[float]
    detectors: dict[str, dict]


def _new_dimension_totals() -> dict[ScoreMode, _ModeTotals]:
    return {
        mode: {
            "checks": 0,
            "failing": 0,
            "weighted_failures": 0.0,
            "pass_rates": [],
            "detectors": {},
        }
        for mode in SCORING_MODES
    }


def _accumulate_detector_totals(
    totals: dict[ScoreMode, _ModeTotals],
    detector: str,
    potential: int,
    detector_stats: dict[ScoreMode, tuple[float, int, float]],
) -> None:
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


def _record_dimension_score(
    results: dict[ScoreMode, dict[str, dict]],
    dim: Dimension,
    totals: dict[ScoreMode, _ModeTotals],
) -> None:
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
        totals = _new_dimension_totals()
        for detector in dim.detectors:
            potential = potential_value(potentials.get(detector))
            if potential <= 0:
                continue
            detector_stats = detector_stats_by_mode(detector, issues, potential)
            _accumulate_detector_totals(totals, detector, potential, detector_stats)
        _record_dimension_score(results, dim, totals)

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

    return ScoreBundle(
        dimension_scores=by_mode["lenient"],
        strict_dimension_scores=by_mode["strict"],
        verified_strict_dimension_scores=by_mode["verified_strict"],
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
