"""Canonical triage coverage and status snapshot helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.schema.constants import TRIAGE_IDS, is_synthetic_id
from amussis.engine._plan.policy.stale import triage_open_review_ids
from amussis.engine.contracts.plan_types import (
    Cluster,
    PlanModel,
)
from amussis.engine._plan.triage.playbook import (
    TriageProgress,
    compute_triage_progress,
)
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine.contracts.state_reads import last_scan_for_lang
from amussis.engine.contracts.state_types import StateModel

_cluster_issue_ids = cluster_issue_ids


class TriageScopeCorrupt(RuntimeError):
    """The persisted frozen triage scope exists but cannot be read.

    Fail-closed sibling of ``ProtectedIdsCorrupt``: a present-but-corrupt
    ``active_triage_issue_ids`` must never silently widen triage to the
    whole live set. Callers at command boundaries convert this into a
    refusal with recovery text.
    """

    def __init__(self, detail: str = "") -> None:
        self.detail = detail
        super().__init__(
            f"Frozen triage scope is unreadable: {detail}"
            if detail
            else "Frozen triage scope is unreadable"
        )


def frozen_scope_or_raise(plan: PlanModel) -> list[str] | None:
    """Return the persisted frozen scope, raising on corruption.

    ``None`` means unfrozen (key absent). Sync/reconcile seams call this
    so a corrupt freeze degrades loudly at their boundary instead of
    being silently treated as unfrozen downstream.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    return _validated_frozen_issue_ids(meta)


def _validated_frozen_issue_ids(meta: Mapping[str, Any]) -> list[str] | None:
    """Return the frozen list, or raise ``TriageScopeCorrupt`` when corrupt.

    ``None`` means the key is absent (unfrozen). A present list must
    contain only non-empty strings; anything else is corruption.
    """
    if "active_triage_issue_ids" not in meta:
        return None
    raw = meta.get("active_triage_issue_ids")
    if not isinstance(raw, list):
        raise TriageScopeCorrupt(
            f"active_triage_issue_ids is {type(raw).__name__}, not a list"
        )
    for entry in raw:
        if not isinstance(entry, str) or not entry.strip():
            raise TriageScopeCorrupt(
                "active_triage_issue_ids has a "
                f"{type(entry).__name__} entry, not a non-empty string"
            )
    frozen: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        issue_id = entry.strip()
        if issue_id not in seen:
            seen.add(issue_id)
            frozen.append(issue_id)
    return frozen


def _normalized_issue_id_list(raw_ids: object) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw_ids, list):
        return normalized
    for raw_id in raw_ids:
        if not isinstance(raw_id, str):
            continue
        issue_id = raw_id.strip()
        if not issue_id or issue_id in seen:
            continue
        seen.add(issue_id)
        normalized.append(issue_id)
    return normalized


def _is_plan_review_id(issue_id: object) -> bool:
    if not isinstance(issue_id, str) or is_synthetic_id(issue_id):
        return False
    return issue_id.startswith("review::") or issue_id.startswith("concerns::")


def plan_review_ids(plan: PlanModel) -> list[str]:
    """Return review/concerns IDs currently represented in queue_order."""
    return [
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if _is_plan_review_id(issue_id)
    ]


def coverage_open_ids(plan: PlanModel, state: StateModel | Mapping[str, Any]) -> set[str]:
    """Return the frozen or live open review IDs covered by this triage run.

    Protected ids are subtracted on every path, including the
    frozen path — a protected finding inside the freeze is excluded
    from automated triage scope entirely, matching the other readers.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    protected_ids = protected_review_issue_ids(plan)
    frozen = _validated_frozen_issue_ids(meta)
    if frozen is not None:
        return set(frozen) - protected_ids
    has_completed_scan = bool(last_scan_for_lang(state))
    review_ids = triage_open_review_ids(plan, state)
    if not has_completed_scan and not review_ids:
        return set(plan_review_ids(plan)) - protected_ids
    return review_ids


def active_triage_issue_ids(
    plan: PlanModel, state: StateModel | Mapping[str, Any] | None = None
) -> set[str]:
    """Return the frozen review issue set for the current triage run.

    Raises ``TriageScopeCorrupt`` when the persisted freeze is corrupt
    — never silently falls back to the live set.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    frozen = _validated_frozen_issue_ids(meta)
    if frozen is not None:
        return set(frozen)
    if state is None:
        return set()
    return coverage_open_ids(plan, state)


def _explicit_active_triage_issue_ids(plan: PlanModel) -> set[str]:
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    frozen = _validated_frozen_issue_ids(meta)
    if frozen is None:
        return set()
    return set(frozen) - protected_review_issue_ids(plan)


def live_active_triage_issue_ids(
    plan: PlanModel, state: StateModel | Mapping[str, Any] | None = None
) -> set[str]:
    """Return frozen triage IDs that are still open review issues in state."""
    frozen_ids = active_triage_issue_ids(plan, state)
    if state is None:
        return frozen_ids
    if not frozen_ids:
        if last_scan_for_lang(state):
            return set()
        covered: set[str] = {
            issue_id
            for issue_id in (coerce_mapping(plan.get("skipped")))
            if isinstance(issue_id, str)
        }
        for cluster in (coerce_mapping(plan.get("clusters"))).values():
            if isinstance(cluster, dict):
                covered.update(_cluster_issue_ids(cluster))
        return set(triage_open_review_ids(plan, state)) - covered
    return frozen_ids & triage_open_review_ids(plan, state)


def undispositioned_triage_issue_ids(plan: PlanModel, state: StateModel | None = None) -> list[str]:
    """Return frozen triage issues still lacking cluster/skip/dismiss coverage."""
    target_ids = live_active_triage_issue_ids(plan, state)
    if not target_ids:
        return []

    covered_ids: set[str] = set()
    for cluster in coerce_mapping(plan.get("clusters")).values():
        if cluster.get("auto"):
            continue
        covered_ids.update(_cluster_issue_ids(cluster))

    skipped = coerce_mapping(plan.get("skipped"))
    # A triage_observe_auto entry is pending, not coverage: a bare observe
    # verdict must leave the issue undispositioned until re-verified.
    covered_ids.update(
        issue_id
        for issue_id, entry in skipped.items()
        if isinstance(issue_id, str)
        and not (isinstance(entry, dict) and entry.get("kind") == "triage_observe_auto")
    )

    meta = coerce_mapping(plan.get("epic_triage_meta"))
    covered_ids.update(_normalized_issue_id_list(meta.get("dismissed_ids")))

    return sorted(issue_id for issue_id in target_ids if issue_id not in covered_ids)


def dispositioned_skip_ids(plan: PlanModel) -> set[str]:
    """Issue IDs with a final skip decision in the plan's ``skipped`` map.

    Pending kinds do not count as skipped: a ``kind == "temporary"``
    entry is a deferral, and a ``kind == "triage_observe_auto"`` entry is
    a bare observe verdict awaiting re-verification (explicit operator
    false-positive/permanent skip or clustering). Every other entry
    (including non-dict legacy values) is a final skip. Single source
    for completion coverage and the display surfaces that list
    unclustered issues.
    """
    return {
        issue_id
        for issue_id, entry in coerce_mapping(plan.get("skipped")).items()
        if isinstance(issue_id, str)
        and not (
            isinstance(entry, dict)
            and entry.get("kind") in ("temporary", "triage_observe_auto")
        )
    }


def triage_coverage(
    plan: PlanModel,
    open_review_ids: set[str] | None = None,
) -> tuple[int, int, dict[str, Cluster]]:
    """Return (organized, total, clusters) for review issues in triage.

    Organized means dispositioned: clustered or finally skipped
    (see ``dispositioned_skip_ids``). A merely deferred issue and a
    pending observe-auto-skipped issue (bare observe verdict, not yet
    re-verified) still count as outstanding at completion.
    """
    clusters = coerce_mapping(plan.get("clusters"))
    all_cluster_ids: set[str] = set()
    for cluster in clusters.values():
        all_cluster_ids.update(_cluster_issue_ids(cluster))
    skipped_ids = dispositioned_skip_ids(plan)
    review_ids = list(open_review_ids) if open_review_ids is not None else plan_review_ids(plan)
    organized = sum(
        1
        for issue_id in review_ids
        if issue_id in all_cluster_ids or issue_id in skipped_ids
    )
    return organized, len(review_ids), clusters


def manual_clusters_with_issues(plan: PlanModel) -> list[str]:
    """Return manual clusters that currently own at least one issue."""
    return [
        name
        for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if cluster_issue_ids(cluster) and not cluster.get("auto")
    ]


def find_cluster_for(issue_id: str, clusters: dict[str, Cluster]) -> str | None:
    """Return the owning cluster name for an issue ID, if any."""
    for name, cluster in clusters.items():
        if issue_id in cluster_issue_ids(cluster):
            return name
    return None


@dataclass(frozen=True)
class TriageSnapshot:
    """Single shared triage-status snapshot for command surfaces."""

    progress: TriageProgress
    frozen_issue_ids: frozenset[str]
    live_open_ids: frozenset[str]
    new_since_triage_ids: frozenset[str]
    undispositioned_ids: frozenset[str]
    organized_count: int
    total_in_scope: int
    has_triage_in_queue: bool
    is_triage_stale: bool
    cycle_active: bool
    triage_has_run: bool


def build_triage_snapshot(plan: PlanModel, state: StateModel) -> TriageSnapshot:
    """Build a canonical triage snapshot from plan and state.

    Display/derivation snapshot: a corrupt frozen scope degrades to
    "unfrozen + stale" instead of raising — queue serving and phase
    derivation must not crash on a corrupt freeze. Triage *decisions*
    still refuse fail-closed via the validated readers; the triage
    command converts ``TriageScopeCorrupt`` to a gate refusal.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    protected_ids = protected_review_issue_ids(plan)
    triaged_ids = set(_normalized_issue_id_list(meta.get("triaged_ids"))) - protected_ids
    live_open = triage_open_review_ids(plan, state)
    try:
        frozen_ids = _explicit_active_triage_issue_ids(plan) & live_open
        in_scope_ids = coverage_open_ids(plan, state)
        undispositioned = undispositioned_triage_issue_ids(plan, state)
        scope_corrupt = False
    except TriageScopeCorrupt:
        frozen_ids = set()
        in_scope_ids = live_open
        undispositioned = []
        scope_corrupt = True
    known_ids = triaged_ids | frozen_ids
    # No baseline on record (first cycle) means nothing is known yet, so the
    # subtraction yields every live open review issue as the untriaged delta.
    new_since = live_open - known_ids
    organized_count, total_in_scope, _clusters = triage_coverage(
        plan,
        open_review_ids=in_scope_ids,
    )

    return TriageSnapshot(
        progress=compute_triage_progress(coerce_mapping(meta.get("triage_stages"))),
        frozen_issue_ids=frozenset(frozen_ids),
        live_open_ids=frozenset(live_open),
        new_since_triage_ids=frozenset(new_since),
        undispositioned_ids=frozenset(undispositioned),
        organized_count=organized_count,
        total_in_scope=total_in_scope,
        has_triage_in_queue=bool(set(coerce_sequence(plan.get("queue_order"))) & TRIAGE_IDS),
        is_triage_stale=bool(new_since) or scope_corrupt,
        cycle_active=False if scope_corrupt else bool(frozen_ids),
        triage_has_run=bool(triaged_ids),
    )


__all__ = [
    "TriageScopeCorrupt",
    "frozen_scope_or_raise",
    "TriageSnapshot",
    "active_triage_issue_ids",
    "build_triage_snapshot",
    "dispositioned_skip_ids",
    "coverage_open_ids",
    "find_cluster_for",
    "live_active_triage_issue_ids",
    "manual_clusters_with_issues",
    "plan_review_ids",
    "triage_coverage",
    "undispositioned_triage_issue_ids",
]
