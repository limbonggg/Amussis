"""Focused public plan API for triage orchestration surfaces."""

from __future__ import annotations

from importlib import import_module

from amussis.base.coercions import coerce_mapping
from amussis.engine._plan.schema.constants import (
    TRIAGE_IDS,
    TRIAGE_PREFIX,
    TRIAGE_STAGE_IDS,
    TRIAGE_STAGE_NAMES,
    TRIAGE_PRE_COMMIT_STAGE_NAMES,
    TRIAGE_STAGE_ORDER,
    TRIAGE_STAGE_SPECS,
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._plan.triage.core import (
    TriageInput,
    build_triage_prompt,
    collect_triage_input,
    detect_recurring_patterns,
    extract_issue_citations,
)
from amussis.engine._plan.triage.playbook import (
    StagePrerequisite,
    StageReadiness,
    TriageProgress,
    TRIAGE_CMD_CLUSTER_ADD,
    TRIAGE_CMD_CLUSTER_CREATE,
    TRIAGE_CMD_CLUSTER_ENRICH,
    TRIAGE_CMD_CLUSTER_ENRICH_COMPACT,
    TRIAGE_CMD_CLUSTER_STEPS,
    TRIAGE_CMD_COMPLETE,
    TRIAGE_CMD_COMPLETE_VERBOSE,
    TRIAGE_CMD_CONFIRM_EXISTING,
    TRIAGE_CMD_ENRICH,
    TRIAGE_CMD_OBSERVE,
    TRIAGE_CMD_ORGANIZE,
    TRIAGE_CMD_REFLECT,
    TRIAGE_CMD_SENSE_CHECK,
    TRIAGE_CMD_STRATEGIZE,
    TRIAGE_STAGE_DEPENDENCIES,
    TRIAGE_STAGE_LABELS,
    TRIAGE_STAGE_PREREQUISITES,
    compute_triage_progress,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)
from amussis.engine._plan.triage.snapshot import (
    TriageScopeCorrupt,
    TriageSnapshot,
    active_triage_issue_ids,
    build_triage_snapshot,
    dispositioned_skip_ids,
    coverage_open_ids,
    find_cluster_for,
    live_active_triage_issue_ids,
    manual_clusters_with_issues,
    plan_review_ids,
    triage_coverage,
    undispositioned_triage_issue_ids,
)
from amussis.engine._plan.sync.triage_start_policy import (
    TriageStartDecision,
    decide_triage_start,
)
from amussis.engine._plan.triage.protection import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
    REVIEW_PROTECTION_PREFIXES,
    ProtectedIdsCorrupt,
    clear_protected_triage_artifacts,
    protected_review_issue_ids,
    protection_refusal_detail,
    protection_state,
    require_protected_review_issue_ids,
)
from amussis.engine._plan.triage.validation.enrich_checks import (
    cluster_file_overlaps,
    clusters_with_directory_scatter,
    clusters_with_high_step_ratio,
    steps_missing_issue_refs,
    steps_referencing_skipped_issues,
    steps_with_bad_paths,
    steps_with_vague_detail,
    steps_without_effort,
    strip_line_suffix,
    underspecified_steps,
)
from amussis.engine._plan.sync.context import has_objective_backlog, is_mid_cycle
from amussis.engine._plan.sync.dimensions import (
    current_stale_ids,
    current_under_target_ids,
    current_unscored_ids,
)
from amussis.engine.plan_state import PlanModel, ensure_plan_defaults


_LAZY_EXPORT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("amussis.engine._plan.triage.observe_batches", ("observe_dimension_breakdown",)),
    (
        "amussis.engine._plan.triage.plan_state_access",
        ("ensure_execution_log", "ensure_triage_meta", "require_readable_protection"),
    ),
    (
        "amussis.engine._plan.policy.stale",
        ("open_review_ids",),
    ),
    (
        "amussis.engine._plan.triage.coverage",
        (
            "clear_active_triage_issue_tracking",
            "has_open_review_issues",
            "open_review_ids_from_state",
            "sync_undispositioned_triage_meta",
            "triage_open_review_ids_from_state",
        ),
    ),
    (
        "amussis.engine._plan.triage.lifecycle",
        ("ensure_active_triage_issue_ids",),
    ),
    (
        "amussis.engine._plan.policy.subjective",
        ("SubjectiveVisibility", "compute_subjective_visibility"),
    ),
    (
        "amussis.engine._plan.triage.strategist_data",
        ("StrategistInput", "collect_strategist_input"),
    ),
    (
        "amussis.engine._plan.triage.stage_queue",
        (
            "STAGE_ORDER",
            "cascade_clear_dispositions",
            "cascade_clear_later_confirmations",
            "has_triage_in_queue",
            "inject_triage_stages",
            "purge_triage_stage",
        ),
    ),
    (
        "amussis.engine._plan.triage.stages.evidence_parsing",
        (
            "EvidenceFailure",
            "ObserveAssessment",
            "ObserveEvidence",
            "format_evidence_failures",
            "format_evidence_failures_for_display",
            "parse_cluster_verdicts",
            "parse_observe_evidence",
            "resolve_short_hash_to_full_id",
            "validate_observe_evidence",
            "validate_reflect_skip_evidence",
            "validate_report_has_file_paths",
            "validate_report_references_clusters",
        ),
    ),
    (
        "amussis.engine._plan.triage.stages.helpers",
        (
            "active_triage_issue_scope",
            "scoped_manual_clusters_with_issues",
            "triage_scoped_plan",
            "unclustered_review_issues",
            "unenriched_clusters",
            "value_check_targets",
        ),
    ),
    (
        "amussis.engine._plan.triage.stages.records",
        (
            "TriageStages",
            "record_confirm_existing_completion",
            "record_enrich_stage",
            "record_observe_stage",
            "record_organize_stage",
            "record_sense_check_stage",
            "record_strategize_stage",
            "resolve_reusable_report",
        ),
    ),
    (
        "amussis.engine._plan.triage.validation.backlog_decisions",
        ("BacklogDecision", "parse_backlog_decisions", "validate_backlog_decisions"),
    ),
    (
        "amussis.engine._plan.triage.validation.completion_decisions",
        (
            "AutoConfirmStageRequest",
            "CompletionReadiness",
            "auto_confirm_enrich_for_complete",
            "auto_confirm_stage_for_complete",
            "completion_clusters_valid",
            "completion_strategy_valid",
            "confirm_existing_stages_valid",
            "confirm_note_valid",
            "confirm_strategy_valid",
            "confirmed_text_or_error",
            "evaluate_completion_readiness",
            "find_all_trivial_clusters",
            "first_missing_recorded_stage",
            "manual_cluster_names",
            "note_cites_new_issues_or_error",
            "require_enrich_stage_for_complete",
            "require_organize_stage_for_complete",
            "require_prior_strategy_for_confirm",
            "require_sense_check_stage_for_complete",
            "required_completion_stages_valid",
            "resolve_completion_strategy",
            "resolve_confirm_existing_strategy",
            "resolve_strategy_input",
            "strategy_valid_or_error",
            "validate_cluster_dependency_cycles",
        ),
    ),
    (
        "amussis.engine._plan.triage.validation.decision_messages",
        ("DecisionMessage",),
    ),
    (
        "amussis.engine._plan.triage.validation.enrich_quality",
        ("EnrichQualityIssue", "EnrichQualityReport", "evaluate_enrich_quality"),
    ),
    (
        "amussis.engine._plan.triage.validation.organize_policy",
        (
            "UnknownDispositionDecision",
            "validate_backlog_promotions_executed",
            "validate_organize_against_dispositions",
            "validate_organize_against_reflect_ledger",
        ),
    ),
    (
        "amussis.engine._plan.triage.validation.reflect_accounting",
        (
            "ReflectDisposition",
            "display_reflect_issue_tokens",
            "observe_auto_skipped_ids",
            "parse_reflect_dispositions",
            "reflect_accounting_ids",
            "required_reflect_issue_tokens",
            "validate_reflect_accounting",
        ),
    ),
    (
        "amussis.engine._plan.triage.validation.stage_decisions",
        ("require_prerequisite",),
    ),
)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    name: (module, name)
    for module, names in _LAZY_EXPORT_GROUPS
    for name in names
}


def __getattr__(name: str) -> object:
    """Lazily re-export triage names that must not load eagerly (PEP 562).

    ``_plan.plan_state_access`` and friends import this facade for their
    own shared primitives, so eager imports here would
    close a loop while the facade is only partially initialized.  Deferring to
    first access keeps every module in the chain fully initialized by the time
    the name is bound.  Same pattern as ``plan_ops``.

    The lookup deliberately does NOT cache: monkeypatch seams in this
    repository target the engine module that owns the function, and a cached
    re-export would freeze the pre-patch object — a function-local
    ``from ... import`` used to re-resolve through the private module at call
    time, and routing through this facade must preserve exactly that.
    """
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    return getattr(import_module(module_name), attr)


def _stale_pending_banner_applies(
    plan: PlanModel, resolved_state: dict, snapshot: TriageSnapshot
) -> bool:
    return bool(
        resolved_state
        and snapshot.is_triage_stale
        and is_mid_cycle(plan)
        and has_objective_backlog(resolved_state, None)
    )


def _undispositioned_recovery(
    undispositioned: int, snapshot: TriageSnapshot
) -> bool:
    return bool(
        undispositioned and (snapshot.triage_has_run or snapshot.cycle_active)
    )


def _triage_recommended(snapshot: TriageSnapshot, meta: dict) -> bool:
    return snapshot.is_triage_stale or bool(meta.get("triage_recommended"))


def _banner_without_queued_triage(
    plan: PlanModel,
    resolved_state: dict,
    resolved_snapshot: TriageSnapshot,
    meta: dict,
    run_hint: str,
) -> str:
    if _stale_pending_banner_applies(plan, resolved_state, resolved_snapshot):
        return (
            "TRIAGE PENDING — review issues changed since last triage and will "
            "activate after objective work is complete."
        )
    undispositioned = len(resolved_snapshot.undispositioned_ids)
    # RECOVERY means a started triage left items undispositioned. On a first
    # cycle the coverage fallback makes every open item look undispositioned,
    # but nothing has started — that is the stale/RECOMMENDED case below.
    if _undispositioned_recovery(undispositioned, resolved_snapshot):
        return (
            "TRIAGE RECOVERY NEEDED — "
            f"{undispositioned} review work item(s) still need cluster/skip dispositions. "
            f"{run_hint}"
        )
    if _triage_recommended(resolved_snapshot, meta):
        return (
            "TRIAGE RECOMMENDED — review work items changed since last triage. "
            f"{run_hint}"
        )
    return ""


def _banner_with_queued_triage(
    resolved_state: dict,
    resolved_snapshot: TriageSnapshot,
    run_hint: str,
) -> str:
    if resolved_state and has_objective_backlog(resolved_state, None):
        undispositioned = len(resolved_snapshot.undispositioned_ids)
        if undispositioned:
            return (
                "TRIAGE PENDING — "
                f"{undispositioned} review work item(s) still need cluster/skip dispositions after current work. "
                f"{run_hint}"
            )
        return (
            "TRIAGE PENDING — queued and will activate after objective work "
            "is complete."
        )
    progress = resolved_snapshot.progress
    if progress.completed_count:
        total_stages = len(TRIAGE_STAGE_LABELS)
        return (
            f"TRIAGE MODE ({progress.completed_count}/{total_stages} stages recorded) — "
            f"complete all stages to exit. {run_hint}"
        )
    return (
        "TRIAGE MODE — review work items need analysis before fixing. "
        f"{run_hint}"
    )


def triage_phase_banner(
    plan: PlanModel,
    state: dict | None = None,
    *,
    snapshot: TriageSnapshot | None = None,
) -> str:
    """Return a banner string describing triage status."""
    ensure_plan_defaults(plan)
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    run_hint = (
        "Run: amussis plan triage --stage-prompt strategize "
        "(staged manual workflow)"
    )
    resolved_state = state or {}
    resolved_snapshot = snapshot or build_triage_snapshot(plan, resolved_state)

    if not resolved_snapshot.has_triage_in_queue:
        return _banner_without_queued_triage(
            plan, resolved_state, resolved_snapshot, meta, run_hint
        )
    return _banner_with_queued_triage(resolved_state, resolved_snapshot, run_hint)

__all__ = [
    "TRIAGE_CMD_CLUSTER_ADD",
    "TRIAGE_CMD_CLUSTER_CREATE",
    "TRIAGE_CMD_CLUSTER_ENRICH",
    "TRIAGE_CMD_CLUSTER_ENRICH_COMPACT",
    "TRIAGE_CMD_CLUSTER_STEPS",
    "TRIAGE_CMD_COMPLETE",
    "TRIAGE_CMD_COMPLETE_VERBOSE",
    "TRIAGE_CMD_CONFIRM_EXISTING",
    "TRIAGE_CMD_ENRICH",
    "TRIAGE_CMD_OBSERVE",
    "TRIAGE_CMD_ORGANIZE",
    "TRIAGE_CMD_REFLECT",
    "TRIAGE_CMD_SENSE_CHECK",
    "TRIAGE_CMD_STRATEGIZE",
    "TRIAGE_IDS",
    "TRIAGE_PREFIX",
    "TRIAGE_STAGE_PREREQUISITES",
    "TRIAGE_STAGE_DEPENDENCIES",
    "TRIAGE_STAGE_IDS",
    "TRIAGE_STAGE_NAMES",
    "TRIAGE_PRE_COMMIT_STAGE_NAMES",
    "TRIAGE_STAGE_LABELS",
    "StagePrerequisite",
    "StageReadiness",
    "EPIC_TRIAGE_META_CORRUPT_KEY",
    "PROTECTED_REVIEW_ISSUE_IDS_KEY",
    "ProtectedIdsCorrupt",
    "REVIEW_PROTECTION_PREFIXES",
    "clear_protected_triage_artifacts",
    "current_stale_ids",
    "current_under_target_ids",
    "current_unscored_ids",
    "TriageProgress",
    "TriageScopeCorrupt",
    "TriageScopeCorrupt",
    "TriageSnapshot",
    "active_triage_issue_ids",
    "TRIAGE_STAGE_ORDER",
    "TRIAGE_STAGE_SPECS",
    "TriageStartDecision",
    "TriageInput",
    "build_triage_snapshot",
    "build_triage_prompt",
    "cluster_file_overlaps",
    "clusters_with_directory_scatter",
    "clusters_with_high_step_ratio",
    "collect_triage_input",
    "compute_triage_progress",
    "confirmed_triage_stage_names",
    "coverage_open_ids",
    "decide_triage_start",
    "detect_recurring_patterns",
    "extract_issue_citations",
    "find_cluster_for",
    "is_mid_cycle",
    "live_active_triage_issue_ids",
    "manual_clusters_with_issues",
    "plan_review_ids",
    "protected_review_issue_ids",
    "protection_refusal_detail",
    "protection_state",
    "recorded_unconfirmed_triage_stage_names",
    "require_protected_review_issue_ids",
    "steps_missing_issue_refs",
    "steps_referencing_skipped_issues",
    "steps_with_bad_paths",
    "steps_with_vague_detail",
    "steps_without_effort",
    "strip_line_suffix",
    "underspecified_steps",
    "triage_coverage",
    "dispositioned_skip_ids",
    "triage_phase_banner",
    "triage_manual_stage_command",
    "triage_stage_prompt_command",
    "undispositioned_triage_issue_ids",
    *_LAZY_EXPORTS,
]

