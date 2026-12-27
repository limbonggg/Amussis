"""Dimension analysis and debt computation."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any, Literal


from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_number,
    coerce_percent,
)
from amussis.state_scoring import (
    channel_scoring_view,
    compute_score_impact,
)
from amussis.engine.state_api import compute_health_score
from amussis.intelligence.narrative._constants import STRUCTURAL_MERGE
from amussis.intelligence.narrative.types import (
    DebtAnalysis,
    DimensionAnalysis,
    DimensionEntry,
)
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.state_ops import path_scoped_issues
from amussis.state_io import StateModel, work_items_of
from amussis.state_scoring import DIMENSIONS, merge_potentials


def _analyze_dimensions(dim_scores: dict, history: list[dict], state: StateModel) -> DimensionAnalysis:
    """Compute per-dimension structured analysis."""
    if not dim_scores:
        return {}

    potentials = merge_potentials(coerce_mapping(state.get("potentials")))
    return {
        "lowest_dimensions": _lowest_dimensions(dim_scores, potentials),
        "biggest_gap_dimensions": _biggest_gap_dimensions(dim_scores, state)[:3],
        "stagnant_dimensions": _stagnant_dimensions(dim_scores, history),
    }


def _lowest_dimensions(dim_scores: dict, potentials: dict) -> list[DimensionEntry]:
    """Build summary entries for the lowest strict-scoring dimensions.

    A dimension whose stored score is unreadable is skipped: it cannot be
    ranked, and treating it as 0.0 would put it at the top of a list that claims
    to name the worst dimensions. A score outside 0-100 is unreadable too: a
    negative ``strict`` used to rank first and reach the headline as
    ``Code quality (-5.0%) needs attention``, a percentage the contract forbids.
    """
    ranked: list[tuple[float, str, dict]] = []
    for name, ds in dim_scores.items():
        strict = coerce_percent(ds.get("strict", ds.get("score")))
        if strict is None or strict >= 100:
            continue
        ranked.append((strict, name, ds))
    ranked.sort(key=lambda item: (item[0], item[1]))

    lowest: list[DimensionEntry] = []
    for strict, name, ds in ranked[:3]:
        lowest.append(_lowest_dimension_entry(dim_scores, ds, name, potentials, strict))
    return lowest


def _lowest_dimension_entry(
    dim_scores: dict, ds: dict, name: str, potentials: dict, strict: float
) -> DimensionEntry:
    """Build one summary entry for a lowest strict-scoring dimension."""
    lenient_detectors = ds.get("detectors")
    strict_detectors = ds.get("strict_detectors")
    strict_failing = coerce_count(ds.get("strict_failing"))
    use_strict = (
        strict_failing is not None
        and isinstance(strict_detectors, dict)
        and isinstance(lenient_detectors, dict)
    )
    score_key = "strict" if use_strict else "score"
    issues = strict_failing if use_strict else coerce_count(ds.get("failing"))
    impact = _dominant_detector_impact(
        dim_scores=dim_scores,
        detectors=coerce_mapping(
            strict_detectors if use_strict else lenient_detectors
        ),
        potentials=potentials,
        score_key=score_key,
    )
    is_subjective = "subjective_assessment" in coerce_mapping(lenient_detectors)
    entry: DimensionEntry = {
        "name": name,
        "strict": round(strict, 1),
        "failing": issues,
        "impact": round(impact, 1),
    }
    if is_subjective:
        entry["subjective"] = True
        entry["impact_description"] = "re-review to improve"
    return entry


def _biggest_gap_dimensions(dim_scores: dict, state: StateModel) -> list[DimensionEntry]:
    """Build summary entries for dimensions with the biggest strict gap."""
    biggest_gap: list[DimensionEntry] = []
    scoped = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))), scan_path_of(state)
    )
    for name, ds in dim_scores.items():
        lenient = coerce_percent(ds.get("score"))
        strict = coerce_percent(ds.get("strict", lenient))
        if lenient is None or strict is None:
            continue
        gap = lenient - strict
        if gap > 1.0:
            wontfix_count = sum(
                1
                for f in scoped.values()
                if f["status"] == "wontfix"
                and _issue_in_dimension(f, name, dim_scores)
            )
            biggest_gap.append(
                {
                    "name": name,
                    "lenient": round(lenient, 1),
                    "strict": round(strict, 1),
                    "gap": round(gap, 1),
                    "wontfix_count": wontfix_count,
                }
            )
    biggest_gap.sort(key=lambda x: -x["gap"])
    return biggest_gap

def _stagnant_dimensions(dim_scores: dict, history: list[dict]) -> list[DimensionEntry]:
    """Build summary entries for dimensions that have not moved recently."""
    if len(history) < 3:
        return []

    stagnant: list[DimensionEntry] = []
    for name in dim_scores:
        scores = _recent_dimension_strict_scores(name, history)
        if len(scores) < 3 or max(scores) - min(scores) > 0.5:
            continue
        strict = coerce_percent(
            dim_scores[name].get("strict", dim_scores[name].get("score"))
        )
        if strict is None:
            continue
        stagnant.append(
            {
                "name": name,
                "strict": round(strict, 1),
                "stuck_scans": len(scores),
            }
        )
    return stagnant


def _recent_dimension_strict_scores(name: str, history: list[dict]) -> list[float]:
    """Collect recent strict score samples for one dimension."""
    scores: list[float] = []
    for history_entry in history[-5:]:
        dim_entry = (coerce_mapping(history_entry.get("dimension_scores"))).get(name)
        if not isinstance(dim_entry, dict):
            continue
        strict_value = coerce_percent(dim_entry.get("strict", dim_entry.get("score")))
        if strict_value is not None:
            scores.append(strict_value)
    return scores


def _dominant_detector_impact(
    *,
    dim_scores: dict,
    detectors: dict,
    potentials: dict,
    score_key: str,
) -> float:
    """Estimate impact using the most consequential detector in a dimension.

    ``detectors`` and ``score_key`` must describe the same channel; the caller
    picks both (see :func:`_lowest_dimensions`). ``compute_score_impact`` reads
    each dimension's ``detectors`` payload regardless of ``score_key``, so the
    view is rebuilt through :func:`channel_scoring_view` first.
    """
    scoring_view = channel_scoring_view(dim_scores, score_key=score_key)
    impact = 0.0
    for detector_name, detector_data in coerce_mapping(detectors).items():
        meta = coerce_mapping(detector_data)
        issue_count = int(coerce_number(meta.get("failing"), default=0.0) or 0)
        if issue_count <= 0:
            continue
        detector_impact = compute_score_impact(
            scoring_view,
            potentials,
            detector_name,
            issue_count,
            score_key=score_key,
        )
        impact = max(impact, detector_impact)
    return impact


def _issue_in_dimension(issue: Mapping[str, Any], dim_name: str, dim_scores: dict) -> bool:
    """Check if a issue's detector belongs to a dimension."""
    detector = issue.get("detector", "")
    if detector in STRUCTURAL_MERGE:
        detector = "structural"
    for dim in DIMENSIONS:
        if dim.name == dim_name and detector in dim.detectors:
            return True
    return False


def _analyze_debt(dim_scores: dict, issues: dict, history: list[dict]) -> DebtAnalysis:
    """Compute wontfix debt analysis."""
    wontfix_count = sum(1 for f in issues.values() if f["status"] == "wontfix")

    worst_dim = None
    worst_gap = 0.0
    overall_lenient = 0.0
    overall_strict = 0.0
    if dim_scores:
        for name, ds in dim_scores.items():
            lenient = coerce_percent(ds.get("score"))
            strict = coerce_percent(ds.get("strict", lenient))
            if lenient is None or strict is None:
                continue
            gap = lenient - strict
            if gap > worst_gap:
                worst_gap = gap
                worst_dim = name
        overall_lenient = compute_health_score(dim_scores)
        overall_strict = compute_health_score(dim_scores, score_key="strict")

    overall_gap = round(overall_lenient - overall_strict, 1)
    trend = _debt_trend(history)

    return {
        "overall_gap": overall_gap,
        "wontfix_count": wontfix_count,
        "worst_dimension": worst_dim,
        "worst_gap": round(worst_gap, 1),
        "trend": trend,
    }


def _debt_trend(history: list[dict]) -> Literal["stable", "growing", "shrinking"]:
    """Classify the lenient-minus-strict gap trend across recent scans."""
    trend: Literal["stable", "growing", "shrinking"] = "stable"
    if len(history) >= 3:
        gaps = []
        for h in history[-5:]:
            hs = coerce_percent(h.get("strict_score"))
            hl = coerce_percent(h.get("overall_score"))
            if hs is not None and hl is not None:
                gaps.append(hl - hs)
        if len(gaps) >= 2:
            if gaps[-1] > gaps[0] + 0.5:
                trend = "growing"
            elif gaps[-1] < gaps[0] - 0.5:
                trend = "shrinking"
    return trend
