"""TypedDict model definitions for persisted state payloads.

State read port (contracts layer): the persisted document shapes every
consumer reads, defined here so queue, scoring, plan, and review
consumers depend on the L1 contract leaf instead of the `_state` schema
internals. The schema implementation (`_state/schema.py`: defaults,
repair, migrations) stays persistence-internal and consumes these types;
it re-exports them for its own internal callers.
"""

from __future__ import annotations

from typing import Any, NotRequired, Required, TypedDict

from amussis.engine.contracts.issues import Issue, WorkItem
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_types_issues import (
    DimensionScore,
    ScanHistoryEntry,
    ScoreConfidenceDetector,
    ScoreConfidenceModel,
    StateStats,
    TierStats,
)
from amussis.engine.contracts.state_types_review import (
    AssessmentImportAuditEntry,
    AttestationLogEntry,
    ConcernDismissal,
    ContextInsight,
    DimensionContext,
    DimensionCoverageEntry,
    IgnoreIntegrityModel,
    LangCapability,
    ReviewCacheModel,
    RunnerUsageEntry,
    SubjectiveAssessment,
    SubjectiveAssessmentJudgment,
    SubjectiveIntegrity,
)
from amussis.engine.contracts.coverage_types import ScanCoverageRecord


#: Top-level ``scan_metadata`` keys that are not per-language entries. Every
#: other mapping value under ``scan_metadata`` is a :class:`LangScanMetadata`
#: entry keyed by language (schema v5); these keys stay project-level.
SCAN_METADATA_RESERVED_KEYS: frozenset[str] = frozenset(
    {
        "source",
        "plan_queue_available",
        "reconstructed_issue_count",
        "reconstructed_work_item_count",
        "last_measurement_scan",
        "measure_only_scans_since_baseline",
    }
)


class ScanMetadataModel(TypedDict, total=False):
    """Project-level scan-metadata keys (see :data:`SCAN_METADATA_RESERVED_KEYS`).

    Per-language entries live beside these keys under their language name;
    the deferred-scan family moved into them in v5.
    """

    source: Required[str]
    plan_queue_available: bool
    reconstructed_issue_count: int
    last_measurement_scan: str
    measure_only_scans_since_baseline: int


class ScopedPotential(TypedDict, total=False):
    """Last ineligible evidence for one detector (partial/unconfirmed scan)."""

    value: int
    unit: str
    scope: str
    scan: str | None


class PotentialRecord(TypedDict, total=False):
    """Two-slot persisted potential for one detector (schema v6).

    The headline slot is a complete measurement only when ``complete`` is
    ``True`` (a full confirmed scan over project scope); ``value`` then
    counts as measured evidence. ``scoped`` holds the last ineligible
    measurement (narrowed or unconfirmed scan) without letting it replace
    the headline. Legacy integer indexes wrap as incomplete headlines.
    """

    value: int
    unit: str
    scope: str
    scan: str | None
    complete: bool
    scoped: ScopedPotential | None


class LangScanMetadata(TypedDict, total=False):
    """One language's scan ledger inside ``scan_metadata[lang]`` (schema v5)."""

    scan_path: str | None
    last_scan: str | None
    scan_count: int
    deferred_scans_since_boundary: int
    last_deferred_scan: str | None
    scan_profile: str
    declared_detectors: list[str]


class ScoringIntegrity(TypedDict, total=False):
    """Whether the last score computation had to synthesize denominators.

    ``degraded`` is True when at least one detector reported failing findings
    but no denominator (``potential <= 0``), so its pass rate could not be
    computed and a lower-bound denominator was substituted.

    The substituted denominator is a constant lower bound of 1 unit for every
    detector class: check-based, file-based, and loc-weighted file-based. The
    resulting pass rate is a *lower* bound on the true one (pessimistic): a
    detector with counted findings ran at least one check, and a fixed 1 can
    only understate the real checks that ran. It is **not** generally 0% for a
    single finding: the numerator keeps the detector's own weighting, so one
    confidence-weighted finding scores ``1 - w`` (``detection._issue_weight``:
    1.0 for high, 0.7 for medium and for an absent confidence, 0.3 for low) —
    0% for high-confidence, 30% at the default, 70% for low-confidence
    findings. The numerator also keeps its per-file caps
    (``detection._FILE_CAP_*``) and loc weights. Because the denominator stays
    1 while every additional counted finding only increases the weighted
    failure sum, more findings can never raise the pass rate; it floors at 0%
    once weighted failures reach 1 (a per-file-capped numerator can exceed 1).
    This is deliberately pessimistic: the synthesized score can sit far below a
    real measurement.

    Loc-weighted file-based detectors (``DetectorScoringPolicy.use_loc_weight``,
    e.g. ``test_coverage``) still abstain when every counted finding charges
    zero loc weight: a positive denominator over zero failures could only
    fabricate a perfect rate. Otherwise their synthesized denominator is also
    1, while their numerator stays loc-weighted.

    The guarantee that holds in every case is the one that matters: the
    detector can never report a perfect 100 while it has counted findings.

    ``engine._scoring.state_integration._synthesize_denominators`` performs the
    substitution; keep the two descriptions in step.
    """

    degraded: bool
    unscored_detectors: dict[str, int]
    reason: str


class StatePayload(TypedDict, total=False):
    """Pre-normalization state document.

    Parsed JSON may omit any key; ``ensure_state_defaults`` seeds the keys
    ``empty_state`` guarantees before the payload becomes a ``StateModel``.
    """

    version: int
    created: str
    overall_score: float
    objective_score: float
    strict_score: float
    verified_strict_score: float
    stats: StateStats
    work_items: dict[str, WorkItem]
    issues: dict[str, WorkItem]
    dimension_scores: dict[str, DimensionScore]
    tool_hash: str
    tool_version: str
    scan_completeness: dict[str, str]
    potentials: dict[str, dict[str, int | PotentialRecord]]
    codebase_metrics: dict[str, dict[str, Any]]
    scan_coverage: dict[str, ScanCoverageRecord]
    score_confidence: ScoreConfidenceModel
    scoring_integrity: ScoringIntegrity
    score_evidence: dict[str, Any]
    scan_history: list[ScanHistoryEntry]
    lang_capabilities: dict[str, LangCapability]
    zone_distribution: dict[str, int]
    review_cache: ReviewCacheModel
    reminder_history: dict[str, int]
    ignore_integrity: IgnoreIntegrityModel
    config: dict[str, Any]
    lang: str
    subjective_integrity: SubjectiveIntegrity
    subjective_assessments: dict[str, SubjectiveAssessment]
    assessment_import_audit: list[AssessmentImportAuditEntry]
    attestation_log: list[AttestationLogEntry]
    concern_dismissals: dict[str, ConcernDismissal]
    dimension_contexts: dict[str, DimensionContext]
    _plan_start_scores_for_reveal: dict[str, Any]
    scan_metadata: ScanMetadataModel
    plan: PlanModel
    _forward_incompatible: bool


class StateModel(TypedDict, total=False):
    """Post-load state document: keys ``empty_state`` seeds are Required.

    Standalone rather than a ``StatePayload`` subclass for the same reason as
    ``PlanModel``: mypy forbids redeclaring an inherited optional key as
    Required, and models are not structural subtypes of the payload.
    """

    version: Required[int]
    created: Required[str]
    overall_score: Required[float]
    objective_score: Required[float]
    strict_score: Required[float]
    verified_strict_score: Required[float]
    stats: Required[StateStats]
    work_items: Required[dict[str, WorkItem]]
    issues: NotRequired[dict[str, WorkItem]]
    dimension_scores: dict[str, DimensionScore]
    tool_hash: str
    tool_version: str
    scan_completeness: dict[str, str]
    potentials: dict[str, dict[str, int | PotentialRecord]]
    codebase_metrics: dict[str, dict[str, Any]]
    scan_coverage: dict[str, ScanCoverageRecord]
    score_confidence: ScoreConfidenceModel
    scoring_integrity: ScoringIntegrity
    score_evidence: dict[str, Any]
    scan_history: list[ScanHistoryEntry]
    lang_capabilities: dict[str, LangCapability]
    zone_distribution: dict[str, int]
    review_cache: ReviewCacheModel
    reminder_history: dict[str, int]
    ignore_integrity: IgnoreIntegrityModel
    config: dict[str, Any]
    lang: str
    subjective_integrity: Required[SubjectiveIntegrity]
    subjective_assessments: Required[dict[str, SubjectiveAssessment]]
    assessment_import_audit: list[AssessmentImportAuditEntry]
    attestation_log: list[AttestationLogEntry]
    concern_dismissals: dict[str, ConcernDismissal]
    dimension_contexts: dict[str, DimensionContext]
    dimension_coverage: dict[str, DimensionCoverageEntry]
    runner_usage: dict[str, RunnerUsageEntry]
    _plan_start_scores_for_reveal: dict[str, Any]
    scan_metadata: Required[ScanMetadataModel]
    plan: Required[PlanModel]
    _forward_incompatible: bool


class ScanDiff(TypedDict):
    new: int
    auto_resolved: int
    reopened: int
    total_current: int
    suspect_detectors: list[str]
    chronic_reopeners: list[dict]
    skipped_other_lang: int
    resolved_out_of_scope: int
    ignored: int
    ignore_patterns: int
    raw_issues: int
    suppressed_pct: float
    skipped: NotRequired[int]
    skipped_details: NotRequired[list[dict]]
    # Import-outcome extras (holistic import only):
    # quarantined disposition tallies, duplicate-identifier warnings,
    # and per-dimension assessment deltas.
    quarantined: NotRequired[int]
    quarantined_details: NotRequired[list[dict]]
    quarantine_by_dimension: NotRequired[dict[str, list[str]]]
    warnings: NotRequired[list[str]]
    assessment_deltas: NotRequired[dict[str, Any]]


__all__ = [
    "ConcernDismissal",
    "ContextInsight",
    "DimensionContext",
    "DimensionCoverageEntry",
    "RunnerUsageEntry",
    "AssessmentImportAuditEntry",
    "AttestationLogEntry",
    "Issue",
    "WorkItem",
    "TierStats",
    "StateStats",
    "DimensionScore",
    "ScoreConfidenceDetector",
    "ScoreConfidenceModel",
    "ScanHistoryEntry",
    "SubjectiveAssessment",
    "SubjectiveAssessmentJudgment",
    "SubjectiveIntegrity",
    "LangCapability",
    "ReviewCacheModel",
    "IgnoreIntegrityModel",
    "SCAN_METADATA_RESERVED_KEYS",
    "LangScanMetadata",
    "PotentialRecord",
    "ScanMetadataModel",
    "ScopedPotential",
    "ScoringIntegrity",
    "StateModel",
    "StatePayload",
    "ScanDiff",
]
