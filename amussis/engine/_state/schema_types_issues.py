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
    # Known detail shapes per detector/work item (non-exhaustive, for reference):
    #
    # structural:      {loc, complexity_score?, complexity_signals?: list[str],
    #                   name? (god class), ...god_class_metrics}
    # smells:          {smell_id, severity, count, lines: list[int]}
    # dupes:           {fn_a: dict, fn_b: dict, similarity, kind, cluster_size,
    #                   cluster: list}
    # coupling:        {target, tool?, direction, sole_tool?, importer_count?,
    #                   loc?, source_tool?, target_tool?}
    # single_use:      {loc, sole_importer}
    # orphaned:        {loc}
    # facade:          {loc, importers, imports_from: list[str], kind}
    # review:          {holistic?: bool, dimension?, related_files?: list[str],
    #                   suggestion?, evidence?: list[str], investigation?,
    #                   merged_at?}
    # review_coverage: {reason, loc?, age_days?, old_files?, new_files?}
    # security:        {kind, severity, line, content, remediation}
    # test_coverage:   {kind, loc?, importer_count?, loc_weight?,
    #                   test_file?, test_functions?, assertions?, mocks?,
    #                   snapshots?}
    # props:           {passthrough entry fields minus "file"}
    # subjective_assessment (synthetic): {dimension_name, dimension, failing,
    #                   strict_score, open_review_issues?}
    # workflow (synthetic): {stage?, strict?, plan_start_strict?, delta?,
    #                   total_review_issues?, explanation?}
    detail: dict[str, Any]
    status: Status
    note: str | None
    first_seen: str
    last_seen: str
    resolved_at: str | None
    # Why a resolved issue resolved. For `auto_resolved`, when the tool
    # established it directly: "file_deleted", "zone_policy" or "excluded" (the
    # three members of
    # ``_scoring.policy.core.VERIFIED_RESOLUTION_KINDS``, which is what exempts a
    # record from strict).  A file dropped by a scan-time-only exclusion is
    # stamped "scan_excluded" instead: the merge still establishes the scope
    # fact, but nothing attested the finding's resolution, so strict keeps
    # charging it.  That stamp is not final: a later merge promotes a stranded
    # record to "excluded" once the operator attests a pattern covering its
    # file.  Absent or None means the finding merely stopped appearing,
    # which strict still counts.
    #
    # For a finding a person resolved by hand (`fixed`/`false_positive`) the
    # field records what the scan observed about that disposition:
    # "scan_corroborated" when a confirmed detector covered the file and did
    # not re-report the finding (paired with
    # ``resolution_attestation.scan_verified``), "scan_out_of_scope" when a
    # narrowed scan never looked at the file. Only the first is evidence:
    # `verified_strict` charges the disposition until it gets that kind.
    resolution_kind: NotRequired[str | None]
    reopen_count: int
    suppressed: NotRequired[bool]
    suppressed_at: NotRequired[str | None]
    suppression_pattern: NotRequired[str | None]
    resolution_attestation: NotRequired[dict[str, str | bool | None]]
    lang: NotRequired[str]
    zone: NotRequired[str]


# Legacy type alias retained while the codebase finishes moving to
# work-item-first naming.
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
    # The machine-readable counterpart to ``carried_forward``: a stable token
    # (``"carried_forward"``) that a reader can compare against instead of
    # trusting a boolean's truthiness. Both are written together by
    # ``engine._scoring.state_integration._carried_forward_dimension`` and
    # neither is present on a dimension this scan measured.
    status: str
    detectors: dict[str, Any]
    # The strict channel's own count/payload: strict failures count wontfix and
    # auto_resolved findings that ``failing``/``detectors`` do not, so the two
    # cannot be derived from each other.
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
