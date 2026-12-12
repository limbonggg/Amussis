"""Plan schema implementation (persistence-internal).

`empty_plan`, defaults, validation, and the version ladder live in
this module; the document shapes live in the contracts plan port
(:mod:`amussis.engine.contracts.plan_types`) and are re-exported here
for this package's own callers. Outside `_plan`, consume the port (or
the public `plan_state` facade), never this module directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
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


def executable_objective_ids(
    all_objective_ids: set[str],
    plan: PlanModel | None,
) -> set[str]:
    """Return objective IDs eligible for execution.

    Before the plan tracks any queue work at all, all objective IDs are
    implicitly executable. Once *any* queue items exist — including synthetic
    review/workflow/triage items — execution becomes queue-driven and only
    objective IDs explicitly present in ``plan["queue_order"]`` remain
    eligible for ``next``.
    """
    if not isinstance(plan, dict):
        return set(all_objective_ids)
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    queued_ids = {
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
        and issue_id
        and issue_id not in skipped_ids
    }
    queued_objective_ids = all_objective_ids & queued_ids
    if queued_objective_ids:
        return queued_objective_ids
    if not queued_ids:
        return set(all_objective_ids) - skipped_ids
    return set()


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
    "ActionStep",
    "EPIC_PREFIX",
    "EpicTriageMeta",
    "IssueDisposition",
    "ExecutionLogEntry",
    "PLAN_VERSION",
    "Cluster",
    "CommitRecord",
    "ItemOverride",
    "LastTriageSnapshot",
    "PlanModel",
    "PlanPayload",
    "PlanStartScores",
    "RefreshState",
    "SkipEntry",
    "StrategistBriefing",
    "SupersededEntry",
    "TriageStagePayload",
    "VALID_EPIC_DIRECTIONS",
    "VALID_SKIP_KINDS",
    "empty_plan",
    "ensure_plan_defaults",
    "executable_objective_ids",
    "live_planned_queue_ids",
    "triage_clusters",
    "validate_plan",
]
