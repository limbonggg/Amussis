"""Work-item and score-related TypedDict models for persisted state payloads."""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict

from amussis.base.enums import Status


class WorkItem(TypedDict):
    """The central data structure: a normalized tracked work item."""

    id: str
    detector: str
    work_item_kind: str
    issue_kind: str
    origin: str
    file: str
    tier: int
    confidence: str
    summary: str
    detail: dict[str, Any]
    status: Status
    note: str | None
    first_seen: str
    last_seen: str
    resolved_at: str | None
    resolution_kind: NotRequired[str | None]
    reopen_count: int
    suppressed: NotRequired[bool]
    suppressed_at: NotRequired[str | None]
    suppression_pattern: NotRequired[str | None]
    resolution_attestation: NotRequired[dict[str, str | bool | None]]
    lang: NotRequired[str]
    zone: NotRequired[str]


Issue = WorkItem


class TierStats(TypedDict, total=False):
    open: int
    fixed: int
    auto_resolved: int
    wontfix: int
    false_positive: int
    deferred: int
    triaged_out: int


class StateStats(TypedDict, total=False):
    total: int
    open: int
    fixed: int
    auto_resolved: int
    wontfix: int
    false_positive: int
    deferred: int
    triaged_out: int
    by_tier: dict[str, TierStats]


class DimensionScore(TypedDict, total=False):
    """One dimension's persisted measurement.

    Every numeric field here is *persisted input*: a hand-edited or legacy file
    may hold ``null``, ``true``, a container, or a numeric string where the
    annotation says ``float``. Readers go through
    ``amussis.base.coercions.coerce_number``, which tolerates a numeric string
    and reads anything else as absent — so the annotation describes what the
    scorer writes, not a guarantee about what is on disk.
    """

    score: float
    strict: float
    verified_strict_score: float
    checks: int
    failing: int
    tier: int
    carried_forward: bool
    status: str
    detectors: dict[str, Any]
    strict_failing: int
    strict_detectors: dict[str, Any]
    coverage_status: str
    coverage_confidence: float
    coverage_impacts: list[dict[str, Any]]


class ScoreConfidenceDetector(TypedDict, total=False):
    """Detector-level confidence details persisted after each scan."""

    detector: str
    status: str
    confidence: float
    summary: str
    impact: str
    remediation: str
    tool: str
    reason: str


class ScoreConfidenceModel(TypedDict, total=False):
    """State-level score confidence summary."""

    status: str
    confidence: float
    detectors: list[ScoreConfidenceDetector]
    dimensions: list[str]


class ScanHistoryEntry(TypedDict, total=False):
    timestamp: str
    lang: str | None
    strict_score: float | None
    verified_strict_score: float | None
    objective_score: float | None
    overall_score: float | None
    open: int
    diff_new: int
    diff_resolved: int
    ignored: int
    raw_issues: int
    suppressed_pct: float
    ignore_patterns: int
    subjective_integrity: dict[str, Any] | None
    dimension_scores: dict[str, dict[str, float | None]] | None
    score_confidence: ScoreConfidenceModel | None
    score_attribution: dict[str, Any] | None


__all__ = [
    "WorkItem",
    "Issue",
    "TierStats",
    "StateStats",
    "DimensionScore",
    "ScoreConfidenceDetector",
    "ScoreConfidenceModel",
    "ScanHistoryEntry",
]
