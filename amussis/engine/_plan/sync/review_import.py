"""Review-import-specific queue sync helpers."""

from __future__ import annotations

from dataclasses import dataclass, field

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.semantics import EXECUTION_STATUS_DONE
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.promoted_ids import prune_promoted_ids
from amussis.engine.contracts.plan_types import (
    PlanModel,
    SupersededEntry,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine._plan.sync.triage import (
    compute_new_issue_ids,
    compute_open_issue_ids,
    sync_triage_needed,
)
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
    protected_review_issue_ids,
)
from amussis.engine.state_api import is_review_work_item
from amussis.engine.state_api import StateModel, work_items_of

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
    meta = coerce_mapping(plan["epic_triage_meta"])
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
    skipped_ids = set(coerce_mapping(plan["skipped"]).keys())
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
    meta = plan["epic_triage_meta"]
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
    # Q10/Q5: durable skips are inert — an import never supersedes,
    # pops, or un-memberships them. But placement is not disposition:
    # a durable id sitting in ``queue_order``/``promoted_ids`` while
    # also in ``skipped`` violates the queue∩skipped invariant
    # ``validate_plan`` enforces, so durable stale ids lose queue and
    # promoted placement only; skip entry and cluster membership
    # (deliberate ownership) survive untouched. The non-durable set
    # below gets the full supersede strip.
    skipped_map = coerce_mapping(plan["skipped"])
    durable_ids = {
        fid
        for fid in stale_set
        if skip_kind_state_status(
            str(coerce_mapping(skipped_map.get(fid)).get("kind", ""))
        )
        in ("wontfix", "false_positive")
    }
    pruned_set = stale_set - durable_ids
    order[:] = [issue_id for issue_id in order if issue_id not in stale_set]
    prune_promoted_ids(plan, stale_set)
    _prune_stale_triage_meta(plan, stale_ids=pruned_set)

    deferred = plan["deferred"]
    if isinstance(deferred, list):
        plan["deferred"] = [issue_id for issue_id in deferred if issue_id not in pruned_set]

    # A stale import prune is a disposition with evidence, not an
    # erasure. Each pruned id gets a superseded record (with origin
    # capture) so a later reappearance can restore it, exactly like the
    # scan path.

    clusters = coerce_mapping(plan["clusters"])
    now = _utc_now()
    for fid in sorted(pruned_set):
        origin = _origin_cluster_of_import(plan, fid)
        entry: SupersededEntry = {
            "original_id": fid,
            "original_detector": "",
            "original_file": "",
            "original_summary": "",
            "status": "superseded",
            "superseded_at": now,
            "remapped_to": None,
            "candidates": [],
        }
        if origin is not None:
            entry["origin_cluster"] = origin
        plan["superseded"][fid] = entry
        if isinstance(skipped_map, dict):
            skipped_map.pop(fid, None)

    for name, cluster in clusters.items():
        issue_ids = cluster.get("issue_ids")
        if not isinstance(issue_ids, list):
            continue
        before = list(issue_ids)
        cluster["issue_ids"] = [
            issue_id for issue_id in issue_ids if issue_id not in pruned_set
        ]
        removed = [fid for fid in before if fid in pruned_set]
        for fid in removed:
            append_log_entry(
                plan,
                "cluster_remove",
                issue_ids=[fid],
                cluster_name=name,
                actor="system",
                detail={"reason": "review import prune"},
            )
        description = cluster.get("description")
        if isinstance(description, str):
            cluster["description"] = refresh_generated_description(
                description, len(cluster["issue_ids"])
            )
        # A cluster emptied by this prune completes now (Q10b): the
        # scan's empty-completion must not be the only path that marks
        # it done while the import already removed its last member.
        if removed and not cluster["issue_ids"] and not cluster.get("auto"):
            cluster["execution_status"] = EXECUTION_STATUS_DONE
            append_log_entry(
                plan,
                "cluster_done",
                issue_ids=removed,
                cluster_name=name,
                actor="system",
                detail={"reason": "review import prune emptied cluster"},
            )
            if plan.get("active_cluster") == name:
                plan["active_cluster"] = None

    return stale_ids


def _origin_cluster_of_import(plan: PlanModel, issue_id: str) -> str | None:
    """Origin cluster for a pruned id, captured before stripping (Q10)."""
    clusters = coerce_mapping(plan["clusters"])
    for name, cluster in clusters.items():
        if cluster.get("auto"):
            continue
        if issue_id in coerce_sequence(cluster.get("issue_ids")):
            return name
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    if isinstance(override, dict):
        origin = override.get("cluster")
        if isinstance(origin, str) and origin and origin in clusters:
            cluster = clusters[origin]
            if not cluster.get("auto"):
                return origin
    return None


def _utc_now() -> str:
    from amussis.engine.state_api import utc_now

    return utc_now()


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
    new_ids = (
        compute_new_issue_ids(plan, state)
        if _has_triage_baseline(plan)
        else set(queue_ids)
    )
    if not queue_ids and not stale_pruned_from_queue:
        return None

    order: list[str] = plan["queue_order"]
    skipped_ids = set(coerce_mapping(plan["skipped"]).keys())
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
