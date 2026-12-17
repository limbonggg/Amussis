"""Post-import plan sync for review importing."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.app.commands.helpers.queue_progress import plan_start_qualification
from amussis.app.commands.helpers.execution_log import count_log_activity_since
from amussis.app.commands.review.importing.flags import imported_assessment_keys
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.plan_ops import (
    ReconcileResult,
    ReviewImportSyncResult,
    append_log_entry,
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
    collect_known_issue_ids,
    current_lifecycle_phase,
    lifecycle_scan_count,
    mark_subjective_review_completed,
    reconcile_plan,
    refresh_generated_description,
    sync_import_scores_needed,
    sync_plan_after_review_import,
)
from amussis.engine.plan_state import (
    has_living_plan, load_plan, plan_lock, plan_path_for_state, save_plan,
)
from amussis.state_io import work_items_of
from amussis.engine.work_queue import queue_boundary_ready
from amussis.state_ops import (
    execution_log_ids_since,
    extract_review_payload_detail,
    append_progression_event,
    build_plan_checkpoint_event,
    build_review_complete_event,
    last_plan_checkpoint_timestamp,
    maybe_append_entered_planning,
)
from amussis.engine.plan_triage import triage_stage_prompt_command
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlanImportSyncRequest:
    """Bundle optional inputs for post-import plan synchronization."""

    state_file: str | Path | None = None
    config: ConfigView | None = None
    import_file: str | None = None
    import_payload: NormalizedReviewImportPayload | None = None


@dataclass(frozen=True)
class _ImportSyncInputs:
    has_review_issue_delta: bool
    assessment_keys: frozenset[str]
    covered_ids: tuple[str, ...]


@dataclass(frozen=True)
class PlanImportSyncOutcome:
    """Visible result of post-import plan synchronization."""

    status: str
    message: str | None = None


class _ImportScoresResult(Protocol):
    """The scores-sync result surface this module reads."""

    @property
    def changes(self) -> int: ...


@dataclass(frozen=True)
class _ImportPlanTransition:
    import_result: ReviewImportSyncResult | None
    covered_pruned: list[str]
    import_scores_result: _ImportScoresResult
    reconcile_result: ReconcileResult
    subjective_review_marked: bool = False


def _print_review_import_sync(
    state: dict,
    result: ReviewImportSyncResult,
    *,
    workflow_injected: bool,
    triage_injected: bool,
    outcome: PlanImportSyncOutcome,
) -> None:
    """Print summary of plan changes after review import sync."""
    new_ids = result.new_ids
    stale_pruned = result.stale_pruned_from_queue
    covered_pruned = getattr(result, "covered_subjective_pruned_from_queue", [])
    print()
    _print_new_review_items(state, new_ids)
    _print_stale_review_prunes(stale_pruned)
    _print_covered_subjective_prunes(covered_pruned)
    _print_review_import_footer(
        workflow_injected=workflow_injected,
        triage_injected=triage_injected,
        outcome=outcome,
    )


def _print_new_review_items(state: dict, new_ids: list[str]) -> None:
    if not new_ids:
        return
    print(
        colorize(
            f"  Plan updated: {len(new_ids)} new review work item(s) added to queue.",
            "bold",
        )
    )
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    for finding_id in sorted(new_ids)[:10]:
        finding = issues.get(finding_id, {})
        summary = safe_display(finding.get("summary", ""), limit=0)
        bullet_id = safe_display(short_issue_id(finding_id), limit=0)
        print(f"    * [{bullet_id}] {summary}")
    if len(new_ids) > 10:
        print(colorize(f"    ... and {len(new_ids) - 10} more", "dim"))


def _print_stale_review_prunes(stale_pruned: list[str]) -> None:
    if not stale_pruned:
        return
    print(
        colorize(
            f"  Plan updated: {len(stale_pruned)} stale review work item(s) removed from queue.",
            "bold",
        )
    )


def _print_covered_subjective_prunes(covered_pruned: list[str]) -> None:
    if not covered_pruned:
        return
    print(
        colorize(
            f"  Plan updated: {len(covered_pruned)} covered subjective queue item(s) removed.",
            "bold",
        )
    )


def _print_review_import_footer(
    *,
    workflow_injected: bool,
    triage_injected: bool,
    outcome: PlanImportSyncOutcome,
) -> None:
    print()
    status_line = "  Review queue sync completed. Workflow follow-up may be front-loaded."
    status_tone = "dim"
    if outcome.status == "degraded" and outcome.message:
        status_line = f"  Review queue sync degraded: {outcome.message}"
        status_tone = "yellow"
    print(colorize(status_line, status_tone))
    print()
    print(colorize("  View execution queue:  amussis plan queue", "dim"))
    print(colorize("  View newest first:     amussis plan queue --sort recent", "dim"))
    print(colorize("  View broader backlog:  amussis backlog", "dim"))
    print()
    print(colorize("  NEXT STEP:", "yellow"))
    print(colorize("    Run:    amussis next", "yellow"))
    # Triage guidance is owed after every review import, in queue order:
    # workflow items (when injected) surface first via ``amussis next``
    # above, triage follows.  The injection flags passed in only describe
    # what this reconcile pass injected -- they must never gate whether
    # the triage lines exist, or the documented normal path (workflow
    # items injected first) would suppress triage at the import moment.
    print(colorize(f"    Stage prompt: {triage_stage_prompt_command('strategize')}", "dim"))
    print(colorize("    Manual dashboard: amussis plan triage", "dim"))
    print(
        colorize(
            "  (Follow the queue in order.)",
            "dim",
        )
    )


def _review_delta_present(diff: dict) -> bool:
    keys = ("new", "reopened", "auto_resolved", "operator_resolved")
    return any(int(diff.get(key, 0) or 0) > 0 for key in keys)


def _print_workflow_injected_message(workflow_injected_ids: list[str]) -> None:
    if not workflow_injected_ids:
        return
    injected_parts = [f"`{workflow_id}`" for workflow_id in workflow_injected_ids]
    print(
        colorize(
            f"  Plan: {' and '.join(injected_parts)} queued. Run `amussis next`.",
            "cyan",
        )
    )


def _print_auto_resolved_workflow_message(plan: dict, result: ReconcileResult) -> None:
    if not result.communicate_score or not result.communicate_score.auto_resolved:
        return
    strict = (coerce_mapping(plan.get("plan_start_scores"))).get("strict")
    qualification = plan_start_qualification(plan)
    if isinstance(strict, (int, float)):
        suffix = f"; partial-scope baseline: {qualification}" if qualification else ""
        message = f"  Plan: score checkpoint saved (strict: {strict:.1f}{suffix})."
    else:
        message = "  Plan: score checkpoint saved."
    print(colorize(message, "dim"))


def _build_import_sync_inputs(
    diff: dict,
    import_payload: NormalizedReviewImportPayload | None,
) -> _ImportSyncInputs:
    assessment_keys = (
        imported_assessment_keys(import_payload)
        if isinstance(import_payload, dict)
        else set()
    )
    return _ImportSyncInputs(
        has_review_issue_delta=_review_delta_present(diff),
        assessment_keys=frozenset(assessment_keys),
        covered_ids=tuple(
            f"subjective_review::.::{dim_key}"
            for dim_key in sorted(assessment_keys)
        ),
    )


def _sync_review_delta(
    plan: dict,
    state: dict,
    sync_inputs: _ImportSyncInputs,
) -> ReviewImportSyncResult | None:
    if not sync_inputs.has_review_issue_delta:
        return None
    return sync_plan_after_review_import(
        plan,
        state,
        inject_triage=False,
    )


def _apply_import_plan_transitions(
    plan: dict,
    state: dict,
    *,
    sync_inputs: _ImportSyncInputs,
    assessment_mode: str,
    trusted: bool,
    import_file: str | None,
    import_payload: NormalizedReviewImportPayload | None,
    target_strict: float,
    was_boundary_ready: bool,
) -> _ImportPlanTransition:
    """Apply plan mutations driven by a review import before persistence/output."""
    import_result = _sync_review_delta(plan, state, sync_inputs)
    covered_pruned = (
        _prune_covered_subjective_ids_from_plan(plan, covered_ids=sync_inputs.covered_ids)
        if trusted
        else []
    )
    import_scores_result = sync_import_scores_needed(
        plan,
        state,
        assessment_mode=assessment_mode,
        import_file=import_file,
        import_payload=import_payload,
    )
    subjective_review_marked = False
    if trusted:
        clear_score_communicated_sentinel(plan)
        clear_create_plan_sentinel(plan)
        if sync_inputs.covered_ids:
            subjective_review_marked = mark_subjective_review_completed(plan, scan_count=lifecycle_scan_count(state))

    reconcile_result = ReconcileResult()
    if was_boundary_ready and (
        sync_inputs.has_review_issue_delta
        or import_scores_result.changes
        or (trusted and bool(sync_inputs.covered_ids))
    ):
        reconcile_result = reconcile_plan(
            plan,
            state,
            target_strict=target_strict,
            # ``was_boundary_ready`` was sampled before the import appended
            # its review ids above; name them so those very ids cannot
            # starve this reconcile's boundary gate (or its objective-
            # backlog policy) -- workflow/triage must inject ahead of
            # them at the import moment, not after they drain as
            # execution work.
            imported_review_ids=(
                tuple(import_result.added_to_queue) if import_result is not None else ()
            ),
        )

    if import_result is not None and covered_pruned:
        import_result = ReviewImportSyncResult(
            new_ids=import_result.new_ids,
            added_to_queue=import_result.added_to_queue,
            triage_injected=import_result.triage_injected,
            stale_pruned_from_queue=import_result.stale_pruned_from_queue,
            covered_subjective_pruned_from_queue=covered_pruned,
            triage_injected_ids=import_result.triage_injected_ids,
            triage_deferred=import_result.triage_deferred,
        )

    return _ImportPlanTransition(
        import_result=import_result,
        covered_pruned=covered_pruned,
        import_scores_result=import_scores_result,
        reconcile_result=reconcile_result,
        subjective_review_marked=subjective_review_marked,
    )


def _prune_covered_subjective_ids_from_plan(
    plan: dict,
    *,
    covered_ids: tuple[str, ...],
) -> list[str]:
    """Prune subjective queue placeholders that were just covered by review import."""
    covered = {
        issue_id
        for issue_id in covered_ids
        if isinstance(issue_id, str)
        and (
            issue_id.startswith("subjective::")
            or issue_id.startswith("subjective_review::.::")
        )
    }
    # Legacy plans may still carry retired mirror rows (pre-load plans
    # in tests/tools); prune those spellings for covered dimensions.
    covered |= {
        "subjective::" + issue_id.removeprefix("subjective_review::.::")
        for issue_id in list(covered)
        if issue_id.startswith("subjective_review::.::")
    }
    if not covered:
        return []

    order = plan.get("queue_order")
    if not isinstance(order, list):
        return []

    pruned = [issue_id for issue_id in order if issue_id in covered]
    if not pruned:
        return []

    pruned_set = set(pruned)
    order[:] = [issue_id for issue_id in order if issue_id not in pruned_set]

    overrides = plan.get("overrides")
    if isinstance(overrides, dict):
        for issue_id in pruned_set:
            overrides.pop(issue_id, None)

    clusters = plan.get("clusters")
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

    return pruned


def _append_review_import_sync_log(
    plan: dict,
    diff: dict,
    import_result: ReviewImportSyncResult | None,
    import_scores_result,
    pipeline_result: ReconcileResult,
    *,
    covered_ids: tuple[str, ...],
    outcome: PlanImportSyncOutcome,
    scan_timestamp: str = "",
) -> None:
    if not (
        import_result is not None
        or import_scores_result.changes
        or pipeline_result.dirty
        or covered_ids
    ):
        return
    subjective = pipeline_result.subjective
    triage = pipeline_result.triage
    append_log_entry(
        plan,
        "review_import_sync",
        actor="system",
        detail={
            "trigger": "review_import",
            "scan_timestamp": scan_timestamp,
            "new_ids": sorted(import_result.new_ids) if import_result is not None else [],
            "added_to_queue": import_result.added_to_queue if import_result is not None else [],
            "workflow_injected_ids": pipeline_result.workflow_injected_ids,
            "triage_injected": bool(triage and triage.injected),
            "triage_injected_ids": list(triage.injected) if triage is not None else [],
            "triage_deferred": bool(triage and triage.deferred),
            "diff_new": diff.get("new", 0),
            "diff_reopened": diff.get("reopened", 0),
            "diff_auto_resolved": diff.get("auto_resolved", 0),
            "diff_operator_resolved": diff.get("operator_resolved", 0),
            "stale_pruned_from_queue": (
                import_result.stale_pruned_from_queue if import_result is not None else []
            ),
            "covered_subjective_pruned_from_queue": (
                getattr(import_result, "covered_subjective_pruned_from_queue", [])
                if import_result is not None
                else []
            ),
            "covered_subjective": list(covered_ids),
            "stale_sync_injected": sorted(subjective.injected) if subjective is not None else [],
            "stale_sync_pruned": sorted(subjective.pruned) if subjective is not None else [],
            "auto_cluster_changes": pipeline_result.auto_cluster_changes,
            "import_scores_injected": list(getattr(import_scores_result, "injected", []) or []),
            "import_scores_pruned": list(getattr(import_scores_result, "pruned", []) or []),
            "sync_status": outcome.status,
            "sync_message": outcome.message,
        },
    )


def sync_plan_after_import(
    state: dict,
    diff: dict,
    assessment_mode: str,
    *,
    request: PlanImportSyncRequest | None = None,
) -> PlanImportSyncOutcome:
    """Apply issue/workflow syncs after import in one load/save cycle."""
    try:
        state_file = request.state_file if request is not None else None
        config = request.config if request is not None else None
        import_file = request.import_file if request is not None else None
        import_payload = request.import_payload if request is not None else None

        plan_path = None
        target_strict = target_strict_score_from_config(config)
        if state_file is not None:
            plan_path = plan_path_for_state(Path(state_file))
        if not has_living_plan(plan_path):
            return PlanImportSyncOutcome(status="skipped")

        with plan_lock(plan_path):
            if not has_living_plan(plan_path):
                return PlanImportSyncOutcome(status="skipped")
            plan = load_plan(plan_path)
            phase_before = current_lifecycle_phase(plan)
            sync_inputs = _build_import_sync_inputs(diff, import_payload)
            trusted = assessment_mode in TRUSTED_ASSESSMENT_MODES
            known_ids, unreadable_sibling = collect_known_issue_ids(
                Path(state_file) if state_file else None, state
            )
            was_boundary_ready = queue_boundary_ready(
                state, plan, other_state_ids=known_ids, has_unreadable_sibling=unreadable_sibling
            )

            transition = _apply_import_plan_transitions(
                plan,
                state,
                sync_inputs=sync_inputs,
                assessment_mode=assessment_mode,
                trusted=trusted,
                import_file=import_file,
                import_payload=import_payload,
                target_strict=target_strict,
                was_boundary_ready=was_boundary_ready,
            )
            import_result = transition.import_result
            covered_pruned = transition.covered_pruned
            import_scores_result = transition.import_scores_result
            result = transition.reconcile_result

            dirty = bool(
                import_result is not None
                or covered_pruned
                or import_scores_result.changes
                or result.dirty
            )
            outcome = PlanImportSyncOutcome(status="synced")
            if dirty:
                _append_review_import_sync_log(
                    plan,
                    diff,
                    import_result,
                    import_scores_result,
                    result,
                    covered_ids=sync_inputs.covered_ids,
                    outcome=outcome,
                    scan_timestamp=str(state.get("last_scan", "") or ""),
                )
                save_plan(plan, plan_path)

        if (
            result.communicate_score is not None
            and result.communicate_score.auto_resolved
        ):
            try:
                last_cp_ts = last_plan_checkpoint_timestamp()
                cp_resolved, cp_skipped = execution_log_ids_since(plan, last_cp_ts)
                cp_exec_summary = count_log_activity_since(plan, last_cp_ts)
                append_progression_event(
                    build_plan_checkpoint_event(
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
                )
            except Exception:
                _logger.warning("Failed to append plan_checkpoint progression event", exc_info=True)

        if transition.subjective_review_marked:
            try:
                new_review_ids = sorted(import_result.new_ids) if import_result is not None else []
                dim_notes, issue_sums, prov = extract_review_payload_detail(import_payload)
                append_progression_event(
                    build_review_complete_event(
                        state,
                        assessment_mode=assessment_mode,
                        covered_count=len(sync_inputs.covered_ids),
                        new_ids_count=len(new_review_ids),
                        phase_before=phase_before,
                        phase_after=current_lifecycle_phase(plan),
                        covered_dimensions=sorted(sync_inputs.assessment_keys),
                        new_review_ids=new_review_ids,
                        dimension_notes_summary=dim_notes,
                        review_issue_summaries=issue_sums,
                        import_file=import_file,
                        provenance=prov or None,
                    )
                )
            except Exception:
                _logger.warning("Failed to append subjective_review_completed progression event", exc_info=True)

        try:
            maybe_append_entered_planning(
                state,
                plan,
                source_command="review",
                trigger_action="review_import",
                issue_ids=None,
                phase_before=phase_before,
            )
        except Exception:
            _logger.warning("Failed to append entered_planning_mode progression event", exc_info=True)

        if import_result is not None:
            _print_review_import_sync(
                state,
                import_result,
                workflow_injected=bool(result.workflow_injected_ids),
                triage_injected=bool(result.triage and result.triage.injected),
                outcome=outcome,
            )
        _print_auto_resolved_workflow_message(plan, result)
        _print_workflow_injected_message(result.workflow_injected_ids)
        return outcome
    except PLAN_LOAD_EXCEPTIONS as exc:
        message = f"skipped plan sync after review import ({exc})"
        print(colorize(f"  Plan sync degraded: {message}.", "yellow"), file=sys.stderr)
        return PlanImportSyncOutcome(status="degraded", message=message)


__all__ = [
    "PlanImportSyncOutcome",
    "PlanImportSyncRequest",
    "sync_plan_after_import",
]
