"""Post-scan plan reconciliation — sync plan queue metadata after a scan merge."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis import state as state_mod
from amussis.app.commands.helpers.transition_messages import emit_transition_message
from amussis.app.commands.plan.triage.completion_flow import (
    count_log_activity_since,
)
from amussis.base.config import target_strict_score_from_config
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import EXIT_FAILURE, PLAN_LOAD_EXCEPTIONS, CommandError
from amussis.base.output.emit import emit_warning
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize
from amussis.engine._plan.constants import (
    WORKFLOW_COMMUNICATE_SCORE_ID,
    is_synthetic_id,
)
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._state.schema import work_items_of
from amussis.engine.plan_state import load_plan, save_plan
from amussis.engine._plan.refresh_lifecycle import (
    carry_forward_subjective_review,
    current_lifecycle_phase,
    mark_postflight_scan_completed,
)
from amussis.engine._plan.scan_issue_reconcile import (
    active_false_positive_skip_ids,
    reconcile_plan_after_scan,
)
from amussis.engine._plan.sync import (
    ReconcileResult,
    live_planned_queue_empty,
    reconcile_plan,
)
from amussis.engine._plan.sync.context import is_mid_cycle
from amussis.engine._plan.sync.dimensions import current_unscored_ids
from amussis.engine._plan.sync.workflow import (
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
)
from amussis.engine._scoring.state_integration import recompute_stats
from amussis.engine._state.merge_history import refresh_scan_history_scores
from amussis.engine._state.progression import (
    _execution_log_ids_since,
    append_progression_event,
    build_plan_checkpoint_event,
    build_postflight_scan_event,
    build_scan_complete_event,
    last_plan_checkpoint_timestamp,
    maybe_append_entered_planning,
)
from amussis.engine.plan_state import plan_lock
from amussis.engine.work_queue import build_deferred_disposition_item
from amussis.state_score_snapshot import measured_score_snapshot

logger = logging.getLogger(__name__)


def load_scan_false_positive_skip_ids(state_path: Path | None) -> frozenset[str]:
    """Read canonical false-positive dispositions for this exact scan state."""
    if state_path is None:
        return frozenset()
    try:
        plan = load_plan(state_path.parent / "plan.json")
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Scan skip dispositions unavailable (plan load failed): %s", exc)
        return frozenset()
    return active_false_positive_skip_ids(plan)


def _reset_cycle_for_force_rescan(plan: dict[str, object]) -> int:
    """Clear synthetic queue items when --force-rescan is used.

    Preserves ``plan_start_scores`` so that ``is_mid_cycle()`` still
    returns True — this prevents ``auto_cluster_issues()`` from running
    full cluster regeneration, which would wipe manual cluster items.

    Returns the number of synthetic items removed.  The caller reports it only
    after the plan save succeeds, so a failed write cannot claim a reset that
    was not persisted.
    """
    order: list[str] = coerce_sequence(plan.get("queue_order"))
    synthetic = [item for item in order if is_synthetic_id(item)]
    if not synthetic:
        return 0
    for item in synthetic:
        order.remove(item)
    clear_score_communicated_sentinel(plan)
    clear_create_plan_sentinel(plan)
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if isinstance(meta, dict):
        meta.pop("triage_recommended", None)
    return len(synthetic)


def _plan_has_user_content(plan: dict[str, object]) -> bool:
    return bool(
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
        or plan.get("skipped")
        or plan.get("uncommitted_issues")
    )


def _apply_plan_reconciliation(
    plan: dict[str, object],
    state: state_mod.StateModel,
    *,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> tuple[bool, int]:
    """Reconcile the plan against the scanned state.

    Returns ``(changed, resurfaced)``.  The resurface count is returned rather
    than printed: the caller reports it only after the plan save succeeds, so
    a failed write cannot announce a resurface the file never received.
    """
    if not _plan_has_user_content(plan):
        return False, 0
    recon = reconcile_plan_after_scan(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    return bool(recon.changes), len(recon.resurfaced)


def _seed_plan_start_scores(plan: dict[str, object], state: state_mod.StateModel) -> bool:
    """Set plan_start_scores when beginning a new queue cycle."""
    existing = plan.get("plan_start_scores")
    if existing is not None and not isinstance(existing, dict):
        return False
    if isinstance(existing, dict) and existing and not existing.get("reset"):
        return False
    scores = measured_score_snapshot(state)
    if scores.strict is None:
        return False
    # Preserve current plan_start_scores as previous_plan_start_scores
    # (only if previous doesn't already have a value — don't overwrite
    # a good baseline with a post-regression one)
    if existing and isinstance(existing, dict) and not plan.get("previous_plan_start_scores"):
        plan["previous_plan_start_scores"] = dict(existing)
    preserve_score_sentinel = "previous_plan_start_scores" in plan
    plan["plan_start_scores"] = {
        "strict": scores.strict,
        "overall": scores.overall,
        "objective": scores.objective,
        "verified": scores.verified,
    }
    if not preserve_score_sentinel:
        clear_score_communicated_sentinel(plan)
    clear_create_plan_sentinel(plan)
    plan["scan_count_at_plan_start"] = int(state.get("scan_count", 0) or 0)
    return True


def _refresh_plan_start_baseline(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    """Refresh the preserved cycle baseline without clearing workflow sentinels.

    ``--force-rescan`` starts a new scan boundary while intentionally keeping
    ``plan_start_scores`` truthy so ``is_mid_cycle()`` still protects manual
    clusters. Refreshing the baseline must therefore update both the frozen
    score values and the scan-gate baseline, but leave workflow sentinels such
    as ``previous_plan_start_scores`` untouched.
    """
    existing = plan.get("plan_start_scores")
    if existing and not isinstance(existing, dict):
        return False
    scores = measured_score_snapshot(state)
    if scores.strict is None:
        return False
    # Preserve current plan_start_scores as previous_plan_start_scores
    # (only if previous doesn't already have a value — don't overwrite
    # a good baseline with a post-regression one)
    if existing and isinstance(existing, dict) and not plan.get("previous_plan_start_scores"):
        plan["previous_plan_start_scores"] = dict(existing)
    plan["plan_start_scores"] = {
        "strict": scores.strict,
        "overall": scores.overall,
        "objective": scores.objective,
        "verified": scores.verified,
    }
    plan["scan_count_at_plan_start"] = int(state.get("scan_count", 0) or 0)
    return True


def _has_objective_cycle(
    state: state_mod.StateModel,
    plan: dict[str, object],
) -> bool | None:
    """Return True when objective queue work exists and a cycle baseline should freeze."""
    try:
        from amussis.app.commands.helpers.queue_progress import (
            plan_aware_queue_breakdown,
        )

        breakdown = plan_aware_queue_breakdown(state, plan)
    except PLAN_LOAD_EXCEPTIONS as exc:
        log_best_effort_failure(logger, "compute queue breakdown for plan-start seeding", exc)
        return None
    return breakdown.objective_actionable > 0


def _clear_plan_start_scores_if_queue_empty(
    state: state_mod.StateModel, plan: dict[str, object]
) -> bool:
    """Clear plan-start score snapshot once the queue is fully drained."""
    if not plan.get("plan_start_scores"):
        return False
    if WORKFLOW_COMMUNICATE_SCORE_ID in coerce_sequence(plan.get("queue_order")):
        return False

    try:
        from amussis.app.commands.helpers.queue_progress import (
            ScoreDisplayMode,
            plan_aware_queue_breakdown,
            score_display_mode,
        )

        breakdown = plan_aware_queue_breakdown(state, plan)
        frozen_strict = coerce_mapping(plan.get("plan_start_scores")).get("strict")
        queue_empty = score_display_mode(breakdown, frozen_strict) is not ScoreDisplayMode.FROZEN
    except PLAN_LOAD_EXCEPTIONS as exc:
        log_best_effort_failure(logger, "run post-scan plan reconciliation", exc)
        return False
    if not queue_empty:
        return False
    state["_plan_start_scores_for_reveal"] = dict(
        coerce_mapping(plan["plan_start_scores"])
    )
    plan["plan_start_scores"] = {}
    clear_create_plan_sentinel(plan)
    return True


def _mark_postflight_scan_completed_if_ready(
    state: state_mod.StateModel,
    plan: dict[str, object],
) -> bool:
    """Record that the cycle's post-review scan has completed."""
    if plan.get("plan_start_scores") and current_unscored_ids(state):
        return False
    if build_deferred_disposition_item(plan) is not None:
        return False
    return mark_postflight_scan_completed(
        plan,
        scan_count=int(state.get("scan_count", 0) or 0),
    )


def _sync_plan_start_scores_and_log(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    seeded = _seed_plan_start_scores(plan, state)
    if seeded:
        append_log_entry(plan, "seed_start_scores", actor="system", detail={})
        return True
    cleared = _clear_plan_start_scores_if_queue_empty(state, plan)
    if cleared:
        append_log_entry(plan, "clear_start_scores", actor="system", detail={})
    return cleared


def _sync_postflight_scan_completion_and_log(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    """Mark the cycle's post-review scan complete and log it on the plan.

    This mutates the plan (and its ``execution_log``), so it runs before the
    save.  The ``postflight_scan_completed`` progression event is appended
    separately by :func:`_append_postflight_scan_progression`, after the save
    succeeds, so a failed write cannot record a transition the plan never
    received.
    """
    changed = _mark_postflight_scan_completed_if_ready(state, plan)
    if changed:
        scan_count = int(state.get("scan_count", 0) or 0)
        append_log_entry(
            plan,
            "complete_postflight_scan",
            actor="system",
            detail={"scan_count": scan_count},
        )
    return changed


def _append_postflight_scan_progression(
    plan: dict[str, object],
    state: state_mod.StateModel,
    *,
    phase_before: str | None = None,
) -> None:
    """Append the ``postflight_scan_completed`` progression event."""
    scan_count = int(state.get("scan_count", 0) or 0)
    try:
        append_progression_event(
            build_postflight_scan_event(
                plan,
                scan_count_marker=scan_count,
                phase_before=phase_before,
            )
        )
    except Exception:
        logger.warning("Failed to append postflight_scan_completed progression event", exc_info=True)


def _sync_post_scan_without_policy(
    *,
    plan: dict[str, object],
    state: state_mod.StateModel,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> tuple[bool, int]:
    """Run post-scan sync steps that do not require subjective policy context."""
    return _apply_plan_reconciliation(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )


def _is_mid_cycle_scan(plan: dict[str, object], state: state_mod.StateModel) -> bool:
    """Return True when a plan cycle is active and queue items remain."""
    if not is_mid_cycle(plan):
        return False
    return not live_planned_queue_empty(plan)


def _display_reconcile_results(
    result: ReconcileResult,
    plan: dict,
    *,
    mid_cycle: bool,
) -> None:
    if result.communicate_score and result.communicate_score.auto_resolved:
        # The snapshot, not the live plan: post-reconcile clearing can wipe
        # ``plan_start_scores`` after the checkpoint recorded it, and the value
        # the user is told about must be the one the checkpoint persisted.
        strict = coerce_mapping(result.checkpoint_plan_start).get("strict")
        if isinstance(strict, (int, float)):
            message = f"  Plan: score checkpoint saved (strict: {strict:.1f})."
        else:
            message = "  Plan: score checkpoint saved."
        print(colorize(message, "dim"))
    subjective = result.subjective
    if subjective and subjective.resurfaced:
        print(
            colorize(
                f"  Plan: {len(subjective.resurfaced)} skipped subjective dimension(s) resurfaced — never reviewed.",
                "yellow",
            )
        )
    if subjective and subjective.pruned:
        print(
            colorize(
                f"  Plan: {len(subjective.pruned)} refreshed subjective dimension(s) removed from queue.",
                "cyan",
            )
        )
    if subjective and subjective.injected:
        print(
            colorize(
                f"  Plan: {len(subjective.injected)} subjective dimension(s) queued for review.",
                "cyan",
            )
        )
    if mid_cycle and not result.auto_cluster_changes:
        print(
            colorize(
                "  Plan: mid-cycle scan — skipping cluster regeneration to preserve queue state.",
                "dim",
            )
        )
    if result.create_plan and result.create_plan.injected:
        print(
            colorize(
                "  Plan: reviews complete — create the execution plan next.",
                "cyan",
            )
        )
    if (
        result.triage
        and result.triage.deferred
        and coerce_mapping(plan.get("epic_triage_meta")).get("triage_recommended")
    ):
        print(
            colorize(
                "  Plan: review work items changed — triage recommended after current work.",
                "dim",
            )
        )
    if result.triage and result.triage.injected:
        print(
            colorize(
                "  Plan: planning mode needed — review work items changed since last triage.",
                "cyan",
            )
        )


#: How long the post-scan plan reconcile waits for a concurrent plan writer.
_PLAN_LOCK_TIMEOUT = 30.0


def _plan_path_for_runtime(runtime: Any) -> Path | None:
    """Resolve the plan file the scan reconciles, next to its state file."""
    if not runtime.state_path:
        return None
    return runtime.state_path.parent / "plan.json"

def _issue_ids_from_state_document(document: object) -> set[str] | None:
    """Extract issue ids from a raw per-language state document.

    Accepts the canonical ``work_items`` mapping and the legacy on-disk
    ``issues`` name. Keys are the ids; payloads are not validated — this is
    a read-only membership probe, not a load.

    Returns ``None`` when the document carries no issue mapping at all: such
    a document is malformed as a state, not an empty state, and the caller
    must fail closed. An issue mapping that is empty yields an empty set.
    """
    if not isinstance(document, dict):
        return None
    items = document.get("work_items")
    if not isinstance(items, dict):
        items = document.get("issues")
    if not isinstance(items, dict):
        return None
    return {fid for fid in items if isinstance(fid, str) and fid}

def _collect_known_issue_ids(
    state_path: Path | None,
    state: state_mod.StateModel,
) -> tuple[set[str] | None, bool]:
    """Collect the issue-id union across the scanned state and sibling states.

    State is partitioned per language (``state-{lang}.json``) while the plan
    is language-agnostic, so reconciliation may declare an id dead only when
    no language state knows it. Sibling files next to ``state_path`` are
    parsed as raw JSON — never ``load_state``, which repairs, quarantines,
    and writes.

    Returns ``(known_ids, has_unreadable_sibling)``. ``known_ids`` is
    ``None`` when the runtime has no state path, leaving reconciliation
    single-state. An unreadable or malformed sibling fails closed: every id
    absent from the scanned state may belong to it.
    """
    if state_path is None:
        return None, False
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    known_ids = {fid for fid in items if isinstance(fid, str) and fid}
    has_unreadable_sibling = False
    for sibling in sorted(state_path.parent.glob("state-*.json")):
        if sibling.name == state_path.name:
            continue
        try:
            document = json.loads(sibling.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            logger.warning(
                "Plan reconciliation: sibling state %s is unreadable (%s); "
                "issue ids absent from the scanned state are treated as "
                "possibly alive this scan.",
                sibling.name,
                exc,
            )
            has_unreadable_sibling = True
            continue
        sibling_ids = _issue_ids_from_state_document(document)
        if sibling_ids is None:
            logger.warning(
                "Plan reconciliation: sibling state %s is not a usable state "
                "document; issue ids absent from the scanned state are "
                "treated as possibly alive this scan.",
                sibling.name,
            )
            has_unreadable_sibling = True
            continue
        known_ids |= sibling_ids
    return known_ids, has_unreadable_sibling


def reconcile_plan_post_scan(
    runtime: Any, *, persist_state: Callable[[], None] | None = None
) -> None:
    """Reconcile plan queue metadata and stale subjective review dimensions.

    The whole plan read-modify-write runs under :func:`plan_lock`. The scan
    reaches this point holding the *state* lock (it runs inside
    ``mutate_state``), so an unlocked ``load_plan``/``save_plan`` here raced
    every concurrent ``skip``/``exclude``/``mutate_plan`` writer: whichever
    wrote last silently dropped the other's work. The lock order is
    state -> plan, matching ``mutate_state_and_plan``.
    """
    plan_path = _plan_path_for_runtime(runtime)
    try:
        with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
            _reconcile_plan_post_scan_locked(
                runtime,
                plan_path=plan_path,
                persist_state=persist_state,
            )
    except TimeoutError as exc:
        # Lock contention is a failed command, not a traceback: cli.main catches
        # only CommandError/KeyboardInterrupt, and the state write has already
        # happened by this point.
        raise CommandError(
            "Could not reconcile the plan: another amussis command holds its "
            f"lock ({exc}). Retry once that command finishes.",
            exit_code=EXIT_FAILURE,
        ) from exc


def _reconcile_plan_post_scan_locked(
    runtime: Any,
    *,
    plan_path: Path | None,
    persist_state: Callable[[], None] | None,
) -> None:
    """Body of :func:`reconcile_plan_post_scan`; the plan lock is already held."""
    try:
        plan = load_plan(plan_path)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Plan reconciliation skipped (load failed): %s", exc)
        if persist_state is not None:
            persist_state()
        return

    phase_before = current_lifecycle_phase(plan)

    force_rescan = getattr(runtime, "force_rescan", False)
    rescan_reset_count = _reset_cycle_for_force_rescan(plan) if force_rescan else 0
    dirty = rescan_reset_count > 0
    if force_rescan and phase_before == "plan":
        old_postflight_scan_count = None
        refresh_state = plan.get("refresh_state")
        if isinstance(refresh_state, dict):
            old_postflight_scan_count = refresh_state.get(
                "postflight_scan_completed_at_scan_count"
            )
        if carry_forward_subjective_review(
            plan,
            old_postflight_scan_count=old_postflight_scan_count,
            new_scan_count=int(runtime.state.get("scan_count", 0) or 0),
        ):
            dirty = True
    statuses_before = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(runtime.state) or coerce_mapping(runtime.state.get("issues"))
        ).items()
    }
    known_ids, has_unreadable_sibling = _collect_known_issue_ids(
        runtime.state_path, runtime.state
    )
    post_scan_changed, resurfaced_count = _sync_post_scan_without_policy(
        plan=plan,
        state=runtime.state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    dirty = post_scan_changed or dirty
    statuses_after = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(runtime.state) or coerce_mapping(runtime.state.get("issues"))
        ).items()
    }
    if statuses_after != statuses_before:
        # Score restored dispositions before freezing cycle baselines,
        # evaluating checkpoints, or recording progression events.
        recompute_stats(
            runtime.state,
            scan_path=runtime.state.get("scan_path"),
            subjective_integrity_target=target_strict_score_from_config(runtime.config),
        )
        refresh_scan_history_scores(runtime.state)

    # Commit the reconciled scan before writing plan baselines or completion
    # events. A failed state write must not announce a completed scan.
    if persist_state is not None:
        persist_state()

    boundary_crossed = live_planned_queue_empty(plan) or force_rescan
    result: ReconcileResult | None = None
    if boundary_crossed:
        result = reconcile_plan(
            plan,
            runtime.state,
            target_strict=target_strict_score_from_config(runtime.config),
            force_rescan=force_rescan,
            defer_if_subjective_queued=True,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        dirty = result.dirty or dirty

    if force_rescan:
        if _refresh_plan_start_baseline(plan, runtime.state):
            append_log_entry(plan, "seed_start_scores", actor="system", detail={})
            dirty = True
    elif _sync_plan_start_scores_and_log(plan, runtime.state):
        dirty = True
    # The completion marker mutates the plan, so it must run before the save;
    # its progression event is appended after the save succeeds (below), so a
    # failed write cannot record a transition the plan never received.
    postflight_changed = _sync_postflight_scan_completion_and_log(plan, runtime.state)
    if postflight_changed:
        dirty = True

    save_succeeded = False
    if dirty:
        try:
            save_plan(plan, plan_path)
            save_succeeded = True
        except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
            # Surface the failure loudly, but do not raise: the scan's own state
            # was already persisted and its report must still print.
            # ``save_plan`` prints its own stderr warning for OSError;
            # ``validate_plan``'s ValueError and ``json.dumps``' TypeError run
            # outside ``save_plan``'s try and would otherwise be invisible.
            logger.warning("Plan reconciliation save failed: %s", exc)
            if not isinstance(exc, OSError):
                emit_warning(f"Plan reconciliation could not be saved: {exc}")

    # Every claim below describes the plan document just persisted.  Gate them
    # on the save (or on there being nothing to save) so a failed write cannot
    # announce a checkpoint, a lifecycle transition, or a completed scan the
    # file never received -- the standard ``_emit_checkpoint`` already applied.
    if save_succeeded or not dirty:
        if resurfaced_count:
            print(
                colorize(
                    f"  Plan: {resurfaced_count} skipped item(s) re-surfaced after "
                    "review period.",
                    "cyan",
                )
            )
        if result is not None:
            _display_reconcile_results(
                result,
                plan,
                mid_cycle=_is_mid_cycle_scan(plan, runtime.state) or force_rescan,
            )
            if result.lifecycle_phase_changed:
                emit_transition_message(result.lifecycle_phase)
        if rescan_reset_count:
            print(
                colorize(
                    f"  Plan: force-rescan — removed {rescan_reset_count} synthetic "
                    "item(s) and reset cycle state.",
                    "yellow",
                )
            )
        if postflight_changed:
            _append_postflight_scan_progression(
                plan, runtime.state, phase_before=phase_before
            )

        if (
            boundary_crossed
            and result is not None
            and result.checkpoint_plan_start is not None
        ):
            try:
                last_cp_ts = last_plan_checkpoint_timestamp()
                cp_resolved, cp_skipped = _execution_log_ids_since(plan, last_cp_ts)
                cp_exec_summary = count_log_activity_since(plan, last_cp_ts)
                append_progression_event(
                    build_plan_checkpoint_event(
                        runtime.state,
                        plan,
                        phase_before=phase_before,
                        trigger="no_subjective_review_needed",
                        source_command="scan",
                        plan_start_scores_snapshot=result.checkpoint_plan_start,
                        prev_plan_start_scores_snapshot=result.checkpoint_prev_start,
                        resolved_since_last=cp_resolved or None,
                        skipped_since_last=cp_skipped or None,
                        execution_summary=cp_exec_summary,
                    )
                )
            except Exception:
                logger.warning("Failed to append plan_checkpoint progression event", exc_info=True)

        # --- Progression: scan_complete ---
        try:
            prev_last_scan = getattr(runtime, "prev_last_scan", None)
            execution_summary = count_log_activity_since(plan, prev_last_scan)
            resolved_ids, skipped_ids = _execution_log_ids_since(plan, prev_last_scan)
            append_progression_event(
                build_scan_complete_event(
                    runtime.state,
                    plan,
                    getattr(runtime, "scan_diff", None) or {},
                    lang=runtime.lang.name if getattr(runtime, "lang", None) else None,
                    phase_before=phase_before,
                    execution_summary=execution_summary,
                    prev_dimension_scores=getattr(runtime, "prev_dim_scores", None),
                    resolved_ids=resolved_ids or None,
                    skipped_ids=skipped_ids or None,
                )
            )
        except Exception:
            logger.warning("Failed to append scan_complete progression event", exc_info=True)

        # --- Progression: entered_planning_mode ---
        try:
            maybe_append_entered_planning(
                runtime.state,
                plan,
                source_command="scan",
                trigger_action="reconcile_plan",
                issue_ids=None,
                phase_before=phase_before,
            )
        except Exception:
            logger.warning("Failed to append entered_planning_mode progression event", exc_info=True)


__all__ = [
    "_append_postflight_scan_progression",
    "_clear_plan_start_scores_if_queue_empty",
    "_display_reconcile_results",
    "_has_objective_cycle",
    "_is_mid_cycle_scan",
    "_mark_postflight_scan_completed_if_ready",
    "_refresh_plan_start_baseline",
    "_reconcile_plan_post_scan_locked",
    "_reset_cycle_for_force_rescan",
    "_seed_plan_start_scores",
    "_sync_plan_start_scores_and_log",
    "_sync_post_scan_without_policy",
    "_sync_postflight_scan_completion_and_log",
    "reconcile_plan_after_scan",
    "reconcile_plan_post_scan",
]
