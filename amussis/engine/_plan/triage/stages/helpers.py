"""Stage-gate and coverage helpers for triage command handlers."""

from __future__ import annotations

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine.contracts.issues import is_review_work_item
from amussis.engine.contracts.state_reads import work_items_of

from ..snapshot import (
    active_triage_issue_ids,
    live_active_triage_issue_ids,
    manual_clusters_with_issues,
)


def active_triage_issue_scope(
    plan: PlanModel,
    state: dict | None = None,
) -> set[str] | None:
    """Return the active triage issue scope, or None when no scope is frozen.

    `None` means "do not scope" for legacy/non-triage flows.
    An empty set means a frozen triage run exists but none of its issues are live.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if "active_triage_issue_ids" not in meta:
        return None
    # A present-but-corrupt freeze fails closed (TriageScopeCorrupt
    # from the snapshot reader) instead of silently unscoped. Callers at
    # command boundaries convert it into a refusal.
    frozen = active_triage_issue_ids(plan, state)
    if state is None:
        return frozen
    return live_active_triage_issue_ids(plan, state)


def _cluster_has_open_unskipped_member(
    plan: PlanModel, cluster_name: str, state: dict
) -> bool:
    """True when the cluster owns at least one open, unskipped issue in state.

    A cluster whose members are all resolved or durably skipped has zero
    open work regardless of a stale ``execution_status`` — it must never
    enter the triage enrichment scope (D-enrich: a completed cluster left
    ``active`` forced bulk re-enrichment of historic steps). Durable
    skips (permanent / false_positive kinds) are inert; a temporary skip
    parks its member as deferred, which is likewise not open.
    """
    from amussis.engine._plan.schema.skip_policy import skip_kind_state_status

    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    skipped = coerce_mapping(plan.get("skipped"))
    cluster = coerce_mapping(coerce_mapping(plan.get("clusters")).get(cluster_name))
    for fid in cluster_issue_ids(cluster):
        issue = issues.get(fid)
        if fid not in issues or not isinstance(issue, dict):
            # Absent/synthetic members (strategy/workflow work has no
            # state row by design) count as live work — never hide them.
            return True
        if issue.get("status") != Status.OPEN:
            continue
        entry = skipped.get(fid)
        if isinstance(entry, dict) and skip_kind_state_status(
            str(entry.get("kind", ""))
        ) in {Status.FALSE_POSITIVE, Status.WONTFIX}:
            continue
        return True
    return False


def _active_scope_cluster_names(
    names: list[str],
    clusters: dict,
    raw_scope: object,
    scope: set[str],
) -> list[str]:
    if not scope and isinstance(raw_scope, list) and not raw_scope:
        return [
            name
            for name in names
            if coerce_mapping(clusters.get(name)).get("execution_status") == "active"
        ]
    return [
        name
        for name in names
        if set(cluster_issue_ids(coerce_mapping(clusters.get(name)))) & scope
    ]


def scoped_manual_clusters_with_issues(
    plan: PlanModel,
    state: dict | None = None,
) -> list[str]:
    """Return manual clusters relevant to the current triage session.

    When a frozen triage scope exists, clusters with zero open
    (unskipped) issues are excluded in every scope branch — a stale
    ``active`` status on a completed cluster cannot sweep it into
    enrichment (D-enrich). Without a frozen scope (legacy validation,
    display paths) the legacy rules apply unchanged: there the caller
    explicitly asked for whole-plan history validation.
    """
    scope = active_triage_issue_scope(plan, state)
    clusters = coerce_mapping(plan.get("clusters"))
    names = manual_clusters_with_issues(plan)
    if state is not None and scope is not None:
        names = [
            name for name in names if _cluster_has_open_unskipped_member(plan, name, state)
        ]
    if scope is None:
        return names
    raw_scope = (coerce_mapping(plan.get("epic_triage_meta")) or {}).get("active_triage_issue_ids")
    return _active_scope_cluster_names(names, clusters, raw_scope, scope)


def triage_scoped_plan(
    plan: PlanModel,
    state: dict | None = None,
) -> PlanModel:
    """Return a plan view filtered to the current triage session when active."""
    scope = active_triage_issue_scope(plan, state)
    if scope is None:
        return plan
    allowed = set(scoped_manual_clusters_with_issues(plan, state))
    return {
        **plan,
        "clusters": {
            name: cluster
            for name, cluster in coerce_mapping(plan.get("clusters")).items()
            if name in allowed
        },
    }


def _step_planned_ids(steps: list) -> set[str]:
    return {
        ref
        for step in steps
        if isinstance(step, dict)
        for ref in coerce_sequence(step.get("issue_refs"))
        if isinstance(ref, str)
    }


def _cluster_enrichment_missing(
    cluster: dict,
    issue_ids: list[str],
    steps: list,
) -> list[str]:
    missing: list[str] = []
    if not cluster.get("description"):
        missing.append("description")
    issue_count = len(issue_ids)
    if not steps:
        missing.append("action_steps")
    elif issue_count < 5 and len(steps) < issue_count:
        planned_ids = _step_planned_ids(steps)
        if not set(issue_ids).issubset(planned_ids):
            missing.append(
                f"action_steps (have {len(steps)}, need >= {issue_count} "
                f"or issue_refs covering all {issue_count} issues)"
            )
    return missing


def unenriched_clusters(
    plan: PlanModel,
    state: dict | None = None,
) -> list[tuple[str, list[str]]]:
    """Return clusters with issues that are missing required enrichment.

    Requirements:
    - Every cluster needs a description and at least one action_step.
    - Small clusters (< 5 issues) need a concrete plan for every issue:
      consolidated steps may link all members through issue_refs. Legacy
      steps without full references still need at least one step per issue.
      Large clusters (>= 5) just need steps overall.
    """
    gaps: list[tuple[str, list[str]]] = []
    clusters = coerce_mapping(plan.get("clusters"))
    for name in scoped_manual_clusters_with_issues(plan, state):
        cluster = coerce_mapping(clusters.get(name))
        issue_ids = cluster_issue_ids(cluster)
        steps = coerce_sequence(cluster.get("action_steps"))
        missing = _cluster_enrichment_missing(cluster, issue_ids, steps)
        if missing:
            gaps.append((name, missing))
    return gaps


def _clustered_manual_ids(clusters: dict) -> set[str]:
    clustered_ids: set[str] = set()
    for cluster in clusters.values():
        if not cluster.get("auto"):
            clustered_ids.update(cluster_issue_ids(cluster))
    return clustered_ids


def _unclustered_skipped_ids(plan: PlanModel) -> set[str]:
    # A triage_observe_auto entry is pending, not a disposition: the
    # issue stays unclustered (and blocks completion) until an explicit
    # operator skip or clustering re-verifies it.
    return {
        fid
        for fid, entry in (coerce_mapping(plan.get("skipped")) or {}).items()
        if isinstance(fid, str)
        and not (isinstance(entry, dict) and entry.get("kind") == "triage_observe_auto")
    }


def _state_review_issue_ids(
    plan: PlanModel, state: dict, protected_ids: set[str]
) -> list[str]:
    review_ids = [
        fid
        for fid, finding in (
            work_items_of(state) or coerce_mapping(state.get("issues"))
        ).items()
        if finding.get("status") == Status.OPEN
        and is_review_work_item(finding)
        and fid not in protected_ids
    ]
    triage_scope = active_triage_issue_scope(plan, state)
    if triage_scope is None:
        return review_ids
    return [fid for fid in review_ids if fid in triage_scope]


def _is_queued_review_id(fid: str, protected_ids: set[str]) -> bool:
    """Whether *fid* is an unprotected review/concerns queue entry."""
    if is_synthetic_id(fid):
        return False
    if not fid.startswith(("review::", "concerns::")):
        return False
    return fid not in protected_ids


def _queue_review_issue_ids(plan: PlanModel, protected_ids: set[str]) -> list[str]:
    return [
        fid
        for fid in coerce_sequence(plan.get("queue_order"))
        if _is_queued_review_id(fid, protected_ids)
    ]


def unclustered_review_issues(plan: PlanModel, state: dict | None = None) -> list[str]:
    """Return review issue IDs that aren't in any manual cluster.

    When *state* is provided, uses open review/concerns issues from state
    (the canonical source). Falls back to scanning queue_order for backwards
    compatibility.
    """
    clusters = coerce_mapping(plan.get("clusters"))
    clustered_ids = _clustered_manual_ids(clusters)
    skipped_ids = _unclustered_skipped_ids(plan)
    protected_ids = protected_review_issue_ids(plan)
    if state is not None:
        review_ids = _state_review_issue_ids(plan, state, protected_ids)
    else:
        review_ids = _queue_review_issue_ids(plan, protected_ids)
    return [
        fid for fid in review_ids if fid not in clustered_ids and fid not in skipped_ids
    ]


def value_check_targets(plan: PlanModel, state: dict | None = None) -> list[str]:
    """Return the current execution targets that value-check must judge once each."""
    targets = list(scoped_manual_clusters_with_issues(plan, state))
    targets.extend(unclustered_review_issues(plan, state))
    seen: set[str] = set()
    ordered: list[str] = []
    for target in targets:
        if target in seen:
            continue
        seen.add(target)
        ordered.append(target)
    return ordered
