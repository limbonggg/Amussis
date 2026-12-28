"""Historical trend and regression analytics engine."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from amussis.engine.contracts.state_boundary import (
    StateSnapshotView,
    _coerce_float,
    _coerce_int,
)
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_metadata_by_lang,
)

_REGRESSION_STRICT_THRESHOLD = -0.5


def _first_str(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _first_optional_float(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        val = mapping.get(key)
        if val is not None:
            parsed = _coerce_float(val, math.nan)
            if math.isfinite(parsed):
                return parsed
    return None


def _first_int(mapping: Mapping[str, Any], keys: tuple[str, ...], default: int = 0) -> int:
    for key in keys:
        if mapping.get(key) is not None:
            return _coerce_int(mapping.get(key), default)
    return default


@dataclass(frozen=True, slots=True)
class TrendPoint:
    """Single historical scan measurement in a trend series."""

    scan_number: int
    timestamp: str
    strict_score: float
    objective_score: float
    overall_score: float
    open_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "scan_number": self.scan_number,
            "timestamp": self.timestamp,
            "strict_score": self.strict_score,
            "objective_score": self.objective_score,
            "overall_score": self.overall_score,
            "open_count": self.open_count,
        }


@dataclass(frozen=True, slots=True)
class TrendReport:
    """Windowed trend summary with score deltas, velocity, and regression status."""

    points: tuple[TrendPoint, ...]
    window: int
    strict_delta: float
    objective_delta: float
    open_delta: int
    velocity_per_scan: float
    regressed: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "window": self.window,
            "points": [point.to_dict() for point in self.points],
            "strict_delta": self.strict_delta,
            "objective_delta": self.objective_delta,
            "open_delta": self.open_delta,
            "velocity_per_scan": self.velocity_per_scan,
            "regressed": self.regressed,
        }


def _parse_history_entry(
    entry: Mapping[str, Any], index: int
) -> tuple[TrendPoint, int | None] | None:
    strict = _first_optional_float(entry, ("strict_score", "strict"))
    objective = _first_optional_float(entry, ("objective_score", "objective"))
    overall = _first_optional_float(entry, ("overall_score", "overall"))
    if strict is None or objective is None or overall is None:
        return None
    raw_scan_num = _first_int(entry, ("scan_number", "scan"), 0)
    explicit = raw_scan_num if raw_scan_num > 0 else None
    return (
        TrendPoint(
            scan_number=index,
            timestamp=_first_str(entry, ("timestamp", "scanned_at")),
            strict_score=strict,
            objective_score=objective,
            overall_score=overall,
            open_count=max(0, _first_int(entry, ("open_count", "open"), 0)),
        ),
        explicit,
    )


def _snapshot_open_count(state: Mapping[str, Any], snapshot: StateSnapshotView) -> int:
    if snapshot.work_items:
        return len(snapshot.open_items())
    stats = state.get("stats")
    if isinstance(stats, Mapping):
        return max(0, _first_int(stats, ("open_count", "open"), 0))
    return max(0, _first_int(state, ("open_count", "open"), 0))


def _has_snapshot_scores(state: Mapping[str, Any]) -> bool:
    return (
        _first_optional_float(state, ("strict_score", "strict")) is not None
        and _first_optional_float(state, ("objective_score", "objective")) is not None
        and _first_optional_float(state, ("overall_score", "overall")) is not None
    )


def _is_empty_placeholder(state: Mapping[str, Any]) -> bool:
    metadata = state.get("scan_metadata")
    return isinstance(metadata, Mapping) and metadata.get("source") == "empty"


def _timestamp_candidates(
    state: Mapping[str, Any], metadata: Mapping[str, Any]
) -> list[str]:
    candidates: list[str] = []
    boundary = last_scan_for_lang(state).strip()
    if boundary:
        candidates.append(boundary)
    for key in ("last_deferred_scan", "last_measurement_scan"):
        for container in (state, metadata):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                candidates.append(value.strip())
    return candidates


def _lang_deferred_timestamps(state: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for entry in scan_metadata_by_lang(state).values():
        value = entry.get("last_deferred_scan")
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def _snapshot_timestamp(state: Mapping[str, Any]) -> str:
    raw_metadata = state.get("scan_metadata")
    metadata: Mapping[str, Any] = (
        raw_metadata if isinstance(raw_metadata, Mapping) else {}
    )
    candidates = _timestamp_candidates(state, metadata)
    candidates.extend(_lang_deferred_timestamps(state))
    if candidates:
        return max(candidates)
    return _first_str(state, ("timestamp", "scanned_at"))


def _has_snapshot_data(state: Mapping[str, Any], snapshot: StateSnapshotView) -> bool:
    if _is_empty_placeholder(state):
        return False
    if snapshot.scan_count > 0 or snapshot.work_items:
        return True
    return bool(_snapshot_timestamp(state))


def _snapshot_point(
    state: Mapping[str, Any],
    snapshot: StateSnapshotView,
    scan_number: int,
) -> TrendPoint:
    return TrendPoint(
        scan_number=max(1, scan_number),
        timestamp=_snapshot_timestamp(state),
        strict_score=snapshot.strict_score,
        objective_score=snapshot.objective_score,
        overall_score=snapshot.overall_score,
        open_count=_snapshot_open_count(state, snapshot),
    )


def _bracket_anchors(
    ordinal: int, anchors: tuple[tuple[int, int], ...]
) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    previous: tuple[int, int] | None = None
    following: tuple[int, int] | None = None
    for anchor_ordinal, anchor_number in anchors:
        if anchor_ordinal < ordinal:
            previous = (anchor_ordinal, anchor_number)
        elif anchor_ordinal > ordinal:
            following = (anchor_ordinal, anchor_number)
            break
    return previous, following


def _number_between_anchors(
    ordinal: int,
    previous: tuple[int, int] | None,
    following: tuple[int, int] | None,
) -> int | None:
    if previous is not None:
        candidate = previous[1] + (ordinal - previous[0])
        if following is None or candidate < following[1]:
            return max(1, candidate)
    if following is not None:
        candidate = following[1] - (following[0] - ordinal)
        if candidate >= 1 and (previous is None or candidate > previous[1]):
            return candidate
    return None


def _resolve_history_number(
    point: TrendPoint,
    explicit: int | None,
    anchors: tuple[tuple[int, int], ...],
    offset: int,
) -> int:
    if explicit is not None:
        return explicit
    ordinal = point.scan_number
    previous, following = _bracket_anchors(ordinal, anchors)
    resolved = _number_between_anchors(ordinal, previous, following)
    if resolved is not None:
        return resolved
    return max(1, offset + ordinal)


def _advances_history(latest: TrendPoint, current: TrendPoint) -> bool:
    """Whether *current* is a scan the history does not already record.

    Between scans the live document still carries the last scan's timestamp
    and number; resolving findings mutates only its scores and open count.
    Appending that view fabricated a second point for one scan (same number,
    same timestamp, different metrics) and a bogus ``open_delta``. An
    identical non-empty timestamp is already recorded; a timestamp decides
    when both sides carry one, and the scan number is only the fallback for
    a missing timestamp.
    """
    if current.timestamp and latest.timestamp:
        if current.timestamp == latest.timestamp:
            return False
        return current.timestamp > latest.timestamp
    return current.scan_number > latest.scan_number


def _matches_snapshot(latest: TrendPoint, current: TrendPoint) -> bool:
    if latest.timestamp and current.timestamp:
        return latest.timestamp == current.timestamp
    # A missing timestamp on either side (or both) is a hole rather than
    # evidence of a different scan; fall back to metric equality.
    return (
        math.isclose(latest.strict_score, current.strict_score, abs_tol=1e-6)
        and math.isclose(latest.objective_score, current.objective_score, abs_tol=1e-6)
        and math.isclose(latest.overall_score, current.overall_score, abs_tol=1e-6)
        and latest.open_count == current.open_count
    )


def _parsed_history(raw_history: object) -> list[tuple[TrendPoint, int | None]]:
    if not isinstance(raw_history, (list, tuple)):
        return []
    parsed_history: list[tuple[TrendPoint, int | None]] = []
    for ordinal, entry in enumerate(raw_history, start=1):
        if not isinstance(entry, Mapping):
            continue
        parsed = _parse_history_entry(entry, ordinal)
        if parsed is not None:
            parsed_history.append(parsed)
    return parsed_history


def _snapshot_probe(
    d: Mapping[str, Any], snapshot: StateSnapshotView
) -> TrendPoint | None:
    if not (_has_snapshot_data(d, snapshot) and _has_snapshot_scores(d)):
        return None
    return _snapshot_point(d, snapshot, 1)


def _history_offset(
    raw_history: object,
    snapshot: StateSnapshotView,
    append_snapshot: bool,
) -> int:
    if snapshot.scan_count <= 0:
        return 0
    raw_len = len(raw_history) if isinstance(raw_history, (list, tuple)) else 0
    return max(0, snapshot.scan_count - raw_len - (1 if append_snapshot else 0))


def _numbered_history_points(
    parsed_history: list[tuple[TrendPoint, int | None]],
    *,
    offset: int,
) -> list[TrendPoint]:
    anchors = tuple(
        (point.scan_number, explicit)
        for point, explicit in parsed_history
        if explicit is not None
    )
    points: list[TrendPoint] = []
    for point, explicit in parsed_history:
        number = _resolve_history_number(point, explicit, anchors, offset)
        points.append(
            point if number == point.scan_number else replace(point, scan_number=number)
        )
    return points


def _snapshot_number(snapshot: StateSnapshotView, points: list[TrendPoint]) -> int:
    if snapshot.scan_count > 0:
        return snapshot.scan_count
    return max(1, points[-1].scan_number + 1)


def _history_points(
    raw_history: object,
    d: Mapping[str, Any],
    snapshot: StateSnapshotView,
    parsed_history: list[tuple[TrendPoint, int | None]],
) -> list[TrendPoint]:
    if not parsed_history:
        if _has_snapshot_data(d, snapshot):
            number = snapshot.scan_count if snapshot.scan_count > 0 else 1
            return [_snapshot_point(d, snapshot, number)]
        return []
    probe = _snapshot_probe(d, snapshot)
    append_snapshot = probe is not None and not _matches_snapshot(
        parsed_history[-1][0], probe
    )
    offset = _history_offset(raw_history, snapshot, append_snapshot)
    points = _numbered_history_points(parsed_history, offset=offset)
    if append_snapshot and probe is not None:
        current = _snapshot_point(
            d, snapshot, _snapshot_number(snapshot, points)
        )
        if _advances_history(points[-1], current):
            points.append(current)
    return points


def _trend_summary(
    windowed: tuple[TrendPoint, ...],
) -> tuple[float, float, int, float, bool]:
    if len(windowed) < 2:
        return 0.0, 0.0, 0, 0.0, False
    oldest, newest = windowed[0], windowed[-1]
    strict_delta = round(newest.strict_score - oldest.strict_score, 4)
    objective_delta = round(newest.objective_score - oldest.objective_score, 4)
    open_delta = newest.open_count - oldest.open_count
    velocity_per_scan = round(strict_delta / (len(windowed) - 1), 4)
    regressed = strict_delta < _REGRESSION_STRICT_THRESHOLD or open_delta > 0
    return strict_delta, objective_delta, open_delta, velocity_per_scan, regressed


def compute_trend(state: object, *, window: int = 10) -> TrendReport:
    """Compute a windowed historical trend and regression report from state."""
    effective_window = max(1, _coerce_int(window, 10))
    d: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    snapshot = StateSnapshotView.from_state(d)
    raw_history = d.get("scan_history", [])
    parsed_history = _parsed_history(raw_history)
    points = _history_points(raw_history, d, snapshot, parsed_history)
    windowed = tuple(points[-effective_window:])
    strict_delta, objective_delta, open_delta, velocity_per_scan, regressed = (
        _trend_summary(windowed)
    )
    return TrendReport(
        points=windowed,
        window=effective_window,
        strict_delta=strict_delta,
        objective_delta=objective_delta,
        open_delta=open_delta,
        velocity_per_scan=velocity_per_scan,
        regressed=regressed,
    )


__all__ = ["TrendPoint", "TrendReport", "compute_trend"]
