"""Review-import-specific queue sync helpers."""

from __future__ import annotations

from dataclasses import dataclass, field

from amussis.base.coercions import coerce_mapping
from amussis.engine._plan.promoted_ids import prune_promoted_ids
from amussis.engine._plan.schema import PlanModel, ensure_plan_defaults
from amussis.engine._plan.sync.triage import (
    compute_new_issue_ids,
    compute_open_issue_ids,
    sync_triage_needed,
)
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
    protected_review_issue_ids,
)
from amussis.engine._state.issue_semantics import is_review_work_item
from amussis.engine._state.schema import StateModel, work_items_of

# Generated cluster descriptions carry a count that a prune invalidates.
# Only these two engine-authored templates are ever rewritten; a user-authored
# description ("Fix 5 hotspots in the parser module") must keep its numbers.
_REVIEW_DESCRIPTION_TEMPLATES = (
    ("Initial review of ", " unscored subjective dimensions"),
    ("Re-review ", " stale subjective dimensions"),
    ("Consider re-reviewing ", " dimensions under target score"),
)


def refresh_generated_description(description: str, count: int) -> str:
    """Refresh the leading count in a generated cluster description.

    Returns the description unchanged when it is not one of the engine's
    generated templates — user-authored text is never rewritten.
    """
    for prefix, suffix in _REVIEW_DESCRIPTION_TEMPLATES:
        middle = description.removeprefix(prefix).removesuffix(suffix)
        if middle == description or not middle.isdigit():
            continue
        if f"{prefix}{middle}{suffix}" == description:
            return f"{prefix}{count}{suffix}"
    return description


@dataclass
class ReviewImportSyncResult:
    """Summary of plan changes after a review import."""

    new_ids: set[str]
    added_to_queue: list[str]
    triage_injected: bool
    stale_pruned_from_queue: list[str] = field(default_factory=list)
    covered_subjective_pruned_from_queue: list[str] = field(default_factory=list)
    triage_injected_ids: list[str] = field(default_factory=list)
    triage_deferred: bool = False


def _has_triage_baseline(plan: PlanModel) -> bool:
    """Return True when triage has recorded at least one baseline issue ID."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    triaged_ids = meta.get("triaged_ids", [])
    return bool(triaged_ids)


def _review_issue_ids_for_import_sync(
    plan: PlanModel,
    state: StateModel,
    *,
    open_review_ids: set[str] | None = None,
) -> set[str]:
    """Return review IDs that must be present in ``queue_order`` after import.

    Every open, non-protected, non-skipped review finding is queue work: the
    execution surface serves only what the plan tracks, so an open finding the
    queue does not hold would be invisible. This deliberately includes findings
    triage has already seen but that are still open (reopened or undispositioned
    work is live again). ``compute_new_issue_ids`` remains the narrower display
    set of findings that appeared since triage; it must not gate queueing.

    Skipped IDs are user-owned holds: appending one to ``queue_order`` would
    create the exact ``queue_order``/``skipped`` overlap ``validate_plan``
    refuses, so they are excluded here and guarded again at the append loop.
    """
    current_ids = (
        set(open_review_ids)
        if open_review_ids is not None
        else compute_open_issue_ids(state)
    )
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    return current_ids - protected_review_issue_ids(plan) - skipped_ids


def _is_review_queue_id(issue_id: str, state: StateModel) -> bool:
    """Return True for queue IDs that identify review findings.

    The live set this predicate is compared against is
    :func:`~amussis.engine._plan.policy.stale.open_review_ids` — review and
    concern work items only. Classifying the *candidate* with
    ``is_triage_finding`` was wider: it also calls mechanical defects triage
    findings, so an open ``unused`` id in ``queue_order`` counted as "a review
    id absent from the live review set" and the import deleted it from the
    queue while leaving it open in state (measured 75 -> 24 queue entries with
    55 open issues stranded). Both sides of the comparison must describe the
    same population: review work.

    Falls back to known review queue ID prefixes only when the issue payload
    is absent; an absent payload cannot disagree with ``open_review_ids``.
    """
    issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(issue_id)
    if isinstance(issue, dict):
        return is_review_work_item(issue)
    return issue_id.startswith("review::") or issue_id.startswith("concerns::")


def _prune_stale_triage_meta(
    plan: PlanModel,
    *,
    stale_ids: set[str],
) -> None:
    """Drop stale review IDs from triage recovery metadata."""
    meta = plan.get("epic_triage_meta")
    if not isinstance(meta, dict) or not stale_ids:
        return

    active_ids = meta.get("active_triage_issue_ids")
    if isinstance(active_ids, list):
        filtered_active = [
            issue_id for issue_id in active_ids
            if isinstance(issue_id, str) and issue_id not in stale_ids
        ]
        if filtered_active:
            meta["active_triage_issue_ids"] = filtered_active
        else:
            meta.pop("active_triage_issue_ids", None)

    undispositioned_ids = meta.get("undispositioned_issue_ids")
    if isinstance(undispositioned_ids, list):
        filtered_undispositioned = [
            issue_id for issue_id in undispositioned_ids
            if isinstance(issue_id, str) and issue_id not in stale_ids
        ]
        if filtered_undispositioned:
            meta["undispositioned_issue_ids"] = filtered_undispositioned
            meta["undispositioned_issue_count"] = len(filtered_undispositioned)
        else:
            meta.pop("undispositioned_issue_ids", None)
            meta.pop("undispositioned_issue_count", None)


def _prune_stale_review_ids_from_plan(
    plan: PlanModel,
    state: StateModel,
    *,
    live_open_review_ids: set[str],
) -> list[str]:
    """Remove stale review IDs from queue-related plan containers.

    Review imports can auto-resolve prior review IDs. These IDs must be removed
    from queue_order (and linked queue metadata) or the queue can drift from
    state reality.
    """
    order: list[str] = plan["queue_order"]
    stale_ids = sorted(
        {
            issue_id
            for issue_id in order
            if _is_review_queue_id(issue_id, state) and issue_id not in live_open_review_ids
        }
    )
    if not stale_ids:
        return []

    stale_set = set(stale_ids)
    order[:] = [issue_id for issue_id in order if issue_id not in stale_set]
    prune_promoted_ids(plan, stale_set)
    _prune_stale_triage_meta(plan, stale_ids=stale_set)

    deferred = plan.get("deferred")
    if isinstance(deferred, list):
        plan["deferred"] = [issue_id for issue_id in deferred if issue_id not in stale_set]

    skipped = plan.get("skipped")
    if isinstance(skipped, dict):
        for issue_id in stale_set:
            skipped.pop(issue_id, None)

    for cluster in coerce_mapping(plan.get("clusters")).values():
        issue_ids = cluster.get("issue_ids")
        if not isinstance(issue_ids, list):
            continue
        cluster["issue_ids"] = [
            issue_id for issue_id in issue_ids if issue_id not in stale_set
        ]
        # Keep the rendered description consistent with the shrunken cluster
        # — but only for the *generated* templates ("Initial review of N …",
        # "Re-review N …"). A user-authored description ("Fix 5 hotspots…")
        # must never have its numbers rewritten by a prune.
        description = cluster.get("description")
        if isinstance(description, str):
            cluster["description"] = refresh_generated_description(
                description, len(cluster["issue_ids"])
            )

    return stale_ids


def sync_plan_after_review_import(
    plan: PlanModel,
    state: StateModel,
    *,
    policy=None,
    inject_triage: bool = True,
) -> ReviewImportSyncResult | None:
    """Sync plan queue after review import. Pure engine function — no I/O.

    Appends new issue IDs to queue_order, prunes stale review IDs from queue
    containers, and injects triage stages if needed (respects mid-cycle guard
    — defers when objective work remains). Returns ``None`` when no queue
    changes are required.
    """
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan, state)
    open_review_ids = compute_open_issue_ids(state)
    stale_pruned_from_queue = _prune_stale_review_ids_from_plan(
        plan,
        state,
        live_open_review_ids=open_review_ids,
    )
    queue_ids = _review_issue_ids_for_import_sync(
        plan,
        state,
        open_review_ids=open_review_ids,
    )
    # Display-only set: findings that appeared since the last triage. Queueing
    # is wider (every open, non-skipped finding) so reopened previously-triaged
    # work cannot be served by the surface while absent from the queue.
    new_ids = (
        compute_new_issue_ids(plan, state)
        if _has_triage_baseline(plan)
        else set(queue_ids)
    )
    if not queue_ids and not stale_pruned_from_queue:
        return None

    # Add missing issue IDs to end of queue_order so they have position. A
    # skipped ID is a user-owned hold; ``validate_plan`` refuses any overlap,
    # so never append one even if a caller supplied a pre-overlap plan.
    order: list[str] = plan["queue_order"]
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    existing = set(order)
    added: list[str] = []
    for issue_id in sorted(queue_ids):
        if issue_id in skipped_ids:
            continue
        if issue_id not in existing:
            order.append(issue_id)
            added.append(issue_id)

    triage_injected_ids: list[str] = []
    triage_injected = False
    triage_deferred = False
    if inject_triage:
        triage_result = sync_triage_needed(plan, state, policy=policy)
        triage_injected_ids = list(getattr(triage_result, "injected", []) or [])
        triage_injected = bool(triage_injected_ids)
        triage_deferred = bool(triage_result and getattr(triage_result, "deferred", False))

    return ReviewImportSyncResult(
        new_ids=new_ids,
        added_to_queue=added,
        stale_pruned_from_queue=stale_pruned_from_queue,
        triage_injected=triage_injected,
        triage_injected_ids=triage_injected_ids,
        triage_deferred=triage_deferred,
    )


__all__ = [
    "ReviewImportSyncResult",
    "refresh_generated_description",
    "sync_plan_after_review_import",
]
