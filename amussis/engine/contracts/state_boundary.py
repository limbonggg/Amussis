"""Frozen dataclass boundary contracts for core Amussis state projections."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from amussis.engine.contracts.state_reads import scan_count_total

_MAX_COERCED_INT = 10**18


def _coerce_str(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _coerce_bool(value: Any, default: bool = False) -> bool:
    return value if isinstance(value, bool) else default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except (OverflowError, TypeError, ValueError):
            return default
        return parsed if math.isfinite(parsed) else default
    if isinstance(value, str) and value.strip():
        try:
            parsed = float(value.strip())
        except (OverflowError, TypeError, ValueError):
            return default
        return parsed if math.isfinite(parsed) else default
    return default


def _coerce_first_float(
    mapping: Mapping[str, Any],
    keys: tuple[str, ...],
    default: float = 0.0,
) -> float:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            parsed = _coerce_float(value, math.nan)
            if math.isfinite(parsed):
                return parsed
    return default


def _coerce_bounded_int(value: int | float, default: int) -> int:
    if not isinstance(value, int):
        if (
            not math.isfinite(value)
            or abs(value) > _MAX_COERCED_INT
            or not value.is_integer()
        ):
            return default
        value = int(value)
    return value if abs(value) <= _MAX_COERCED_INT else default


def _coerce_int_from_text(value: str, default: int) -> int:
    stripped = value.strip()
    try:
        parsed_int = int(stripped)
    except ValueError:
        parsed_float = _coerce_float(stripped, math.nan)
        if (
            not math.isfinite(parsed_float)
            or abs(parsed_float) > _MAX_COERCED_INT
            or not parsed_float.is_integer()
        ):
            return default
        return int(parsed_float)
    return parsed_int if abs(parsed_int) <= _MAX_COERCED_INT else default


def _coerce_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int | float):
        return _coerce_bounded_int(value, default)
    if isinstance(value, str) and value.strip():
        return _coerce_int_from_text(value, default)
    return default


@dataclass(frozen=True, slots=True)
class WorkItemRecord:
    """Immutable boundary record for a single tracked work item."""

    id: str
    detector: str
    file: str
    status: str
    tier: int
    confidence: str
    summary: str
    suppressed: bool = False

    @classmethod
    def from_mapping(cls, item_id: str, raw: object) -> WorkItemRecord:
        d: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        return cls(
            id=_coerce_str(d.get("id")) or _coerce_str(item_id),
            detector=_coerce_str(d.get("detector")),
            file=_coerce_str(d.get("file")),
            status=_coerce_str(d.get("status")),
            tier=_coerce_int(d.get("tier"), 0),
            confidence=_coerce_str(d.get("confidence")),
            summary=_coerce_str(d.get("summary")),
            suppressed=_coerce_bool(d.get("suppressed"), False),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id, "detector": self.detector, "file": self.file,
            "status": self.status, "tier": self.tier, "confidence": self.confidence,
            "summary": self.summary, "suppressed": self.suppressed,
        }


@dataclass(frozen=True, slots=True)
class DimensionScoreRecord:
    """Immutable boundary record for a single scoring dimension."""

    name: str
    score: float
    strict_score: float
    checks: int
    issues: int
    tier: int

    @classmethod
    def from_mapping(cls, name: str, raw: object) -> DimensionScoreRecord:
        d: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        score = _coerce_float(d.get("score"), 0.0)
        raw_strict = d.get("strict_score") if d.get("strict_score") is not None else d.get("strict")
        raw_issues = d.get("issues") if d.get("issues") is not None else d.get("failing")
        return cls(
            name=_coerce_str(name),
            score=score,
            strict_score=_coerce_float(raw_strict, score),
            checks=_coerce_int(d.get("checks"), 0),
            issues=_coerce_int(raw_issues, 0),
            tier=_coerce_int(d.get("tier"), 0),
        )


@dataclass(frozen=True, slots=True)
class ScanCoverageRecord:
    """Immutable boundary record for one detector's scan coverage."""

    detector: str
    status: str
    confidence: float
    summary: str

    @classmethod
    def from_mapping(cls, detector: str, raw: object) -> ScanCoverageRecord:
        d: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        return cls(
            detector=_coerce_str(d.get("detector")) or _coerce_str(detector),
            status=_coerce_str(d.get("status")),
            confidence=_coerce_float(d.get("confidence"), 0.0),
            summary=_coerce_str(d.get("summary")),
        )


def _extract_scan_count(state: Mapping[str, Any]) -> int:
    total = scan_count_total(state)
    if total is not None:
        return int(total)
    raw_count = state.get("scan_count")
    if raw_count is not None:
        parsed = _coerce_int(raw_count, -1)
        if parsed >= 0:
            return parsed
    history = state.get("scan_history")
    if isinstance(history, (list, tuple)):
        return len(history)
    return 0


def _coverage_severity_rank(status: str) -> int:
    normalized = status.strip().lower()
    if not normalized:
        return 0
    return 1 if normalized == "full" else 2


def _merge_coverage_record(
    by_detector: dict[str, ScanCoverageRecord],
    candidate: ScanCoverageRecord,
) -> None:
    existing = by_detector.get(candidate.detector)
    if existing is None:
        by_detector[candidate.detector] = candidate
        return
    cand_rank = _coverage_severity_rank(candidate.status)
    exist_rank = _coverage_severity_rank(existing.status)
    if cand_rank > exist_rank or (
        cand_rank == exist_rank and candidate.confidence < existing.confidence
    ):
        by_detector[candidate.detector] = candidate


def _merge_nested_coverage(
    by_detector: dict[str, ScanCoverageRecord], nested: Mapping[str, Any]
) -> None:
    for detector, record in nested.items():
        if not isinstance(record, Mapping):
            continue
        _merge_coverage_record(
            by_detector, ScanCoverageRecord.from_mapping(str(detector), record)
        )


def _extract_coverage(raw_coverage: Any) -> tuple[ScanCoverageRecord, ...]:
    if not isinstance(raw_coverage, Mapping):
        return ()
    by_detector: dict[str, ScanCoverageRecord] = {}
    for key, entry in raw_coverage.items():
        if not isinstance(entry, Mapping):
            continue
        nested = entry.get("detectors")
        if isinstance(nested, Mapping):
            _merge_nested_coverage(by_detector, nested)
            continue
        _merge_coverage_record(
            by_detector, ScanCoverageRecord.from_mapping(str(key), entry)
        )
    return tuple(by_detector.values())


@dataclass(frozen=True, slots=True)
class StateSnapshotView:
    """Immutable typed projection of an Amussis state snapshot."""

    version: int
    overall_score: float
    objective_score: float
    strict_score: float
    verified_strict_score: float
    scan_count: int
    work_items: tuple[WorkItemRecord, ...]
    dimension_scores: tuple[DimensionScoreRecord, ...]
    scan_coverage: tuple[ScanCoverageRecord, ...]

    @classmethod
    def from_state(cls, state: object) -> StateSnapshotView:
        d: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
        raw_items = d.get("work_items") if isinstance(d.get("work_items"), Mapping) else d.get("issues")
        raw_dims = d.get("dimension_scores")
        return cls(
            version=_coerce_int(d.get("version"), 0),
            overall_score=_coerce_first_float(d, ("overall_score", "overall"), 0.0),
            objective_score=_coerce_first_float(d, ("objective_score", "objective"), 0.0),
            strict_score=_coerce_first_float(d, ("strict_score", "strict"), 0.0),
            verified_strict_score=_coerce_float(d.get("verified_strict_score"), 0.0),
            scan_count=_extract_scan_count(d),
            work_items=(
                tuple(WorkItemRecord.from_mapping(str(k), v) for k, v in raw_items.items() if isinstance(v, Mapping))
                if isinstance(raw_items, Mapping) else ()
            ),
            dimension_scores=(
                tuple(DimensionScoreRecord.from_mapping(str(k), v) for k, v in raw_dims.items() if isinstance(v, Mapping))
                if isinstance(raw_dims, Mapping) else ()
            ),
            scan_coverage=_extract_coverage(d.get("scan_coverage")),
        )

    def open_items(self) -> tuple[WorkItemRecord, ...]:
        """Return items with status ``open``, excluding suppressed records."""
        return tuple(i for i in self.work_items if i.status == "open" and not i.suppressed)

    def items_by_detector(self, detector: str) -> tuple[WorkItemRecord, ...]:
        """Return all items whose detector name matches exactly (any status)."""
        return tuple(i for i in self.work_items if i.detector == detector)

    def coverage_warnings(self) -> tuple[ScanCoverageRecord, ...]:
        """Return coverage records whose trimmed, lowercased status is non-empty and not ``full``."""
        return tuple(
            r for r in self.scan_coverage
            if (status := r.status.strip().lower()) and status != "full"
        )


__all__ = ["DimensionScoreRecord", "ScanCoverageRecord", "StateSnapshotView", "WorkItemRecord"]
