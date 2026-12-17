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
from typing import TYPE_CHECKING, Any, cast

from amussis.base.config import target_strict_score_from_config
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.discovery.backup_rotation import read_document_text
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, PLAN_LOAD_EXCEPTIONS
from amussis.base.output.emit import emit_warning
from amussis.engine._plan.schema import empty_plan
from amussis.engine.plan_state import plan_has_content
from amussis.engine.state_api import save_state
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.persistence import plan_lock, resolve_plan_load_status
from amussis.engine._plan.lifecycle.mode import (
    carry_forward_subjective_review,
    current_lifecycle_phase,
)
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine._plan.sync.pipeline import (
    ReconcileResult,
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
    known_ids = {fid for fid in items if isinstance(fid, str) and fid}
    has_unreadable = False
    for sibling in sorted(state_path.parent.glob("state-*.json")):
        if sibling.name == state_path.name:
            continue
        payload = _read_sibling_state(sibling)
        if payload is None:
            has_unreadable = True
            continue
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
            has_unreadable = True
            continue
        sibling_items = (
            work_items_of(payload) or coerce_mapping(payload.get("issues"))
        )
        known_ids.update(
            fid for fid in sibling_items if isinstance(fid, str) and fid
        )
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


def _restore_persisted_state(state: StateModel, target_path: Path | None) -> bool:
    """Adopt the last good disk document; False when no checkpoint is usable.

    Restoring in place makes the enclosing ``mutate_state`` write a no-op.
    """
    if target_path is None or not target_path.exists():
        return False
    try:
        payload = json.loads(read_document_text(target_path))
    except JSON_PARSE_EXCEPTIONS as exc:
        logger.warning(
            "Could not restore persisted state from %s after failed plan "
            "reconciliation save: %s",
            target_path,
            exc,
        )
        return False
    if not isinstance(payload, dict) or not isinstance(
        payload.get("work_items"), dict
    ):
        logger.warning(
            "Could not restore persisted state from %s after failed plan "
            "reconciliation save: not a state document",
            target_path,
        )
        return False
    cast(dict[str, Any], state).clear()
    cast(dict[str, Any], state).update(payload)
    return True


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
    scan_path: str | None = None,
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
            scan_path=scan_path,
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
    scan_path: str | None = None,
) -> PostScanOutcome | None:
    """Body of :func:`reconcile_plan_post_scan`; the state lock is held."""
    embedded = state.get("plan")
    plan = cast(PlanModel, embedded) if isinstance(embedded, dict) else empty_plan()
    candidate = plan_path or state_path
    try:
        status = resolve_plan_load_status(candidate)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Plan reconciliation skipped (load failed): %s", exc)
        return None
    if not plan_has_content(plan) and status.plan is not None:
        plan = status.plan
    state["plan"] = plan
    raw_members = status.raw_members

    phase_before = current_lifecycle_phase(plan)

    # ``--force-rescan`` is the attested cycle reset: it always crosses
    # the boundary, fires the disruptive cycle reset, and refreshes the
    # preserved baseline (see the ``sync_cycle_meta`` callback). The
    # verdict is known upfront here, so announce it before the
    # carry-forward below reads the folded lifecycle count; the
    # post-structural announcement further down is skipped on this path.
    boundary_announced = False
    if force_rescan:
        on_boundary_verdict(True)
        boundary_announced = True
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
    known_ids, has_unreadable_sibling = collect_known_issue_ids(state_path, state)
    post_scan_changed, resurfaced_count = apply_plan_reconciliation(
        plan=plan,
        state=state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        raw_members=raw_members,
    )
    dirty = post_scan_changed or dirty
    # Post-structural verdict is truth: a scan whose supersession drains
    # the queue IS the boundary scan (the pre-gate contract). The
    # pre-merge peek only predicted merge-time options; when this verdict
    # flips that prediction, ``on_boundary_verdict`` corrects the stamps
    # the merge wrote here, before the boundary pipeline or any tick
    # reads the folded lifecycle count.
    from amussis.engine.work_queue import queue_boundary_ready

    boundary_crossed = (
        queue_boundary_ready(
            state,
            plan,
            other_state_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
            scan_path=scan_path,
        )
        or force_rescan
    )
    if not boundary_announced:
        on_boundary_verdict(boundary_crossed)
    statuses_after = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(state) or coerce_mapping(state.get("issues"))
        ).items()
    }
    if statuses_after != statuses_before:
        recompute_stats(
            state,
            scan_path=scan_path_of(state),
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
    rolled_back = False
    if dirty:
        target_path = state_path or plan_path
        try:
            if target_path is not None:
                save_state(
                    state,
                    target_path,
                    rotate_backup=False,
                    stats_fresh=True,
                )
            save_succeeded = True
        except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
            logger.warning("Plan reconciliation save failed: %s", exc)
            if not isinstance(exc, OSError):
                emit_warning(f"Plan reconciliation could not be saved: {exc}")
            if not _restore_persisted_state(state, target_path):
                # Only an enclosing scan transaction can leak the undo.
                if persist_state is not None:
                    raise
            else:
                restored_plan = state.get("plan")
                plan = cast(PlanModel, restored_plan) if isinstance(restored_plan, dict) else empty_plan()
                result = None
                resurfaced_count = rescan_reset_count = 0
                postflight_changed = dirty = False
                rolled_back = True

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
        rolled_back=rolled_back,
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
