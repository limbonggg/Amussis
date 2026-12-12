"""Public door for the state operations commands need.

Filtering, merging, noise budgets, progression events, recovery and scan-scope
helpers live here, so callers never reach into ``amussis.engine._state``
directly.  Schema and persistence belong to ``amussis.state_io``; score reads
belong to ``amussis.state_score_snapshot``.  The public surface is the 49 names
in ``__all__``; ``work_items_of`` and ``recompute_stats`` stay importable only
for the engine's single ``_plan`` state adapter.
"""

from __future__ import annotations

from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.filtering import (
    is_ignored,
    issue_in_scan_scope,
    issue_suppression_fingerprint,
    matched_ignore_pattern,
    open_scope_breakdown,
    path_scoped_issues,
    remove_ignored_issues,
)
from amussis.engine.contracts.issues import (
    counts_toward_objective_backlog,
    ensure_work_item_semantics,
    is_assessment_request,
    is_defect_work_item,
    is_review_defect_work_item,
    is_review_work_item,
    is_synthetic_id,
)
from amussis.engine._state.merge import (
    MergeScanOptions,
    find_suspect_detectors,
    merge_scan,
    upsert_issues,
)
from amussis.engine._state.merge_history import refresh_scan_history_scores
from amussis.state_scoring import recompute_stats as recompute_stats
from amussis.state_io import work_items_of as work_items_of
from amussis.engine._state.noise import (
    DEFAULT_ISSUE_NOISE_BUDGET,
    DEFAULT_ISSUE_NOISE_GLOBAL_BUDGET,
    apply_issue_noise_budget,
    resolve_issue_noise_budget,
    resolve_issue_noise_global_budget,
    resolve_issue_noise_settings,
)
from amussis.engine._state.progression import (
    append_progression_event,
    build_command_attempt_event,
    build_plan_checkpoint_event,
    build_postflight_scan_event,
    build_review_complete_event,
    build_scan_complete_event,
    build_scan_preflight_event,
    build_triage_complete_event,
    execution_log_ids_since,
    extract_review_payload_detail,
    last_plan_checkpoint_timestamp,
    load_progression,
    maybe_append_entered_planning,
    maybe_append_execution_drain,
    progression_path,
    record_command_attempt,
)
from amussis.engine._state.progression_measure import build_measure_only_scan_event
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
from amussis.engine._state.scope import objective_backlog_count, scan_path_of

__all__ = [
    "DEFAULT_ISSUE_NOISE_BUDGET",
    "DEFAULT_ISSUE_NOISE_GLOBAL_BUDGET",
    "MergeScanOptions",
    "append_progression_event",
    "apply_issue_noise_budget",
    "build_command_attempt_event",
    "build_measure_only_scan_event",
    "build_plan_checkpoint_event",
    "build_postflight_scan_event",
    "build_review_complete_event",
    "build_scan_complete_event",
    "build_scan_preflight_event",
    "build_triage_complete_event",
    "coerce_assessment_score",
    "counts_toward_objective_backlog",
    "ensure_work_item_semantics",
    "execution_log_ids_since",
    "extract_review_payload_detail",
    "find_suspect_detectors",
    "has_saved_plan_without_scan",
    "is_assessment_request",
    "is_defect_work_item",
    "is_ignored",
    "is_review_defect_work_item",
    "is_review_work_item",
    "is_synthetic_id",
    "issue_in_scan_scope",
    "issue_suppression_fingerprint",
    "last_plan_checkpoint_timestamp",
    "load_progression",
    "make_issue",
    "match_issues",
    "matched_ignore_pattern",
    "maybe_append_entered_planning",
    "maybe_append_execution_drain",
    "merge_scan",
    "objective_backlog_count",
    "open_scope_breakdown",
    "path_scoped_issues",
    "progression_path",
    "record_command_attempt",
    "reconcile_saved_plan_skips",
    "reconstruct_state_from_saved_plan",
    "refresh_scan_history_scores",
    "remove_ignored_issues",
    "resolve_issue_noise_budget",
    "resolve_issue_noise_global_budget",
    "resolve_issue_noise_settings",
    "resolve_issue_ids",
    "resolve_issues",
    "scan_path_of",
    "upsert_issues",
]
