"""Review-import-specific queue sync helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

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


def _prune_meta_id_list(
    meta: dict[str, Any],
    key: str,
    stale_ids: set[str],
) -> list[str] | None:
    """Drop stale string IDs from one triage metadata list field."""
    ids = meta.get(key)
    if not isinstance(ids, list):
        return None
    filtered = [
        issue_id for issue_id in ids
        if isinstance(issue_id, str) and issue_id not in stale_ids
    ]
    if filtered:
        meta[key] = filtered
    else:
        meta.pop(key, None)
    return filtered


def _prune_stale_triage_meta(
    plan: PlanModel,
    *,
    stale_ids: set[str],
) -> None:
    """Drop stale review IDs from triage recovery metadata."""
    meta = plan["epic_triage_meta"]
    if not isinstance(meta, dict) or not stale_ids:
        return
    meta_dict = cast(dict[str, Any], meta)

    _prune_meta_id_list(meta_dict, "active_triage_issue_ids", stale_ids)
    remaining = _prune_meta_id_list(meta_dict, "undispositioned_issue_ids", stale_ids)
    if remaining is None:
        return
    if remaining:
        meta_dict["undispositioned_issue_count"] = len(remaining)
    else:
        meta_dict.pop("undispositioned_issue_count", None)


def _stale_review_ids_in_queue(
    order: list[str],
    state: StateModel,
    live_open_review_ids: set[str],
) -> list[str]:
    """Return sorted review queue IDs absent from the live open set."""
    return sorted(
        {
            issue_id
            for issue_id in order
            if _is_review_queue_id(issue_id, state)
            and issue_id not in live_open_review_ids
        }
    )


def _durable_skip_ids(
    skipped_map: dict[str, Any],
    stale_ids: set[str],
) -> set[str]:
    """Return stale IDs whose skip disposition is durable."""
    return {
        fid
        for fid in stale_ids
        if skip_kind_state_status(
            str(coerce_mapping(skipped_map.get(fid)).get("kind", ""))
        )
        in ("wontfix", "false_positive")
    }


def _prune_deferred_review_ids(plan: PlanModel, pruned_ids: set[str]) -> None:
    """Remove pruned review IDs from the deferred list when present."""
    deferred = plan["deferred"]
    if isinstance(deferred, list):
        plan["deferred"] = [
            issue_id for issue_id in deferred if issue_id not in pruned_ids
        ]


def _supersede_pruned_review_ids(
    plan: PlanModel,
    skipped_map: dict[str, Any],
    pruned_ids: set[str],
) -> None:
    """Write superseded records for pruned review IDs and drop their skips."""
    now = _utc_now()
    for fid in sorted(pruned_ids):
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


def _complete_emptied_cluster(
    plan: PlanModel,
    name: str,
    cluster: dict[str, Any],
    removed: list[str],
) -> None:
    """Mark a manual cluster done after the prune removed its last member."""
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


def _partition_cluster_ids(
    issue_ids: list[str], pruned_ids: set[str]
) -> tuple[list[str], list[str]]:
    kept: list[str] = []
    removed: list[str] = []
    for issue_id in issue_ids:
        if issue_id in pruned_ids:
            removed.append(issue_id)
        else:
            kept.append(issue_id)
    return kept, removed


def _prune_cluster_review_ids(
    plan: PlanModel,
    name: str,
    cluster: dict[str, Any],
    pruned_ids: set[str],
) -> None:
    """Strip pruned review IDs from one cluster and refresh its bookkeeping."""
    issue_ids = cluster.get("issue_ids")
    if not isinstance(issue_ids, list):
        return
    kept_ids, removed = _partition_cluster_ids(issue_ids, pruned_ids)
    cluster["issue_ids"] = kept_ids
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
    # A cluster emptied by this prune completes now: the
    # scan's empty-completion must not be the only path that marks
    # it done while the import already removed its last member.
    if removed and not cluster["issue_ids"] and not cluster.get("auto"):
        _complete_emptied_cluster(plan, name, cluster, removed)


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
    stale_ids = _stale_review_ids_in_queue(order, state, live_open_review_ids)
    if not stale_ids:
        return []

    stale_set = set(stale_ids)
    # Durable skips are inert — an import never supersedes,
    # pops, or un-memberships them. But placement is not disposition:
    # a durable id sitting in ``queue_order``/``promoted_ids`` while
    # also in ``skipped`` violates the queue∩skipped invariant
    # ``validate_plan`` enforces, so durable stale ids lose queue and
    # promoted placement only; skip entry and cluster membership
    # (deliberate ownership) survive untouched. The non-durable set
    # below gets the full supersede strip.
    skipped_map = coerce_mapping(plan["skipped"])
    durable_ids = _durable_skip_ids(skipped_map, stale_set)
    pruned_set = stale_set - durable_ids
    order[:] = [issue_id for issue_id in order if issue_id not in stale_set]
    prune_promoted_ids(plan, stale_set)
    _prune_stale_triage_meta(plan, stale_ids=pruned_set)
    _prune_deferred_review_ids(plan, pruned_set)

    # A stale import prune is a disposition with evidence, not an
    # erasure. Each pruned id gets a superseded record (with origin
    # capture) so a later reappearance can restore it, exactly like the
    # scan path.
    clusters = coerce_mapping(plan["clusters"])
    _supersede_pruned_review_ids(plan, skipped_map, pruned_set)

    for name, cluster in clusters.items():
        _prune_cluster_review_ids(plan, name, cluster, pruned_set)
    return stale_ids


def _manual_cluster_containing(
    clusters: dict[str, Any],
    issue_id: str,
) -> str | None:
    """Return the first non-auto cluster holding *issue_id*."""
    for name, cluster in clusters.items():
        if cluster.get("auto"):
            continue
        if issue_id in coerce_sequence(cluster.get("issue_ids")):
            return name
    return None


def _manual_override_cluster(
    clusters: dict[str, Any],
    override: object,
) -> str | None:
    """Return a non-auto cluster named by an item override, if valid."""
    if not isinstance(override, dict):
        return None
    origin = override.get("cluster")
    if isinstance(origin, str) and origin and origin in clusters:
        if not clusters[origin].get("auto"):
            return origin
    return None


def _origin_cluster_of_import(plan: PlanModel, issue_id: str) -> str | None:
    """Origin cluster for a pruned id, captured before stripping."""
    clusters = coerce_mapping(plan["clusters"])
    origin = _manual_cluster_containing(clusters, issue_id)
    if origin is not None:
        return origin
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    return _manual_override_cluster(clusters, override)


def _utc_now() -> str:
    from amussis.engine.state_api import utc_now

    return utc_now()


def _new_ids_for_import_sync(
    plan: PlanModel,
    state: StateModel,
    queue_ids: set[str],
) -> set[str]:
    """Return new-since-triage IDs, or all queue IDs without a baseline."""
    if _has_triage_baseline(plan):
        return compute_new_issue_ids(plan, state)
    return set(queue_ids)


def _append_review_ids_to_queue(
    plan: PlanModel,
    queue_ids: set[str],
) -> list[str]:
    """Append sorted queue IDs missing from queue_order, skipping holds."""
    order: list[str] = plan["queue_order"]
    skipped_ids = set(coerce_mapping(plan["skipped"]).keys())
    existing = set(order)
    added: list[str] = []
    for issue_id in sorted(queue_ids):
        if issue_id in skipped_ids or issue_id in existing:
            continue
        order.append(issue_id)
        added.append(issue_id)
    return added


def _inject_triage_for_import(
    plan: PlanModel,
    state: StateModel,
    policy: Any = None,
) -> tuple[list[str], bool, bool]:
    """Run triage stage sync and summarize injected IDs and deferral."""
    triage_result = sync_triage_needed(plan, state, policy=policy)
    injected_ids = list(getattr(triage_result, "injected", []) or [])
    injected = bool(injected_ids)
    deferred = bool(triage_result and getattr(triage_result, "deferred", False))
    return injected_ids, injected, deferred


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
    new_ids = _new_ids_for_import_sync(plan, state, queue_ids)
    if not queue_ids and not stale_pruned_from_queue:
        return None

    added = _append_review_ids_to_queue(plan, queue_ids)
    triage_injected_ids: list[str] = []
    triage_injected = False
    triage_deferred = False
    if inject_triage:
        (
            triage_injected_ids,
            triage_injected,
            triage_deferred,
        ) = _inject_triage_for_import(plan, state, policy=policy)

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
