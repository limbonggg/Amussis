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

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.output.emit import emit_warning
from amussis.engine.state_api import save_state
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.persistence import plan_lock, resolve_plan_load_status
from amussis.engine._plan.lifecycle.mode import current_lifecycle_phase
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.sync.pipeline import (
    ReconcileResult,
    reconcile_plan,
)
from amussis.engine._plan.sync.post_scan_restore import (
    restore_persisted_state as _restore_persisted_state,
)
from amussis.engine._plan.sync.post_scan_steps import (
    apply_force_rescan_prelude,
    compute_boundary_crossed,
    load_reconciliation_plan,
    persist_reconciled_plan,
    refresh_statistics_on_status_change,
    run_boundary_pipeline,
    snapshot_issue_statuses,
)
from amussis.engine._plan.sync.workflow import (
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
)
from amussis.engine._plan.operations.state_surface import (
    recompute_stats,
    work_items_of,
)

if TYPE_CHECKING:
    from amussis.state_io import StateModel

logger = logging.getLogger(__name__)

_PLAN_LOCK_TIMEOUT = 30.0

#: Cap for one sibling state read, mirroring the runtime text-read ceiling
#: (``runtime_state._MAX_READ_BYTES``, 64 MiB). A sibling past the cap is
#: unreadable (fail closed), never parsed from a partial prefix.
_SIBLING_STATE_MAX_BYTES = 64 * 1024 * 1024


def _read_sibling_state(sibling: Path) -> dict[str, Any] | None:
    """Parse one sibling doc under the read cap; ``None`` when unreadable.

    Oversized, unparseable, and non-object siblings all return ``None``
    (the caller fails closed, possibly-alive ids) and each warns naming
    the file — a sibling that cannot be read must not degrade silently.
    """
    try:
        with sibling.open("rb") as handle:
            raw = handle.read(_SIBLING_STATE_MAX_BYTES + 1)
    except OSError as exc:
        logger.warning(
            "Sibling state %s unreadable; treating its ids as possibly alive: %s",
            sibling, exc,
        )
        return None
    if len(raw) > _SIBLING_STATE_MAX_BYTES:
        logger.warning(
            "Sibling state %s exceeds the %s-byte read cap; treating its "
            "ids as possibly alive",
            sibling, _SIBLING_STATE_MAX_BYTES,
        )
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        logger.warning(
            "Sibling state %s unparseable; treating its ids as possibly "
            "alive: %s",
            sibling, exc,
        )
        return None
    if not isinstance(payload, dict):
        logger.warning(
            "Sibling state %s is not a JSON object; treating its ids as "
            "possibly alive",
            sibling,
        )
        return None
    return payload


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
    rolled_back: bool = False


def plan_path_for_state_path(state_path: Path | None) -> Path | None:
    """Resolve the unified document the scan reconciles."""
    if not state_path:
        return None
    return state_path


def _valid_issue_ids(items: dict[str, Any]) -> set[str]:
    return {fid for fid in items if isinstance(fid, str) and fid}


def _sibling_issue_ids(sibling: Path, payload: dict[str, Any]) -> set[str] | None:
    if not isinstance(payload.get("work_items"), dict) and not isinstance(
        payload.get("issues"), dict
    ):
        # A parsed doc with no issue mapping is not a readable
        # state: ids it may own stay possibly alive (fail closed),
        # mirroring the absent-language sweep's document check.
        # An empty mapping still counts as readable-but-empty.
        logger.warning(
            "Sibling state %s has no issue mapping; treating its ids "
            "as possibly alive",
            sibling,
        )
        return None
    return _valid_issue_ids(
        work_items_of(payload) or coerce_mapping(payload.get("issues"))
    )


def _update_known_ids_from_siblings(
    state_path: Path,
    known_ids: set[str],
) -> bool:
    has_unreadable = False
    for sibling in sorted(state_path.parent.glob("state-*.json")):
        if sibling.name == state_path.name:
            continue
        payload = _read_sibling_state(sibling)
        if payload is None:
            has_unreadable = True
            continue
        sibling_ids = _sibling_issue_ids(sibling, payload)
        if sibling_ids is None:
            has_unreadable = True
            continue
        known_ids.update(sibling_ids)
    return has_unreadable


def collect_known_issue_ids(
    state_path: Path | None,
    state: StateModel,
) -> tuple[set[str] | None, bool]:
    """Collect known ids across the scanned state and readable siblings.

    The scanned document's own ids come from the passed state doc.
    Readable per-language sibling files beside it (``state-*.json``)
    contribute their issue ids to ``known_ids``: one plan is shared
    across per-language state files, so a queued id owned by a sibling
    language is live work that holds the queue boundary and stays
    inert to supersession here. A sibling that fails to parse (or is
    not a JSON object) sets ``has_unreadable_sibling`` so callers keep
    ids absent from every readable doc inert (no supersession, no
    skip or tombstone drop, no force-rescan review-id prune) —
    operator disposition outranks absence inference.

    ``known_ids`` is ``None`` when the runtime has no state path,
    leaving reconciliation single-state.
    """
    if state_path is None:
        return None, False
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    known_ids = _valid_issue_ids(items)
    has_unreadable = _update_known_ids_from_siblings(state_path, known_ids)
    return known_ids, has_unreadable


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
    raw_members: dict[str, list[str]] | None = None,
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
        raw_members=raw_members,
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
    on_boundary_verdict: Callable[[bool], None],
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
    ``(changed, postflight_changed)``; it receives the post-structural
    boundary verdict so cycle ticks fire only at a cycle boundary.
    ``on_boundary_verdict`` runs exactly once with that verdict: immediately
    after it is computed and before the boundary pipeline or any cycle
    tick reads the folded lifecycle count, so caller-owned scan stamps
    the merge wrote from the pre-merge peek are aligned with the verdict
    first. On ``force_rescan`` the verdict is known upfront, so it runs
    before the rescan carry-forward reads the count instead. Structural
    reconciliation runs before the verdict by necessity and still reads
    the peek fold; that lag is by design.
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
            on_boundary_verdict=on_boundary_verdict,
        )


@dataclass(frozen=True)
class _PostScanProgress:
    known_ids: set[str] | None
    has_unreadable_sibling: bool
    boundary_crossed: bool
    rescan_reset_count: int
    resurfaced_count: int
    dirty: bool
    statuses_after: dict[str, Any]


def _reconcile_post_scan_progress(
    plan: PlanModel, state: StateModel, *, state_path: Path | None,
    raw_members: dict[str, list[str]] | None, phase_before: str | None,
    force_rescan: bool, config: Any,
    persist_state: Callable[[], None] | None,
    on_boundary_verdict: Callable[[bool], None],
) -> _PostScanProgress:
    """Run the prelude, structural reconciliation, verdict and stats sync."""
    boundary_announced, rescan_reset_count, dirty = apply_force_rescan_prelude(
        plan,
        state,
        phase_before=phase_before,
        force_rescan=force_rescan,
        on_boundary_verdict=on_boundary_verdict,
        reset_cycle=reset_cycle_for_force_rescan,
    )
    statuses_before = snapshot_issue_statuses(state)
    known_ids, has_unreadable_sibling = collect_known_issue_ids(state_path, state)
    post_scan_changed, resurfaced_count = apply_plan_reconciliation(
        plan=plan,
        state=state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        raw_members=raw_members,
    )
    dirty = post_scan_changed or dirty
    boundary_crossed = compute_boundary_crossed(
        state,
        plan,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        force_rescan=force_rescan,
    )
    if not boundary_announced:
        on_boundary_verdict(boundary_crossed)
    statuses_after = snapshot_issue_statuses(state)
    refresh_statistics_on_status_change(
        state,
        statuses_before=statuses_before,
        statuses_after=statuses_after,
        config=config,
        persist_state=persist_state,
        recompute=recompute_stats,
    )
    return _PostScanProgress(
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        boundary_crossed=boundary_crossed,
        rescan_reset_count=rescan_reset_count,
        resurfaced_count=resurfaced_count,
        dirty=dirty,
        statuses_after=statuses_after,
    )


def _persist_post_scan_outcome(
    *,
    plan: PlanModel,
    state: StateModel,
    plan_path: Path | None,
    state_path: Path | None,
    persist_state: Callable[[], None] | None,
    phase_before: str | None,
    result: ReconcileResult | None,
    resurfaced_count: int,
    rescan_reset_count: int,
    postflight_changed: bool,
    dirty: bool,
) -> PostScanOutcome:
    persisted = persist_reconciled_plan(
        state=state,
        plan=plan,
        plan_path=plan_path,
        state_path=state_path,
        persist_state=persist_state,
        result=result,
        resurfaced_count=resurfaced_count,
        rescan_reset_count=rescan_reset_count,
        postflight_changed=postflight_changed,
        dirty=dirty,
        save_state_fn=save_state,
        restore_state_fn=_restore_persisted_state,
        emit_warning_fn=emit_warning,
        logger=logger,
    )
    return PostScanOutcome(
        plan=persisted.plan,
        phase_before=phase_before,
        phase_after=current_lifecycle_phase(persisted.plan),
        result=persisted.result,
        resurfaced_count=persisted.resurfaced_count,
        rescan_reset_count=persisted.rescan_reset_count,
        postflight_changed=persisted.postflight_changed,
        dirty=persisted.dirty,
        save_succeeded=persisted.save_succeeded,
        rolled_back=persisted.rolled_back,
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
    on_boundary_verdict: Callable[[bool], None],
) -> PostScanOutcome | None:
    """Body of :func:`reconcile_plan_post_scan`; the state lock is held."""
    loaded = load_reconciliation_plan(
        state,
        plan_path=plan_path,
        state_path=state_path,
        resolve_status=resolve_plan_load_status,
        logger=logger,
    )
    if loaded is None:
        return None
    plan, raw_members = loaded

    phase_before = current_lifecycle_phase(plan)
    progress = _reconcile_post_scan_progress(
        plan, state, state_path=state_path, raw_members=raw_members,
        phase_before=phase_before, force_rescan=force_rescan, config=config,
        persist_state=persist_state, on_boundary_verdict=on_boundary_verdict,
    )
    boundary = run_boundary_pipeline(
        plan,
        state,
        boundary_crossed=progress.boundary_crossed,
        force_rescan=force_rescan,
        config=config,
        known_ids=progress.known_ids,
        has_unreadable_sibling=progress.has_unreadable_sibling,
        reconcile=reconcile_plan,
        sync_cycle_meta=sync_cycle_meta,
    )
    result = boundary.result
    postflight_changed = boundary.postflight_changed
    dirty = boundary.dirty or progress.dirty

    statuses_final = snapshot_issue_statuses(state)
    if refresh_statistics_on_status_change(
        state,
        statuses_before=progress.statuses_after,
        statuses_after=statuses_final,
        config=config,
        persist_state=None,
        recompute=recompute_stats,
    ):
        # The boundary pipeline can reopen protected triage artifacts after
        # the status sync above; saving with stats_fresh would then persist
        # scores that still describe the closed state.
        dirty = True

    return _persist_post_scan_outcome(
        state=state,
        plan=plan,
        plan_path=plan_path,
        state_path=state_path,
        persist_state=persist_state,
        phase_before=phase_before,
        result=result,
        resurfaced_count=progress.resurfaced_count,
        rescan_reset_count=progress.rescan_reset_count,
        postflight_changed=postflight_changed,
        dirty=dirty,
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
