"""Compatibility facade for legacy `amussis.state` imports.

New code should prefer narrower modules such as `amussis.state_io` and
`amussis.state_score_snapshot`, but this module preserves the historical
surface for callers that still import the old umbrella API.  It is also the
public door for the state operations commands need — filtering, merging,
noise budgets, progression events, recovery and scan-scope helpers — so
callers never reach into `amussis.engine._state` directly.
"""

from amussis.engine._state.filtering import (
    is_ignored,
    issue_in_scan_scope,
    issue_suppression_fingerprint,
    make_issue,
    matched_ignore_pattern,
    open_scope_breakdown,
    path_scoped_issues,
    remove_ignored_issues,
)
from amussis.engine._state.issue_semantics import (
    is_assessment_request,
    is_review_finding,
    is_synthetic_id,
    is_triage_finding,
)
from amussis.engine._state.merge import (
    MergeScanOptions,
    find_suspect_detectors,
    merge_scan,
    upsert_issues,
)
from amussis.engine._state.merge_history import refresh_scan_history_scores
from amussis.engine._state.noise import (
    DEFAULT_ISSUE_NOISE_BUDGET,
    DEFAULT_ISSUE_NOISE_GLOBAL_BUDGET,
    apply_issue_noise_budget,
    resolve_issue_noise_budget,
    resolve_issue_noise_global_budget,
    resolve_issue_noise_settings,
)
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    save_state,
)
from amussis.engine._state.progression import (
    append_progression_event,
    build_plan_checkpoint_event,
    build_postflight_scan_event,
    build_scan_complete_event,
    execution_log_ids_since,
    last_plan_checkpoint_timestamp,
    load_progression,
    maybe_append_entered_planning,
)
from amussis.engine._state.recovery import (
    has_saved_plan_without_scan,
    reconcile_saved_plan_skips,
    reconstruct_state_from_saved_plan,
)
from amussis.engine._state.resolution import (
    coerce_assessment_score,
    match_issues,
    resolve_issue_ids,
    resolve_issues,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    ConcernDismissal,
    DimensionScore,
    Issue,
    ScanMetadataModel,
    StateModel,
    StateStats,
    SubjectiveAssessment,
    SubjectiveIntegrity,
    empty_state,
    ensure_state_defaults,
    get_state_dir,
    get_state_file,
    json_default,
    migrate_state_keys,
    scan_inventory_available,
    scan_metadata,
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
    utc_now,
    validate_state_invariants,
)
from amussis.engine._state.schema_scores import (
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine._state.scope import objective_backlog_count, scan_path_of
from amussis.state_score_snapshot import (
    ScoreSnapshot,
    score_snapshot,
    suppression_metrics,
)

__all__ = [
    "ConcernDismissal",
    "CURRENT_VERSION",
    "DEFAULT_ISSUE_NOISE_BUDGET",
    "DEFAULT_ISSUE_NOISE_GLOBAL_BUDGET",
    "DimensionScore",
    "Issue",
    "MergeScanOptions",
    "ScanMetadataModel",
    "ScoreSnapshot",
    "StateModel",
    "StateStats",
    "SubjectiveAssessment",
    "SubjectiveIntegrity",
    "append_progression_event",
    "apply_issue_noise_budget",
    "build_plan_checkpoint_event",
    "build_postflight_scan_event",
    "build_scan_complete_event",
    "coerce_assessment_score",
    "empty_state",
    "ensure_state_defaults",
    "execution_log_ids_since",
    "find_suspect_detectors",
    "get_objective_score",
    "get_overall_score",
    "get_state_dir",
    "get_state_file",
    "get_strict_score",
    "get_verified_strict_score",
    "has_saved_plan_without_scan",
    "is_assessment_request",
    "is_ignored",
    "is_review_finding",
    "is_synthetic_id",
    "is_triage_finding",
    "issue_in_scan_scope",
    "issue_suppression_fingerprint",
    "json_default",
    "last_plan_checkpoint_timestamp",
    "load_progression",
    "load_state",
    "make_issue",
    "match_issues",
    "matched_ignore_pattern",
    "maybe_append_entered_planning",
    "merge_scan",
    "migrate_state_keys",
    "mutate_state",
    "objective_backlog_count",
    "open_scope_breakdown",
    "path_scoped_issues",
    "reconcile_saved_plan_skips",
    "reconstruct_state_from_saved_plan",
    "refresh_scan_history_scores",
    "remove_ignored_issues",
    "resolve_issue_noise_budget",
    "resolve_issue_noise_global_budget",
    "resolve_issue_noise_settings",
    "resolve_issue_ids",
    "resolve_issues",
    "save_state",
    "scan_inventory_available",
    "scan_metadata",
    "scan_metrics_available",
    "scan_path_of",
    "scan_reconstructed_issue_count",
    "scan_source",
    "score_snapshot",
    "suppression_metrics",
    "upsert_issues",
    "utc_now",
    "validate_state_invariants",
]
