"""Pure helpers for score attribution signals and formatting."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from amussis.engine._scoring.attribution_diff import (
    DetectorDelta,
    _LEFT_POPULATION,
    _classify,
    _delta_rows,
    _failing_counts,
)
from amussis.engine._scoring.attribution_math import (
    _DetectorRow,
    _EPSILON,
    _detector_rows,
)
from amussis.engine._scoring.policy.core import ScoreMode


class _AttributionDiff(NamedTuple):
    transitions: dict[tuple[str, str], int]
    new_findings: int
    resolved_findings: int
    reopened: int
    suppressed: int
    scope_by_detector: dict[str, dict[str, int]]
    vanished_by_detector: dict[str, int]
    verified_by_detector: dict[str, int]
    failing_rows: dict[str, DetectorDelta]
    denominator_rows: dict[str, DetectorDelta]


def _prepare_attribution_diff(
    before_items: Mapping[str, Mapping[str, Any]],
    after_items: Mapping[str, Mapping[str, Any]],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    score_mode: ScoreMode,
) -> _AttributionDiff:
    (
        transitions,
        new_findings,
        resolved_findings,
        reopened,
        suppressed,
        scope_by_detector,
        vanished_by_detector,
        verified_by_detector,
    ) = _classify(before_items, after_items, score_mode)
    failing_rows = _delta_rows(
        _failing_counts(before_items, score_mode),
        _failing_counts(after_items, score_mode),
    )
    denominator_rows = _delta_rows(before_potentials, after_potentials)
    return _AttributionDiff(
        transitions=transitions,
        new_findings=new_findings,
        resolved_findings=resolved_findings,
        reopened=reopened,
        suppressed=suppressed,
        scope_by_detector=scope_by_detector,
        vanished_by_detector=vanished_by_detector,
        verified_by_detector=verified_by_detector,
        failing_rows=failing_rows,
        denominator_rows=denominator_rows,
    )


@dataclass(frozen=True)
class _Signal:
    detector: str
    failing_before: int
    failing_after: int
    potential_before: int
    potential_after: int
    weighted_before: float
    weighted_after: float
    effect: float
    scope_kinds: dict[str, int] = field(default_factory=dict)
    vanished: int = 0
    verified: int = 0


def _row_weighted(row: _DetectorRow | None) -> float:
    if row is not None:
        return row.weighted
    return 0.0


def _detector_signal(
    detector: str,
    effects: Mapping[str, float],
    failing_rows: Mapping[str, DetectorDelta],
    denominator_rows: Mapping[str, DetectorDelta],
    before_rows: Mapping[str, _DetectorRow],
    after_rows: Mapping[str, _DetectorRow],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    scope_by_detector: Mapping[str, Mapping[str, int]],
    vanished_by_detector: Mapping[str, int],
    verified_by_detector: Mapping[str, int],
) -> _Signal | None:
    failing = failing_rows.get(detector)
    failing_before, failing_after = (
        (failing.before, failing.after) if failing else (0, 0)
    )
    denominator = denominator_rows.get(detector)
    potential_before, potential_after = (
        (denominator.before, denominator.after)
        if denominator
        else (
            before_potentials.get(detector, 0),
            after_potentials.get(detector, 0),
        )
    )
    weighted_before = _row_weighted(before_rows.get(detector))
    weighted_after = _row_weighted(after_rows.get(detector))
    if not (
        failing_before != failing_after
        or potential_before != potential_after
        or abs(weighted_after - weighted_before) > _EPSILON
    ):
        return None
    return _Signal(
        detector=detector,
        failing_before=failing_before,
        failing_after=failing_after,
        potential_before=potential_before,
        potential_after=potential_after,
        weighted_before=weighted_before,
        weighted_after=weighted_after,
        effect=effects.get(detector, 0.0),
        scope_kinds=dict(scope_by_detector.get(detector, {})),
        vanished=vanished_by_detector.get(detector, 0),
        verified=verified_by_detector.get(detector, 0),
    )


def _movement_sort_key(signal: _Signal) -> tuple[float, float, float, str]:
    return (
        -abs(signal.effect),
        -abs(signal.failing_after - signal.failing_before),
        -abs(signal.potential_after - signal.potential_before),
        signal.detector,
    )


def _collect_movements(
    effects: Mapping[str, float],
    failing_rows: Mapping[str, DetectorDelta],
    denominator_rows: Mapping[str, DetectorDelta],
    before_dimensions: Mapping[str, dict],
    after_dimensions: Mapping[str, dict],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    scope_by_detector: Mapping[str, Mapping[str, int]],
    vanished_by_detector: Mapping[str, int],
    verified_by_detector: Mapping[str, int],
) -> list[_Signal]:
    before_rows = _detector_rows(before_dimensions)
    after_rows = _detector_rows(after_dimensions)
    detectors = (
        set(effects)
        | set(failing_rows)
        | set(denominator_rows)
        | set(before_rows)
        | set(after_rows)
    )
    movements: list[_Signal] = []
    for detector in detectors:
        signal = _detector_signal(
            detector,
            effects,
            failing_rows,
            denominator_rows,
            before_rows,
            after_rows,
            before_potentials,
            after_potentials,
            scope_by_detector,
            vanished_by_detector,
            verified_by_detector,
        )
        if signal is not None:
            movements.append(signal)
    movements.sort(key=_movement_sort_key)
    return movements


def _scope_reason(scope_kinds: Mapping[str, int]) -> str:
    kind, count = max(
        scope_kinds.items(), key=lambda item: (item[1], item[0])
    )
    if kind == _LEFT_POPULATION:
        return f"{count} finding(s) left the scored population"
    return f"{count} finding(s) left scan scope ({kind})"


def _resolution_evidence(signal: _Signal) -> list[str]:
    evidence: list[str] = []
    if signal.verified:
        evidence.append(f"{signal.verified} verified resolution(s)")
    if signal.vanished:
        evidence.append(f"{signal.vanished} vanished without verification")
    return evidence


def _failing_delta_reason(signal: _Signal) -> str | None:
    delta = signal.failing_after - signal.failing_before
    if delta != 0:
        if delta < 0:
            text = f"{-delta} fewer failing finding(s)"
        else:
            text = f"{delta} more failing finding(s)"
        evidence = _resolution_evidence(signal)
        if evidence:
            text += " (" + "; ".join(evidence) + ")"
        return text
    if signal.verified:
        return f"{signal.verified} resolution(s) verified"
    return None


def _denominator_reason(signal: _Signal) -> str | None:
    if signal.potential_after != signal.potential_before:
        return f"denominator {signal.potential_before} -> {signal.potential_after}"
    return None


def _truncated_row_counts(
    dropped_failing: int, dropped_denominator: int
) -> dict[str, int]:
    return {
        key: value
        for key, value in (
            ("failing_detectors", dropped_failing),
            ("denominator_detectors", dropped_denominator),
        )
        if value
    }
