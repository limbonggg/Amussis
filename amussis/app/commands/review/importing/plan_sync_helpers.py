"""Pure helpers for post-import plan synchronization."""

from __future__ import annotations

from typing import Any

from amussis.app.commands.helpers.execution_log import count_log_activity_since
from amussis.engine.plan_ops import (
    ReviewImportSyncResult,
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
    current_lifecycle_phase,
    lifecycle_scan_count,
    mark_subjective_review_completed,
    refresh_generated_description,
)
from amussis.state_ops import (
    build_plan_checkpoint_event,
    build_review_complete_event,
    execution_log_ids_since,
    extract_review_payload_detail,
    last_plan_checkpoint_timestamp,
)


def request_fields(
    request: Any,
) -> tuple[Any, Any, Any, Any]:
    if request is None:
        return None, None, None, None
    return (
        request.state_file,
        request.config,
        request.import_file,
        request.import_payload,
    )


def should_reconcile_after_import(
    sync_inputs: Any,
    import_scores_result: Any,
    trusted: bool,
    was_boundary_ready: bool,
) -> bool:
    if not was_boundary_ready:
        return False
    return bool(
        sync_inputs.has_review_issue_delta
        or import_scores_result.changes
        or (trusted and bool(sync_inputs.covered_ids))
    )


def apply_trusted_import_transitions(
    plan: dict, state: dict, sync_inputs: Any, trusted: bool
) -> bool:
    if not trusted:
        return False
    clear_score_communicated_sentinel(plan)
    clear_create_plan_sentinel(plan)
    if not sync_inputs.covered_ids:
        return False
    return mark_subjective_review_completed(
        plan, scan_count=lifecycle_scan_count(state)
    )


def attach_covered_subjective_prune(
    import_result: ReviewImportSyncResult | None,
    covered_pruned: list[str],
) -> ReviewImportSyncResult | None:
    if import_result is None or not covered_pruned:
        return import_result
    return ReviewImportSyncResult(
        new_ids=import_result.new_ids,
        added_to_queue=import_result.added_to_queue,
        triage_injected=import_result.triage_injected,
        stale_pruned_from_queue=import_result.stale_pruned_from_queue,
        covered_subjective_pruned_from_queue=covered_pruned,
        triage_injected_ids=import_result.triage_injected_ids,
        triage_deferred=import_result.triage_deferred,
    )


def _add_covered_id(covered: set[str], issue_id: object) -> None:
    if not isinstance(issue_id, str):
        return
    if issue_id.startswith("subjective::") or issue_id.startswith(
        "subjective_review::.::"
    ):
        covered.add(issue_id)


def _add_legacy_covered_mirrors(covered: set[str]) -> None:
    for issue_id in list(covered):
        if issue_id.startswith("subjective_review::.::"):
            covered.add(
                "subjective::"
                + issue_id.removeprefix("subjective_review::.::")
            )


def covered_subjective_ids(covered_ids: tuple[str, ...]) -> set[str]:
    covered: set[str] = set()
    for issue_id in covered_ids:
        _add_covered_id(covered, issue_id)
    _add_legacy_covered_mirrors(covered)
    return covered


def prune_covered_queue_order(
    plan: dict, covered: set[str]
) -> tuple[list[str], set[str]] | None:
    order = plan.get("queue_order")
    if not isinstance(order, list):
        return None
    pruned = [issue_id for issue_id in order if issue_id in covered]
    if not pruned:
        return None
    pruned_set = set(pruned)
    order[:] = [issue_id for issue_id in order if issue_id not in pruned_set]
    return pruned, pruned_set


def prune_plan_override_ids(plan: dict, pruned_set: set[str]) -> None:
    overrides = plan.get("overrides")
    if isinstance(overrides, dict):
        for issue_id in pruned_set:
            overrides.pop(issue_id, None)


def prune_plan_cluster_ids(clusters: object, pruned_set: set[str]) -> None:
    cluster_map = clusters if isinstance(clusters, dict) else {}
    for cluster in cluster_map.values():
        if not isinstance(cluster, dict):
            continue
        issue_ids = cluster.get("issue_ids")
        if not isinstance(issue_ids, list):
            continue
        cluster["issue_ids"] = [
            issue_id for issue_id in issue_ids if issue_id not in pruned_set
        ]
        description = cluster.get("description")
        if isinstance(description, str):
            cluster["description"] = refresh_generated_description(
                description, len(cluster["issue_ids"])
            )


def _triage_log_state(triage: Any) -> tuple[bool, list[Any], bool]:
    if triage is None:
        return False, [], False
    return (
        bool(triage.injected),
        list(triage.injected),
        bool(triage.deferred),
    )


def _subjective_log_lists(subjective: Any) -> tuple[list[str], list[str]]:
    if subjective is None:
        return [], []
    return sorted(subjective.injected), sorted(subjective.pruned)


def _scores_log_lists(import_scores_result: Any) -> tuple[list[Any], list[Any]]:
    return (
        list(getattr(import_scores_result, "injected", []) or []),
        list(getattr(import_scores_result, "pruned", []) or []),
    )


def _import_result_new_ids(import_result: Any) -> list[str]:
    return sorted(import_result.new_ids) if import_result is not None else []


def _import_result_added(import_result: Any) -> list[Any]:
    return import_result.added_to_queue if import_result is not None else []


def _import_result_stale_pruned(import_result: Any) -> list[Any]:
    return (
        import_result.stale_pruned_from_queue
        if import_result is not None
        else []
    )


def _import_result_covered_pruned(import_result: Any) -> list[Any]:
    if import_result is None:
        return []
    return getattr(import_result, "covered_subjective_pruned_from_queue", [])


def build_review_import_sync_detail(
    diff: dict,
    import_result: Any,
    import_scores_result: Any,
    pipeline_result: Any,
    *,
    covered_ids: tuple[str, ...],
    outcome_status: str,
    outcome_message: str | None,
    scan_timestamp: str,
) -> dict[str, Any]:
    triage_injected, triage_injected_ids, triage_deferred = _triage_log_state(
        pipeline_result.triage
    )
    stale_injected, stale_pruned = _subjective_log_lists(
        pipeline_result.subjective
    )
    import_scores_injected, import_scores_pruned = _scores_log_lists(
        import_scores_result
    )
    return {
        "trigger": "review_import",
        "scan_timestamp": scan_timestamp,
        "new_ids": _import_result_new_ids(import_result),
        "added_to_queue": _import_result_added(import_result),
        "workflow_injected_ids": pipeline_result.workflow_injected_ids,
        "triage_injected": triage_injected,
        "triage_injected_ids": triage_injected_ids,
        "triage_deferred": triage_deferred,
        "diff_new": diff.get("new", 0),
        "diff_reopened": diff.get("reopened", 0),
        "diff_auto_resolved": diff.get("auto_resolved", 0),
        "stale_pruned_from_queue": _import_result_stale_pruned(
            import_result
        ),
        "covered_subjective_pruned_from_queue": (
            _import_result_covered_pruned(import_result)
        ),
        "covered_subjective": list(covered_ids),
        "stale_sync_injected": stale_injected,
        "stale_sync_pruned": stale_pruned,
        "auto_cluster_changes": pipeline_result.auto_cluster_changes,
        "import_scores_injected": import_scores_injected,
        "import_scores_pruned": import_scores_pruned,
        "sync_status": outcome_status,
        "sync_message": outcome_message,
    }


def transition_dirty(transition: Any) -> bool:
    return bool(
        transition.import_result is not None
        or transition.covered_pruned
        or transition.import_scores_result.changes
        or transition.reconcile_result.dirty
    )


def should_log_plan_checkpoint(result: Any) -> bool:
    score = result.communicate_score
    return score is not None and bool(score.auto_resolved)


def build_plan_checkpoint_progression_event(
    plan: dict, state: dict, phase_before: str
) -> Any:
    last_cp_ts = last_plan_checkpoint_timestamp()
    cp_resolved, cp_skipped = execution_log_ids_since(plan, last_cp_ts)
    cp_exec_summary = count_log_activity_since(plan, last_cp_ts)
    return build_plan_checkpoint_event(
        state,
        plan,
        phase_before=phase_before,
        phase_after=current_lifecycle_phase(plan),
        trigger="subjective_review_cleared",
        source_command="review",
        resolved_since_last=cp_resolved or None,
        skipped_since_last=cp_skipped or None,
        execution_summary=cp_exec_summary,
    )


def build_review_complete_progression_event(
    plan: dict,
    state: dict,
    *,
    assessment_mode: str,
    import_payload: Any,
    import_result: Any,
    covered_ids: tuple[str, ...],
    assessment_keys: frozenset[str],
    phase_before: str,
    import_file: str | None,
) -> Any:
    new_review_ids = (
        sorted(import_result.new_ids) if import_result is not None else []
    )
    dim_notes, issue_sums, prov = extract_review_payload_detail(
        import_payload
    )
    return build_review_complete_event(
        state,
        assessment_mode=assessment_mode,
        covered_count=len(covered_ids),
        new_ids_count=len(new_review_ids),
        phase_before=phase_before,
        phase_after=current_lifecycle_phase(plan),
        covered_dimensions=sorted(assessment_keys),
        new_review_ids=new_review_ids,
        dimension_notes_summary=dim_notes,
        review_issue_summaries=issue_sums,
        import_file=import_file,
        provenance=prov or None,
    )
