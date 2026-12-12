"""Score-trajectory computations for the triage strategist stage."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.enums import Status
from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES
from amussis.engine._scoring.results.impact import get_dimension_for_detector

_ACTIVELY_RESOLVED_STATUSES = frozenset({Status.FIXED, Status.RESOLVED, "done", Status.AUTO_RESOLVED})


@dataclass(frozen=True)
class ScoreTrajectory:
    strict_scores: list[float]
    strict_delta: float
    trend: str
    best_scan_delta: float
    worst_scan_delta: float
    cycle_start_score: float | None = None
    all_time_high: float | None = None


@dataclass(frozen=True)
class DimensionTrajectory:
    name: str
    strict_scores: list[float]
    trend: str
    headroom: float
    recent_investment: int


@dataclass(frozen=True)
class FileChurnEntry:
    file: str
    resolved_count: int
    current_open_count: int
    detectors: list[str]


@dataclass(frozen=True)
class ReworkLoopEntry:
    dimension: str
    resolved_count: int
    new_open_count: int
    reopen_count: int
    affected_files: list[str]


@dataclass(frozen=True)
class DebtTrajectory:
    current_wontfix: int
    trend: str
    worst_dimension: str | None
    worst_dimension_gap: float


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _trend_from_delta(delta: float, *, stagnant_threshold: float = 0.5) -> str:
    if delta > stagnant_threshold:
        return "improving"
    if delta < -stagnant_threshold:
        return "declining"
    return "stable"


def dimension_name_for_issue(issue: Mapping[str, Any]) -> str:
    """Use the same dimension labels as the score trajectories.

    Checks both ``detail.dimension`` (review issues) and
    ``detail.dimension_name`` (synthetic/work-queue items) because this
    function is called on all work_items, not just review issues. Mechanical
    findings usually carry no dimension detail; use their scoring policy.
    """
    detail = coerce_mapping(issue.get("detail"))
    for key in ("dimension", "dimension_name"):
        value = detail.get(key)
        if isinstance(value, str) and value.strip():
            name = value.strip()
            return DISPLAY_NAMES.get(name, name)
    dimension = get_dimension_for_detector(str(issue.get("detector", "")))
    return dimension.name if dimension is not None else "unknown"


def score_trajectory(
    scan_history: Sequence[Mapping[str, Any]],
    window: int = 5,
    *,
    cycle_start_score: float | None = None,
) -> ScoreTrajectory:
    all_entries = [entry for entry in scan_history if isinstance(entry, dict)]

    all_strict = [
        strict
        for entry in all_entries
        if (strict := _as_float(entry.get("strict_score"))) is not None
    ]
    all_time_high = round(max(all_strict), 2) if all_strict else None

    recent = all_entries[-window:]
    strict_scores = [
        strict
        for entry in recent
        if (strict := _as_float(entry.get("strict_score"))) is not None
    ]
    if not strict_scores:
        return ScoreTrajectory([], 0.0, "stable", 0.0, 0.0, cycle_start_score=cycle_start_score, all_time_high=all_time_high)
    deltas = [
        round(current - previous, 2)
        for previous, current in zip(strict_scores, strict_scores[1:], strict=False)
    ]
    strict_delta = round(strict_scores[-1] - strict_scores[0], 2)

    trend = _trend_from_delta(strict_delta)

    if (
        trend == "improving"
        and all_time_high is not None
        and strict_scores[-1] < all_time_high - 2.0
    ):
        trend = "recovering"

    if (
        trend == "improving"
        and cycle_start_score is not None
        and strict_scores[-1] < cycle_start_score - 0.5
    ):
        trend = "recovering"

    return ScoreTrajectory(
        strict_scores=[round(score, 2) for score in strict_scores],
        strict_delta=strict_delta,
        trend=trend,
        best_scan_delta=max(deltas, default=0.0),
        worst_scan_delta=min(deltas, default=0.0),
        cycle_start_score=cycle_start_score,
        all_time_high=all_time_high,
    )


def dimension_trajectories(
    scan_history: Sequence[Mapping[str, Any]],
    current_dim_scores: dict[str, Any],
    work_items: Mapping[str, object],
    window: int = 5,
) -> dict[str, DimensionTrajectory]:
    recent = [entry for entry in scan_history if isinstance(entry, dict)][-window:]
    historical: dict[str, list[float]] = defaultdict(list)
    for entry in recent:
        dimension_scores = entry.get("dimension_scores")
        if not isinstance(dimension_scores, dict):
            continue
        for name, score_data in dimension_scores.items():
            if not isinstance(score_data, dict):
                continue
            if "strict" in score_data:
                strict = _as_float(score_data.get("strict"))
            else:
                strict = _as_float(score_data.get("score"))
            if strict is not None:
                historical[str(name)].append(round(strict, 2))

    investment_by_dim: Counter[str] = Counter()
    for issue in work_items.values():
        if not isinstance(issue, dict):
            continue
        if issue.get("resolved_at") or str(issue.get("status", "")) in _ACTIVELY_RESOLVED_STATUSES:
            investment_by_dim[dimension_name_for_issue(issue)] += 1

    names = set(historical) | {
        str(name)
        for name, score_data in current_dim_scores.items()
        if isinstance(score_data, dict)
    }
    trajectories: dict[str, DimensionTrajectory] = {}
    for name in sorted(names):
        scores = list(historical.get(name, []))
        current = current_dim_scores.get(name, {})
        strict = None
        if isinstance(current, dict):
            if "strict" in current:
                strict = _as_float(current.get("strict"))
            else:
                strict = _as_float(current.get("score"))
        if strict is not None and (not scores or scores[-1] != round(strict, 2)):
            scores.append(round(strict, 2))
        scores = scores[-window:]
        delta = scores[-1] - scores[0] if len(scores) >= 2 else 0.0
        trend = _trend_from_delta(delta)
        if len(scores) >= 3 and max(scores) - min(scores) <= 0.5:
            trend = "stagnant"
        headroom = round(100.0 - (scores[-1] if scores else strict or 100.0), 2)
        trajectories[name] = DimensionTrajectory(
            name=name,
            strict_scores=scores,
            trend=trend,
            headroom=max(0.0, headroom),
            recent_investment=investment_by_dim.get(name, 0),
        )
    return trajectories


def file_churn_hotspots(work_items: Mapping[str, object]) -> list[FileChurnEntry]:
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"resolved": 0, "open": 0, "detectors": set()}
    )
    for issue in work_items.values():
        if not isinstance(issue, dict):
            continue
        file_path = str(issue.get("file", "")).strip()
        if not file_path:
            continue
        bucket = buckets[file_path]
        bucket["detectors"].add(str(issue.get("detector", "")))
        status = str(issue.get("status", ""))
        if status == Status.OPEN:
            bucket["open"] += 1
        elif issue.get("resolved_at") or status in _ACTIVELY_RESOLVED_STATUSES:
            bucket["resolved"] += 1
    hotspots = [
        FileChurnEntry(
            file=file_path,
            resolved_count=int(data["resolved"]),
            current_open_count=int(data["open"]),
            detectors=sorted(detector for detector in data["detectors"] if detector),
        )
        for file_path, data in buckets.items()
        if data["resolved"] and data["open"]
    ]
    hotspots.sort(
        key=lambda entry: (
            -(entry.resolved_count + entry.current_open_count),
            -len(entry.detectors),
            entry.file,
        )
    )
    return hotspots


def rework_loop_detection(work_items: Mapping[str, object]) -> list[ReworkLoopEntry]:
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"resolved": 0, "open": 0, "reopen": 0, "files": set()}
    )
    for issue in work_items.values():
        if not isinstance(issue, dict):
            continue
        dimension = dimension_name_for_issue(issue)
        if dimension == "unknown":
            continue
        bucket = grouped[dimension]
        file_path = str(issue.get("file", "")).strip()
        if file_path:
            bucket["files"].add(file_path)
        reopen_count = coerce_count(issue.get("reopen_count"))
        bucket["reopen"] += 0 if reopen_count is None else reopen_count
        status = str(issue.get("status", ""))
        if status == Status.OPEN:
            bucket["open"] += 1
        elif issue.get("resolved_at") or status in _ACTIVELY_RESOLVED_STATUSES:
            bucket["resolved"] += 1

    loops = [
        ReworkLoopEntry(
            dimension=dimension,
            resolved_count=int(data["resolved"]),
            new_open_count=int(data["open"]),
            reopen_count=int(data["reopen"]),
            affected_files=sorted(data["files"])[:10],
        )
        for dimension, data in grouped.items()
        if (data["resolved"] and data["open"]) or data["reopen"]
    ]
    loops.sort(
        key=lambda entry: (
            -(entry.resolved_count + entry.new_open_count + entry.reopen_count),
            entry.dimension,
        )
    )
    return loops


def wontfix_debt_trajectory(
    scan_history: Sequence[Mapping[str, Any]],
    work_items: Mapping[str, object],
    dim_scores: dict[str, Any],
) -> DebtTrajectory:
    current_wontfix = sum(
        1
        for issue in work_items.values()
        if isinstance(issue, dict)
        and str(issue.get("status", "")) in {Status.WONTFIX, Status.FALSE_POSITIVE}
    )
    gaps = []
    for name, score_data in dim_scores.items():
        if not isinstance(score_data, dict):
            continue
        overall = _as_float(score_data.get("score"))
        strict = _as_float(score_data.get("strict"))
        if overall is None or strict is None:
            continue
        gaps.append((str(name), round(overall - strict, 2)))
    worst_dimension, worst_gap = (None, 0.0)
    if gaps:
        worst_dimension, worst_gap = max(gaps, key=lambda item: item[1])

    recent_gaps = []
    for entry in [history for history in scan_history if isinstance(history, dict)][-5:]:
        overall = _as_float(entry.get("overall_score"))
        strict = _as_float(entry.get("strict_score"))
        if overall is None or strict is None:
            continue
        recent_gaps.append(round(overall - strict, 2))
    trend = "stable"
    if len(recent_gaps) >= 2:
        delta = recent_gaps[-1] - recent_gaps[0]
        if delta > 0.5:
            trend = "growing"
        elif delta < -0.5:
            trend = "shrinking"
    return DebtTrajectory(
        current_wontfix=current_wontfix,
        trend=trend,
        worst_dimension=worst_dimension,
        worst_dimension_gap=worst_gap,
    )


__all__ = [
    "dimension_name_for_issue",
    "DebtTrajectory",
    "DimensionTrajectory",
    "FileChurnEntry",
    "ReworkLoopEntry",
    "ScoreTrajectory",
    "dimension_trajectories",
    "file_churn_hotspots",
    "rework_loop_detection",
    "score_trajectory",
    "wontfix_debt_trajectory",
]
