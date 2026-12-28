"""Plan schema implementation (persistence-internal).

`empty_plan`, defaults, validation, and the version ladder live in
this module; the document shapes live in the contracts plan port
(:mod:`amussis.engine.contracts.plan_types`) and are re-exported here
for this package's own callers. Outside `_plan`, consume the port (or
the public `plan_state` facade), never this module directly.
"""

from __future__ import annotations

from collections.abc import Mapping, Set as AbstractSet
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.registry import DETECTORS
from amussis.engine.contracts import plan_types as _plan_types
from amussis.engine.contracts.issues import SYNTHETIC_PREFIXES, utc_now
from amussis.engine.contracts.plan_types import (
    ActionStep,
    Cluster,
    CommitRecord,
    EPIC_PREFIX,
    EpicTriageMeta,
    ExecutionLogEntry,
    IssueDisposition,
    ItemOverride,
    LastTriageSnapshot,
    PLAN_VERSION,
    PlanModel,
    PlanPayload,
    PlanStartScores,
    RefreshState,
    SkipEntry,
    StrategistBriefing,
    SupersededEntry,
    TriageStagePayload,
    VALID_EPIC_DIRECTIONS,
)
from amussis.engine._plan.schema.version_upgrades import (
    upgrade_plan_to_v8 as _upgrade_plan_to_v8,
)
from amussis.engine._plan.schema.skip_policy import VALID_SKIP_KINDS

def empty_plan() -> PlanModel:
    """Return a new empty plan payload."""
    now = utc_now()
    return {
        "version": PLAN_VERSION,
        "created": now,
        "updated": now,
        "queue_order": [],
        "deferred": [],
        "skipped": {},
        "active_cluster": None,
        "overrides": {},
        "clusters": {},
        "superseded": {},
        "promoted_ids": [],
        "plan_start_scores": {},
        "refresh_state": {},
        "execution_log": [],
        "epic_triage_meta": {},
        "commit_log": [],
        "uncommitted_issues": [],
        "commit_tracking_branch": None,
    }


def ensure_plan_defaults(plan: PlanModel) -> None:
    """Normalize a loaded plan to ensure all keys exist.

    Runtime contract is v8-only. Legacy payloads are upgraded in-place once.
    The mutation itself happens through a ``dict[str, Any]`` view: TypedDicts
    are not assignable to mutable mapping types in either direction, and the
    payload is a plain dict at runtime regardless of its annotation.
    """
    view = cast(dict[str, Any], plan)
    _upgrade_plan_to_v8(view)
    defaults = empty_plan()
    for key, value in defaults.items():
        view.setdefault(key, value)
    # Retired payloads: no reader remains, so drop the legacy keys instead
    # of carrying dead data forward.
    view.pop("completed_clusters", None)
    subjective_defer_meta = view.get("subjective_defer_meta")
    if isinstance(subjective_defer_meta, dict):
        subjective_defer_meta.pop("force_visible_ids", None)
    epic_triage_meta = view.get("epic_triage_meta")
    if isinstance(epic_triage_meta, dict):
        epic_triage_meta.pop("triage_force_visible", None)


def triage_clusters(plan: PlanModel) -> dict[str, Cluster]:
    """Return clusters whose name starts with ``EPIC_PREFIX``."""
    clusters: dict[str, Cluster] = {}
    for name, cluster in coerce_mapping(plan["clusters"]).items():
        if name.startswith(EPIC_PREFIX) and isinstance(cluster, dict):
            clusters[name] = cast(Cluster, cluster)
    return clusters


def live_planned_queue_ids(plan: Mapping[str, Any] | None) -> set[str]:
    """Return substantive live queue IDs sourced only from ``queue_order``.

    Overrides and clusters are ownership metadata — they must never expand
    the live queue.  Only explicit ``queue_order`` entries count.
    """
    if not isinstance(plan, Mapping):
        return set()
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    return {
        str(issue_id)
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
        and issue_id
        and issue_id not in skipped_ids
        and not any(issue_id.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)
    }


def is_judgment_detector(detector_name: str) -> bool:
    """Return True when *detector_name* findings require human judgment.

    Judgment means ``needs_judgment`` or ``tier >= 4``, excluding
    ``auto_queue`` detectors. Those judgment findings are never
    auto-clustered or auto-queued by detector policy, so queue membership
    must never gate them out of execution. A tier-4 ``auto_queue``
    detector such as ``satd`` stays queue-driven: its queue membership is
    the execution signal, even though its tier would otherwise qualify.
    """
    meta = DETECTORS.get(detector_name)
    if meta is None or meta.auto_queue:
        return False
    return meta.needs_judgment or meta.tier >= 4


def _queued_plan_entries(
    plan: Mapping[str, Any], skipped_ids: set[str]
) -> set[str]:
    return {
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str) and issue_id and issue_id not in skipped_ids
    }


def _substantive_queued_ids(
    queued_entries: set[str], suppressed_ids: AbstractSet[str]
) -> set[str]:
    # Synthetic exclusion belongs only to the gate below ("is there
    # substantive queued work?"): a queued ID that is itself a real
    # objective counts even with a synthetic prefix (e.g. a queued
    # strategy:: assessment item), while purely synthetic
    # non-objective IDs (workflow::/triage:: gates) drop out of the
    # intersection naturally because they are not in all_objective_ids.
    return {
        issue_id
        for issue_id in queued_entries
        if issue_id not in suppressed_ids
        and not any(issue_id.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)
    }


def _judgment_executable_ids(
    all_objective_ids: set[str],
    skipped_ids: set[str],
    suppressed_ids: AbstractSet[str],
) -> set[str]:
    judgment = {
        issue_id
        for issue_id in all_objective_ids
        if is_judgment_detector(issue_id.partition("::")[0])
    }
    return judgment - skipped_ids - suppressed_ids


def executable_objective_ids(
    all_objective_ids: set[str],
    plan: PlanModel | None,
    *,
    suppressed_ids: AbstractSet[str] = frozenset(),
    always_executable_ids: AbstractSet[str] = frozenset(),
) -> set[str]:
    """Return objective IDs eligible for execution.

    Synthetic meta-items (workflow/triage/subjective/strategy) in
    ``queue_order`` are planning steps, not execution ownership: they
    never gate objective findings out of execution.

    Judgment findings are executable-by-default, derived internally
    from each objective ID's detector prefix (IDs are
    ``detector::relpath::name``; see :func:`is_judgment_detector`) so
    every caller — snapshot execution, subjective visibility, triage
    start — gets the same gating by construction, with no
    caller-supplied judgment set to forget. Auto-clustering never
    queues judgment detectors, so queue membership must never hide
    them. All other objectives follow queue ownership: once
    substantive (non-synthetic) work is queued, only queued
    objectives — plus judgment findings — remain eligible for
    ``next``; with no substantive queue work, every non-skipped
    objective is eligible.

    *suppressed_ids* names queue entries the caller knows are suppressed.
    Suppressed findings stay ``open`` (and stay in ``queue_order`` only
    until a reconcile detaches them), but nothing serves them, so they are not
    substantive ownership: counting them gated every objective out of
    execution and left ``next`` advising a scan that could not repair
    the queue. They are excluded from every returned set (queued,
    judgment, always-executable, and the no-queue fallback) so no branch
    can serve them. Stale or sibling-owned entries stay substantive (the
    caller cannot prove they are unservable), draining into postflight
    instead of broadening execution. Callers without state keep the
    empty default.

    *always_executable_ids* adds blocker findings to the unconditional
    executable set, just like judgment findings. Only IDs in
    *all_objective_ids* are eligible, and skipped and suppressed IDs
    remain excluded.
    """
    if not isinstance(plan, dict):
        return set(all_objective_ids) - suppressed_ids
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    queued_entries = _queued_plan_entries(plan, skipped_ids)
    substantive_ids = _substantive_queued_ids(queued_entries, suppressed_ids)
    judgment = _judgment_executable_ids(
        all_objective_ids, skipped_ids, suppressed_ids
    )
    always = (
        (set(always_executable_ids) & all_objective_ids) - skipped_ids - suppressed_ids
    )
    unconditional = judgment | always
    queued_objective_ids = (all_objective_ids & queued_entries) - suppressed_ids
    if queued_objective_ids:
        return queued_objective_ids | unconditional
    if not substantive_ids:
        return set(all_objective_ids) - skipped_ids - suppressed_ids
    return unconditional


def validate_plan(plan: Mapping[str, Any]) -> None:
    """Raise ValueError when plan invariants are violated."""
    if not isinstance(plan.get("version"), int):
        raise ValueError("plan.version must be an int")
    if not isinstance(plan.get("queue_order"), list):
        raise ValueError("plan.queue_order must be a list")
    if any(not isinstance(entry, str) for entry in plan["queue_order"]):
        raise ValueError("plan.queue_order entries must be strings")

    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    overlap = set(plan["queue_order"]) & skipped_ids
    if overlap:
        raise ValueError(
            f"IDs cannot appear in both queue_order and skipped: {sorted(overlap)}"
        )

    for fid, entry in coerce_mapping(plan.get("skipped")).items():
        if not isinstance(entry, dict):
            raise ValueError(f"plan.skipped[{fid!r}] must be an object")
        if "kind" not in entry:
            raise ValueError(f"plan.skipped[{fid!r}] missing required key 'kind'")
        kind = entry["kind"]
        if not isinstance(kind, str) or kind not in VALID_SKIP_KINDS:
            raise ValueError(
                f"Invalid skip kind {kind!r} for {fid}; must be one of {sorted(VALID_SKIP_KINDS)}"
            )


__all__ = [
    *_plan_types.__all__,
    "VALID_SKIP_KINDS",
    "empty_plan",
    "ensure_plan_defaults",
    "executable_objective_ids",
    "is_judgment_detector",
    "live_planned_queue_ids",
    "triage_clusters",
    "validate_plan",
]
