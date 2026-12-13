"""Post-scan plan reconciliation policy.

The scan command owns display and progression reporting; this module owns the
plan read-modify-write under the plan lock and the queue reconciliation that
decides what changed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.config import target_strict_score_from_config
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, PLAN_LOAD_EXCEPTIONS
from amussis.base.output.emit import emit_warning
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.persistence import load_plan, plan_lock, save_plan
from amussis.engine._plan.lifecycle.mode import (
    carry_forward_subjective_review,
    current_lifecycle_phase,
)
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.sync.pipeline import (
    ReconcileResult,
    live_planned_queue_empty,
    reconcile_plan,
)
from amussis.engine._plan.sync.workflow import (
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
)
from amussis.engine._plan.operations.state_surface import (
    recompute_stats,
    refresh_scan_history_scores,
    work_items_of,
)

if TYPE_CHECKING:
    from amussis.state_io import StateModel

logger = logging.getLogger(__name__)

_PLAN_LOCK_TIMEOUT = 30.0


@dataclass(frozen=True)
class PostScanOutcome:
    """Result of the locked post-scan reconciliation."""

    plan: PlanModel
    phase_before: str | None
    phase_after: str
    result: ReconcileResult | None
    resurfaced_count: int
    rescan_reset_count: int
    postflight_changed: bool
    dirty: bool
    save_succeeded: bool


def plan_path_for_state_path(state_path: Path | None) -> Path | None:
    """Resolve the plan file the scan reconciles, next to its state file."""
    if not state_path:
        return None
    return state_path.parent / "plan.json"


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


def collect_known_issue_ids(
    state_path: Path | None,
    state: StateModel,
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
        except JSON_PARSE_EXCEPTIONS as exc:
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


def reset_cycle_for_force_rescan(plan: PlanModel) -> int:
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


def plan_has_user_content(plan: PlanModel) -> bool:
    return bool(
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
        or plan.get("skipped")
        or plan.get("uncommitted_issues")
    )


def apply_plan_reconciliation(
    plan: PlanModel,
    state: StateModel,
    *,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> tuple[bool, int]:
    """Reconcile the plan against the scanned state.

    Returns ``(changed, resurfaced)``.  The resurface count is returned rather
    than printed: the caller reports it only after the plan save succeeds, so
    a failed write cannot announce a resurface the file never received.
    """
    if not plan_has_user_content(plan):
        return False, 0
    recon = reconcile_plan_after_scan(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    return bool(recon.changes), len(recon.resurfaced)


def reconcile_plan_post_scan(
    *,
    plan_path: Path | None,
    state: StateModel,
    state_path: Path | None,
    config: Any,
    force_rescan: bool,
    persist_state: Callable[[], None] | None,
    sync_cycle_meta: Callable[[PlanModel, StateModel, bool], tuple[bool, bool]],
    boundary_hint: bool | None = None,
) -> PostScanOutcome | None:
    """Reconcile plan queue metadata and stale subjective review dimensions.

    The whole plan read-modify-write runs under :func:`plan_lock`. The scan
    reaches this point holding the *state* lock (it runs inside
    ``mutate_state``), so an unlocked ``load_plan``/``save_plan`` here raced
    every concurrent ``skip``/``exclude``/``mutate_plan`` writer: whichever
    wrote last silently dropped the other's work. The lock order is
    state -> plan, matching ``mutate_state_and_plan``.

    Returns ``None`` when the plan cannot be loaded. ``sync_cycle_meta`` runs
    the caller-owned score-lifecycle mutations under the held lock and returns
    ``(changed, postflight_changed)``; it receives the boundary verdict so
    cycle ticks fire only at a cycle boundary. ``boundary_hint`` is that
    verdict decided pre-merge; ``None`` computes it here from the loaded plan.
    """
    with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
        return _reconcile_plan_post_scan_locked(
            plan_path=plan_path,
            state=state,
            state_path=state_path,
            config=config,
            force_rescan=force_rescan,
            persist_state=persist_state,
            sync_cycle_meta=sync_cycle_meta,
        )


def _reconcile_plan_post_scan_locked(
    *,
    plan_path: Path | None,
    state: StateModel,
    state_path: Path | None,
    config: Any,
    force_rescan: bool,
    persist_state: Callable[[], None] | None,
    sync_cycle_meta: Callable[[PlanModel, StateModel, bool], tuple[bool, bool]],
    boundary_hint: bool | None = None,
) -> PostScanOutcome | None:
    """Body of :func:`reconcile_plan_post_scan`; the plan lock is already held."""
    try:
        plan = load_plan(plan_path)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Plan reconciliation skipped (load failed): %s", exc)
        # Nothing was reconciled, so the state the scan already saved is final.
        return None

    phase_before = current_lifecycle_phase(plan)

    # ``--force-rescan`` is the attested cycle reset: it always crosses
    # the boundary, fires the disruptive cycle reset, and refreshes the
    # preserved baseline (see the ``sync_cycle_meta`` callback).
    rescan_reset_count = reset_cycle_for_force_rescan(plan) if force_rescan else 0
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
            # Folded dialect: deferred scans never enter lifecycle markers.
            new_scan_count=lifecycle_scan_count(state),
        ):
            dirty = True
    statuses_before = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(state) or coerce_mapping(state.get("issues"))
        ).items()
    }
    # The boundary verdict reads the plan as loaded, before structural
    # reconciliation mutates it: superseding the last queued id during this
    # scan must not retroactively make this scan the boundary scan. A
    # caller-supplied hint (the pre-merge peek that already decided the
    # fold and expiry) is the authority when present, so the verdict can
    # never diverge from the merge-time decision within one scan.
    boundary_crossed = (
        boundary_hint
        if boundary_hint is not None
        else (live_planned_queue_empty(plan) or force_rescan)
    )
    known_ids, has_unreadable_sibling = collect_known_issue_ids(state_path, state)
    post_scan_changed, resurfaced_count = apply_plan_reconciliation(
        plan=plan,
        state=state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    dirty = post_scan_changed or dirty
    statuses_after = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(state) or coerce_mapping(state.get("issues"))
        ).items()
    }
    if statuses_after != statuses_before:
        recompute_stats(
            state,
            scan_path=state.get("scan_path"),
            subjective_integrity_target=target_strict_score_from_config(config),
        )
        refresh_scan_history_scores(state)
        # Persist the status sync before the plan is written: a failed plan save
        # must not leave a plan that describes a state the file does not hold.
        # No status change means nothing changed since the scan's own save, so
        # there is nothing to write here.
        if persist_state is not None:
            persist_state()

    # ``reconcile_plan`` is the boundary pipeline: it injects synthetic
    # workflow items and rewrites the persisted lifecycle phase. A plain
    # mid-queue scan must not run it — structural reconciliation above
    # keeps mechanical ids honest; subjective pruning waits for the
    # boundary scan. ``sync_cycle_meta`` receives the same verdict so
    # every lifecycle tick keys on the boundary, not the scan.
    result: ReconcileResult | None = None
    if boundary_crossed:
        result = reconcile_plan(
            plan,
            state,
            target_strict=target_strict_score_from_config(config),
            force_rescan=force_rescan,
            defer_if_subjective_queued=True,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        dirty = result.dirty or dirty

    meta_changed, postflight_changed = sync_cycle_meta(plan, state, boundary_crossed)
    dirty = meta_changed or postflight_changed or dirty

    save_succeeded = False
    if dirty:
        try:
            save_plan(plan, plan_path)
            save_succeeded = True
        except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
            logger.warning("Plan reconciliation save failed: %s", exc)
            if not isinstance(exc, OSError):
                emit_warning(f"Plan reconciliation could not be saved: {exc}")

    return PostScanOutcome(
        plan=plan,
        phase_before=phase_before,
        phase_after=current_lifecycle_phase(plan),
        result=result,
        resurfaced_count=resurfaced_count,
        rescan_reset_count=rescan_reset_count,
        postflight_changed=postflight_changed,
        dirty=dirty,
        save_succeeded=save_succeeded,
    )


__all__ = [
    "PostScanOutcome",
    "apply_plan_reconciliation",
    "collect_known_issue_ids",
    "plan_has_user_content",
    "plan_path_for_state_path",
    "reconcile_plan_post_scan",
    "reset_cycle_for_force_rescan",
]
