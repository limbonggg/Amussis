"""Plan document shapes (contracts layer).

Plan read port: the persisted plan document every queue and triage
consumer reads, defined beside the state shapes so readers depend on
the L1 contract leaf instead of the `_plan` schema implementation.
Only the document shapes and plan constants live here; `empty_plan`,
defaults, validation, and the version ladder stay in the
persistence-internal schema module, which re-exports these names for
its own callers. `VALID_SKIP_KINDS` is defined in the skip-policy
module and re-exported by the schema module; it is not part of this
pure-shape leaf.
"""

from __future__ import annotations

from typing import Any, NotRequired, Required, TypedDict

PLAN_VERSION = 8

EPIC_PREFIX = "epic/"
VALID_EPIC_DIRECTIONS = {
    "delete", "merge", "flatten", "enforce",
    "simplify", "decompose", "extract", "inline",
}

class SkipEntry(TypedDict, total=False):
    issue_id: Required[str]
    kind: Required[str]
    reason: str | None
    note: str | None
    attestation: str | None
    created_at: str
    review_after: int | None
    skipped_at_scan: int


class ItemOverride(TypedDict, total=False):
    issue_id: Required[str]
    description: str | None
    note: str | None
    cluster: str | None
    created_at: str
    updated_at: str


class ActionStep(TypedDict, total=False):
    title: Required[str]
    detail: str
    issue_refs: list[str]
    effort: str
    done: bool


class Cluster(TypedDict, total=False):
    name: Required[str]
    description: str | None
    issue_ids: list[str]
    created_at: str
    updated_at: str
    auto: bool
    cluster_key: str
    action: str | None
    action_type: str
    execution_policy: str
    execution_status: str
    user_modified: bool
    optional: bool
    thesis: str
    direction: str
    root_cause: str
    supersedes: list[str]
    dismissed: list[str]
    agent_safe: bool
    dependency_order: int
    depends_on_clusters: list[str]
    action_steps: list[ActionStep]
    priority: int
    source_clusters: list[str]
    status: str
    triage_version: int


class CommitRecord(TypedDict, total=False):
    sha: Required[str]
    branch: str | None
    issue_ids: list[str]
    recorded_at: str
    note: str | None
    cluster_name: str | None


class ExecutionLogEntry(TypedDict, total=False):
    timestamp: Required[str]
    action: Required[str]
    issue_ids: list[str]
    cluster_name: str | None
    actor: str
    note: str | None
    detail: dict[str, Any]


class SupersededEntry(TypedDict, total=False):
    original_id: Required[str]
    original_detector: str
    original_file: str
    original_summary: str
    status: str
    superseded_at: str
    remapped_to: str | None
    candidates: list[str]
    note: str | None
    origin_cluster: str | None


class PlanStartScores(TypedDict, total=False):
    """Frozen score snapshot captured when a plan cycle starts."""

    strict: float
    overall: float
    objective: float
    verified: float
    reset: bool


class IssueDisposition(TypedDict, total=False):
    """Per-issue intent/history accumulated across triage stages.

    Observe writes verdict fields; reflect writes decision fields.
    NOT derived state — ``plan["clusters"]`` and ``plan["skipped"]`` remain
    authoritative for "what is actually true now."
    """

    verdict: str
    verdict_reasoning: str
    files_read: list[str]
    recommendation: str

    decision: str
    target: str
    decision_source: str


class ReflectDisposition(TypedDict, total=False):
    """One issue's disposition as declared by the reflect stage."""

    issue_id: Required[str]
    decision: Required[str]
    target: Required[str]


class ReflectClusterBlueprint(TypedDict, total=False):
    """A cluster definition declared by the reflect stage."""

    name: Required[str]
    description: str
    priority_order: int
    depends_on: list[str]


class TriageStagePayload(TypedDict, total=False):
    """Persisted payload for one triage stage checkpoint."""

    stage: str
    report: str
    cited_ids: list[str]
    timestamp: str
    issue_count: int
    dimension_names: list[str]
    dimension_counts: dict[str, int]
    recurring_dims: list[str]
    confirmed_at: str
    confirmed_text: str
    assessments: list[dict[str, Any]]
    disposition_ledger: list[ReflectDisposition]
    cluster_blueprint: list[ReflectClusterBlueprint]


class StrategistBriefing(TypedDict, total=False):
    """Structured strategist output persisted before the triage stages."""

    computed_at: str
    lookback_scans: int
    focus_dimensions: list[dict[str, Any]]
    avoid_areas: list[dict[str, Any]]
    rework_warnings: list[dict[str, Any]]
    file_churn_hotspots: list[dict[str, Any]]
    stagnant_dimensions: list[str]
    debt_trend: str
    score_trend: str
    momentum_dimensions: list[str]
    executive_summary: str
    observe_guidance: str
    reflect_guidance: str
    organize_guidance: str
    sense_check_guidance: str
    anti_patterns: list[dict[str, Any]]


class LastTriageSnapshot(TypedDict, total=False):
    """Archived triage stage state captured when triage is completed."""

    completed_at: str
    stages: dict[str, TriageStagePayload]
    strategy: str


class EpicTriageMeta(TypedDict, total=False):
    """Metadata persisted for the multi-stage triage flow."""

    triaged_ids: list[str]
    active_triage_issue_ids: list[str]
    protected_review_issue_ids: list[str]
    dismissed_ids: list[str]
    undispositioned_issue_ids: list[str]
    undispositioned_issue_count: int
    issue_snapshot_hash: str
    strategy_summary: str
    trigger: str
    version: int
    last_run: str
    last_completed_at: str
    triage_stages: dict[str, TriageStagePayload]
    stage_snapshot_hash: str
    stage_refresh_required: bool
    last_triage: LastTriageSnapshot
    triage_defer_state: dict[str, Any]
    issue_dispositions: dict[str, IssueDisposition]
    triage_force_visible: bool
    triage_recommended: bool
    workflow_plan_just_resolved: bool
    strategist_briefing: StrategistBriefing


class RefreshState(TypedDict, total=False):
    """Metadata for the post-flight refresh pipeline."""

    lifecycle_phase: str
    postflight_scan_completed_at_scan_count: int
    pending_import_scores: dict[str, Any]
    workflow_plan_just_resolved: bool
    subjective_review_completed_at_scan_count: int
    _subjective_migration_pruned: bool


class PlanPayload(TypedDict, total=False):
    """Pre-normalization plan document.

    Parsed JSON may omit any key; ``ensure_plan_defaults`` seeds the keys
    ``empty_plan`` guarantees before the payload becomes a ``PlanModel``.
    """

    version: int
    created: str
    updated: str
    queue_order: list[str]
    deferred: list[str]
    skipped: dict[str, SkipEntry]
    active_cluster: str | None
    overrides: dict[str, ItemOverride]
    clusters: dict[str, Cluster]
    superseded: dict[str, SupersededEntry]
    promoted_ids: list[str]
    plan_start_scores: PlanStartScores
    previous_plan_start_scores: PlanStartScores
    refresh_state: RefreshState
    execution_log: list[ExecutionLogEntry]
    epic_triage_meta: EpicTriageMeta
    subjective_defer_meta: dict[str, Any]
    commit_log: list[CommitRecord]
    uncommitted_issues: list[str]
    commit_tracking_branch: str | None
    completed_clusters: list[dict[str, Any]]
    _forward_incompatible: int
    scan_count_at_plan_start: int
    scan_gate_skipped: bool
    create_plan_resolved_this_cycle: bool
    epic_triage_meta_corrupt: str


class PlanModel(TypedDict, total=False):
    """Post-load plan document: every key ``empty_plan`` seeds is Required.

    Standalone rather than a ``PlanPayload`` subclass: mypy forbids
    redeclaring an inherited optional key as Required (the base would allow
    ``del`` on it), and TypedDicts with differing requiredness are not
    structural subtypes either.  Payload functions therefore take
    ``PlanPayload | dict[str, Any]`` and post-load callers reach them through
    the ``dict[str, Any]`` arm.
    """

    version: Required[int]
    created: Required[str]
    updated: Required[str]
    queue_order: Required[list[str]]
    deferred: Required[list[str]]
    skipped: Required[dict[str, SkipEntry]]
    active_cluster: Required[str | None]
    overrides: Required[dict[str, ItemOverride]]
    clusters: Required[dict[str, Cluster]]
    superseded: Required[dict[str, SupersededEntry]]
    promoted_ids: Required[list[str]]
    plan_start_scores: Required[PlanStartScores]
    refresh_state: Required[RefreshState]
    execution_log: Required[list[ExecutionLogEntry]]
    epic_triage_meta: Required[EpicTriageMeta]
    commit_log: Required[list[CommitRecord]]
    uncommitted_issues: Required[list[str]]
    commit_tracking_branch: Required[str | None]
    previous_plan_start_scores: PlanStartScores
    subjective_defer_meta: dict[str, Any]
    completed_clusters: list[dict[str, Any]]
    _forward_incompatible: int
    scan_count_at_plan_start: int
    scan_gate_skipped: bool
    create_plan_resolved_this_cycle: bool
    epic_triage_meta_corrupt: str


__all__ = [
    "ActionStep",
    "EPIC_PREFIX",
    "EpicTriageMeta",
    "IssueDisposition",
    "ExecutionLogEntry",
    "PLAN_VERSION",
    "Cluster",
    "CommitRecord",
    "ItemOverride",
    "LastTriageSnapshot",
    "PlanModel",
    "PlanPayload",
    "PlanStartScores",
    "RefreshState",
    "SkipEntry",
    "StrategistBriefing",
    "SupersededEntry",
    "TriageStagePayload",
    "VALID_EPIC_DIRECTIONS",
]
