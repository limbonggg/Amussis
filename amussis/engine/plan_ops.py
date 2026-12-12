"""Focused public plan API for plan mutation operations."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from amussis.engine.contracts.plan_annotations import (
    annotation_counts,
    get_issue_description,
    get_issue_note,
    get_issue_override,
)
from amussis.engine._plan.operations.cluster import (
    add_to_cluster,
    clusters_holding,
    create_cluster,
    delete_cluster,
    merge_clusters,
    move_cluster,
    remove_from_cluster,
    sync_manual_cluster_statuses,
)
from amussis.engine._plan.operations.lifecycle import (
    clear_focus,
    purge_ids,
    reset_plan,
    set_focus,
)
from amussis.engine._plan.operations.meta import (
    annotate_issue,
    append_log_entry,
    describe_issue,
)
from amussis.engine._plan.operations.queue import move_items, remove_queue_entries
from amussis.engine._plan.operations.skip import (
    backlog_items,
    resurface_stale_skips,
    skip_items,
    unskip_items,
)
from amussis.engine._plan.refresh_lifecycle import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    carry_forward_subjective_review,
    current_lifecycle_phase,
    has_live_triaged_execution_board,
    invalidate_postflight_scan,
    mark_postflight_scan_completed,
    mark_subjective_review_completed,
)
from amussis.engine._plan.skip_policy import (
    SKIP_KIND_LABELS,
    SKIP_KIND_SECTION_LABELS,
    USER_SKIP_KINDS,
    skip_kind_from_flags,
    skip_kind_requires_attestation,
    skip_kind_requires_note,
    skip_kind_state_status,
)
from amussis.engine._plan.step_completion import auto_complete_steps
from amussis.engine._plan.step_parser import (
    format_steps,
    normalize_step,
    parse_steps_file,
    step_summary,
)


if TYPE_CHECKING:
    from amussis.engine._plan.promoted_ids import add_promoted_ids
    from amussis.engine._plan.scan_issue_reconcile import (
        active_false_positive_skip_ids,
        reconcile_plan_after_scan,
    )
    from amussis.engine._plan.sync.pipeline import (
        ReconcileResult,
        live_planned_queue_empty,
        reconcile_plan,
    )
    from amussis.engine._plan.sync.post_scan import (
        PostScanOutcome,
        apply_plan_reconciliation,
        collect_known_issue_ids,
        plan_has_user_content,
        plan_path_for_state_path,
        reconcile_plan_post_scan,
        reset_cycle_for_force_rescan,
    )
    from amussis.engine._plan.sync.review_import import (
        ReviewImportSyncResult,
        sync_plan_after_review_import,
    )
    from amussis.engine._plan.sync.triage import compute_new_issue_ids
    from amussis.engine._plan.sync.workflow import (
        clear_create_plan_sentinel,
        clear_score_communicated_sentinel,
    )
    from amussis.engine._plan.sync.workflow_gates import (
        import_scores_meta_matches,
        pending_import_scores_meta,
        sync_import_scores_needed,
    )
    from amussis.engine._plan.workflow_resolution import (
        WORKFLOW_GATE_IDS,
        _refuse_retired_subjective_ids,
        blocked_triage_stages,
        ensure_triage_queue,
        expand_synthetic_patterns,
        finalize_workflow_resolution,
        missing_triage_stages,
        required_triage_stages,
        resolvable_synthetic_ids,
        scan_gate_status,
        split_synthetic_patterns,
        triage_gate_stage_order,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "active_false_positive_skip_ids": (
        "amussis.engine._plan.scan_issue_reconcile",
        "active_false_positive_skip_ids",
    ),
    "reconcile_plan_after_scan": (
        "amussis.engine._plan.scan_issue_reconcile",
        "reconcile_plan_after_scan",
    ),
    "ReconcileResult": ("amussis.engine._plan.sync.pipeline", "ReconcileResult"),
    "live_planned_queue_empty": (
        "amussis.engine._plan.sync.pipeline",
        "live_planned_queue_empty",
    ),
    "reconcile_plan": ("amussis.engine._plan.sync.pipeline", "reconcile_plan"),
    "clear_create_plan_sentinel": (
        "amussis.engine._plan.sync.workflow",
        "clear_create_plan_sentinel",
    ),
    "clear_score_communicated_sentinel": (
        "amussis.engine._plan.sync.workflow",
        "clear_score_communicated_sentinel",
    ),
    "ReviewImportSyncResult": (
        "amussis.engine._plan.sync.review_import",
        "ReviewImportSyncResult",
    ),
    "sync_plan_after_review_import": (
        "amussis.engine._plan.sync.review_import",
        "sync_plan_after_review_import",
    ),
    "compute_new_issue_ids": (
        "amussis.engine._plan.sync.triage",
        "compute_new_issue_ids",
    ),
    "import_scores_meta_matches": (
        "amussis.engine._plan.sync.workflow_gates",
        "import_scores_meta_matches",
    ),
    "pending_import_scores_meta": (
        "amussis.engine._plan.sync.workflow_gates",
        "pending_import_scores_meta",
    ),
    "sync_import_scores_needed": (
        "amussis.engine._plan.sync.workflow_gates",
        "sync_import_scores_needed",
    ),
    "add_promoted_ids": (
        "amussis.engine._plan.promoted_ids",
        "add_promoted_ids",
    ),
    "WORKFLOW_GATE_IDS": (
        "amussis.engine._plan.workflow_resolution",
        "WORKFLOW_GATE_IDS",
    ),
    "_refuse_retired_subjective_ids": (
        "amussis.engine._plan.workflow_resolution",
        "_refuse_retired_subjective_ids",
    ),
    "blocked_triage_stages": (
        "amussis.engine._plan.workflow_resolution",
        "blocked_triage_stages",
    ),
    "ensure_triage_queue": (
        "amussis.engine._plan.workflow_resolution",
        "ensure_triage_queue",
    ),
    "expand_synthetic_patterns": (
        "amussis.engine._plan.workflow_resolution",
        "expand_synthetic_patterns",
    ),
    "finalize_workflow_resolution": (
        "amussis.engine._plan.workflow_resolution",
        "finalize_workflow_resolution",
    ),
    "missing_triage_stages": (
        "amussis.engine._plan.workflow_resolution",
        "missing_triage_stages",
    ),
    "required_triage_stages": (
        "amussis.engine._plan.workflow_resolution",
        "required_triage_stages",
    ),
    "resolvable_synthetic_ids": (
        "amussis.engine._plan.workflow_resolution",
        "resolvable_synthetic_ids",
    ),
    "scan_gate_status": (
        "amussis.engine._plan.workflow_resolution",
        "scan_gate_status",
    ),
    "split_synthetic_patterns": (
        "amussis.engine._plan.workflow_resolution",
        "split_synthetic_patterns",
    ),
    "triage_gate_stage_order": (
        "amussis.engine._plan.workflow_resolution",
        "triage_gate_stage_order",
    ),
    "PostScanOutcome": (
        "amussis.engine._plan.sync.post_scan",
        "PostScanOutcome",
    ),
    "apply_plan_reconciliation": (
        "amussis.engine._plan.sync.post_scan",
        "apply_plan_reconciliation",
    ),
    "collect_known_issue_ids": (
        "amussis.engine._plan.sync.post_scan",
        "collect_known_issue_ids",
    ),
    "plan_has_user_content": (
        "amussis.engine._plan.sync.post_scan",
        "plan_has_user_content",
    ),
    "plan_path_for_state_path": (
        "amussis.engine._plan.sync.post_scan",
        "plan_path_for_state_path",
    ),
    "reconcile_plan_post_scan": (
        "amussis.engine._plan.sync.post_scan",
        "reconcile_plan_post_scan",
    ),
    "reset_cycle_for_force_rescan": (
        "amussis.engine._plan.sync.post_scan",
        "reset_cycle_for_force_rescan",
    ),
}


def __getattr__(name: str) -> object:
    """Lazily re-export plan-sync names that must not load eagerly (PEP 562).

    ``_plan.sync.pipeline`` reaches ``triage.plan_state_access`` ->
    ``plan_triage`` -> ``triage.stage_queue`` -> this module, so an eager
    re-export here closes a loop while this facade is only partially
    initialized.  Deferring to first access keeps every module in the chain
    fully initialized by the time the name is bound.  Same pattern as
    ``intelligence/review/__init__.py``.
    """
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    return getattr(import_module(module_name), attr)


def refresh_generated_description(description: str, count: int) -> str:
    """Refresh the leading count in an engine-generated cluster description.

    Review-import sync and the post-import command path both rewrite the same
    templates after membership changes; routing both through this facade keeps
    the template list in one module. Imported lazily so the facade's import
    cost does not pull the full sync stack.
    """
    from amussis.engine._plan.sync.review_import import (
        refresh_generated_description as _refresh,
    )

    return _refresh(description, count)


__all__ = [
    "LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT",
    "ReconcileResult",
    "ReviewImportSyncResult",
    "SKIP_KIND_LABELS",
    "SKIP_KIND_SECTION_LABELS",
    "USER_SKIP_KINDS",
    "active_false_positive_skip_ids",
    "add_promoted_ids",
    "add_to_cluster",
    "annotate_issue",
    "annotation_counts",
    "append_log_entry",
    "auto_complete_steps",
    "backlog_items",
    "carry_forward_subjective_review",
    "clear_create_plan_sentinel",
    "clear_focus",
    "clear_score_communicated_sentinel",
    "compute_new_issue_ids",
    "clusters_holding",
    "create_cluster",
    "current_lifecycle_phase",
    "delete_cluster",
    "describe_issue",
    "format_steps",
    "get_issue_description",
    "get_issue_note",
    "get_issue_override",
    "has_live_triaged_execution_board",
    "import_scores_meta_matches",
    "invalidate_postflight_scan",
    "live_planned_queue_empty",
    "mark_postflight_scan_completed",
    "mark_subjective_review_completed",
    "merge_clusters",
    "move_cluster",
    "move_items",
    "normalize_step",
    "parse_steps_file",
    "pending_import_scores_meta",
    "purge_ids",
    "reconcile_plan",
    "reconcile_plan_after_scan",
    "refresh_generated_description",
    "remove_from_cluster",
    "remove_queue_entries",
    "reset_plan",
    "resurface_stale_skips",
    "set_focus",
    "skip_items",
    "skip_kind_from_flags",
    "skip_kind_requires_attestation",
    "skip_kind_requires_note",
    "skip_kind_state_status",
    "step_summary",
    "sync_import_scores_needed",
    "sync_manual_cluster_statuses",
    "sync_plan_after_review_import",
    "unskip_items",
    "WORKFLOW_GATE_IDS",
    "_refuse_retired_subjective_ids",
    "blocked_triage_stages",
    "ensure_triage_queue",
    "expand_synthetic_patterns",
    "finalize_workflow_resolution",
    "missing_triage_stages",
    "required_triage_stages",
    "resolvable_synthetic_ids",
    "scan_gate_status",
    "split_synthetic_patterns",
    "triage_gate_stage_order",
    "PostScanOutcome",
    "apply_plan_reconciliation",
    "collect_known_issue_ids",
    "plan_has_user_content",
    "plan_path_for_state_path",
    "reconcile_plan_post_scan",
    "reset_cycle_for_force_rescan",
]
