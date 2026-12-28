"""Post-import plan sync for review importing."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.app.commands.helpers.queue_progress import plan_start_qualification
from amussis.app.commands.review.importing.flags import imported_assessment_keys
from amussis.app.commands.review.importing.plan_sync_helpers import (
    apply_trusted_import_transitions,
    attach_covered_subjective_prune,
    build_plan_checkpoint_progression_event,
    build_review_complete_progression_event,
    build_review_import_sync_detail,
    covered_subjective_ids,
    prune_covered_queue_order,
    prune_plan_cluster_ids,
    prune_plan_override_ids,
    request_fields,
    should_log_plan_checkpoint,
    should_reconcile_after_import,
    transition_dirty,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.plan_ops import (
    ReconcileResult,
    ReviewImportSyncResult,
    append_log_entry,
    collect_known_issue_ids,
    current_lifecycle_phase,
    reconcile_plan,
    sync_import_scores_needed,
    sync_plan_after_review_import,
)
from amussis.engine.plan_state import (
    has_living_plan, load_plan, plan_lock, plan_path_for_state, save_plan,
)
from amussis.state_io import work_items_of
from amussis.engine.work_queue import queue_boundary_ready
from amussis.state_ops import (
    append_progression_event,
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
    return any(
        int(diff.get(key, 0) or 0) > 0
        for key in ("new", "reopened", "auto_resolved")
    )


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
        _prune_covered_subjective_ids_from_plan(
            plan, covered_ids=sync_inputs.covered_ids
        )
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
    subjective_review_marked = apply_trusted_import_transitions(
        plan, state, sync_inputs, trusted
    )

    reconcile_result = ReconcileResult()
    if should_reconcile_after_import(
        sync_inputs, import_scores_result, trusted, was_boundary_ready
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
                tuple(import_result.added_to_queue)
                if import_result is not None
                else ()
            ),
        )
    import_result = attach_covered_subjective_prune(
        import_result, covered_pruned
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
    covered = covered_subjective_ids(covered_ids)
    if not covered:
        return []
    pruned = prune_covered_queue_order(plan, covered)
    if pruned is None:
        return []
    pruned_ids, pruned_set = pruned
    prune_plan_override_ids(plan, pruned_set)
    prune_plan_cluster_ids(plan.get("clusters"), pruned_set)
    return pruned_ids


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
    # Nothing changed: a fully no-op sync must not append a log entry.
    if import_result is None and not import_scores_result.changes:
        if not pipeline_result.dirty and not covered_ids:
            return
    append_log_entry(
        plan,
        "review_import_sync",
        actor="system",
        detail=build_review_import_sync_detail(
            diff,
            import_result,
            import_scores_result,
            pipeline_result,
            covered_ids=covered_ids,
            outcome_status=outcome.status,
            outcome_message=outcome.message,
            scan_timestamp=scan_timestamp,
        ),
    )


def _state_plan_path(state_file: str | Path | None) -> Path | None:
    if state_file is None:
        return None
    return plan_path_for_state(Path(state_file))


def _run_locked_plan_sync(
    state: dict,
    diff: dict,
    *,
    assessment_mode: str,
    plan: dict,
    plan_path: Path | None,
    state_file: str | Path | None,
    import_file: str | None,
    import_payload: NormalizedReviewImportPayload | None,
    target_strict: float,
) -> tuple[str, _ImportSyncInputs, _ImportPlanTransition, PlanImportSyncOutcome]:
    phase_before = current_lifecycle_phase(plan)
    sync_inputs = _build_import_sync_inputs(diff, import_payload)
    trusted = assessment_mode in TRUSTED_ASSESSMENT_MODES
    known_ids, unreadable_sibling = collect_known_issue_ids(
        Path(state_file) if state_file else None, state
    )
    was_boundary_ready = queue_boundary_ready(
        state,
        plan,
        other_state_ids=known_ids,
        has_unreadable_sibling=unreadable_sibling,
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
    outcome = PlanImportSyncOutcome(status="synced")
    if transition_dirty(transition):
        _append_review_import_sync_log(
            plan,
            diff,
            transition.import_result,
            transition.import_scores_result,
            transition.reconcile_result,
            covered_ids=sync_inputs.covered_ids,
            outcome=outcome,
            scan_timestamp=str(state.get("last_scan", "") or ""),
        )
        save_plan(plan, plan_path)
    return phase_before, sync_inputs, transition, outcome


def _emit_import_progression_events(
    plan: dict,
    state: dict,
    *,
    transition: _ImportPlanTransition,
    phase_before: str,
    assessment_mode: str,
    import_payload: NormalizedReviewImportPayload | None,
    import_file: str | None,
    sync_inputs: _ImportSyncInputs,
) -> None:
    result = transition.reconcile_result
    if should_log_plan_checkpoint(result):
        try:
            append_progression_event(
                build_plan_checkpoint_progression_event(
                    plan, state, phase_before
                )
            )
        except Exception:
            _logger.warning(
                "Failed to append plan_checkpoint progression event",
                exc_info=True,
            )

    if transition.subjective_review_marked:
        try:
            append_progression_event(
                build_review_complete_progression_event(
                    plan,
                    state,
                    assessment_mode=assessment_mode,
                    import_payload=import_payload,
                    import_result=transition.import_result,
                    covered_ids=sync_inputs.covered_ids,
                    assessment_keys=sync_inputs.assessment_keys,
                    phase_before=phase_before,
                    import_file=import_file,
                )
            )
        except Exception:
            _logger.warning(
                "Failed to append subjective_review_completed progression event",
                exc_info=True,
            )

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
        _logger.warning(
            "Failed to append entered_planning_mode progression event",
            exc_info=True,
        )


def _print_import_sync_messages(
    state: dict,
    plan: dict,
    transition: _ImportPlanTransition,
    outcome: PlanImportSyncOutcome,
) -> None:
    result = transition.reconcile_result
    if transition.import_result is not None:
        _print_review_import_sync(
            state,
            transition.import_result,
            workflow_injected=bool(result.workflow_injected_ids),
            triage_injected=bool(result.triage and result.triage.injected),
            outcome=outcome,
        )
    _print_auto_resolved_workflow_message(plan, result)
    _print_workflow_injected_message(result.workflow_injected_ids)


def sync_plan_after_import(
    state: dict,
    diff: dict,
    assessment_mode: str,
    *,
    request: PlanImportSyncRequest | None = None,
) -> PlanImportSyncOutcome:
    """Apply issue/workflow syncs after import in one load/save cycle."""
    try:
        state_file, config, import_file, import_payload = request_fields(request)
        target_strict = target_strict_score_from_config(config)
        plan_path = _state_plan_path(state_file)
        if not has_living_plan(plan_path):
            return PlanImportSyncOutcome(status="skipped")

        with plan_lock(plan_path):
            if not has_living_plan(plan_path):
                return PlanImportSyncOutcome(status="skipped")
            plan = load_plan(plan_path)
            phase_before, sync_inputs, transition, outcome = (
                _run_locked_plan_sync(
                    state,
                    diff,
                    assessment_mode=assessment_mode,
                    plan=plan,
                    plan_path=plan_path,
                    state_file=state_file,
                    import_file=import_file,
                    import_payload=import_payload,
                    target_strict=target_strict,
                )
            )

        _emit_import_progression_events(
            plan,
            state,
            transition=transition,
            phase_before=phase_before,
            assessment_mode=assessment_mode,
            import_payload=import_payload,
            import_file=import_file,
            sync_inputs=sync_inputs,
        )
        _print_import_sync_messages(state, plan, transition, outcome)
        return outcome
    except PLAN_LOAD_EXCEPTIONS as exc:
        message = f"skipped plan sync after review import ({exc})"
        print(
            colorize(f"  Plan sync degraded: {message}.", "yellow"),
            file=sys.stderr,
        )
        return PlanImportSyncOutcome(status="degraded", message=message)


__all__ = [
    "PlanImportSyncOutcome",
    "PlanImportSyncRequest",
    "sync_plan_after_import",
]
