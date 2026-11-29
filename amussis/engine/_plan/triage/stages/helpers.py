"""Stage-gate and coverage helpers for triage command handlers."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.cluster_membership import cluster_issue_ids
from amussis.engine._plan.constants import is_synthetic_id
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine._state.issue_semantics import (
    is_review_work_item,
)
from amussis.engine._state.schema import work_items_of

from ..review_coverage import (
    active_triage_issue_ids,
    live_active_triage_issue_ids,
    manual_clusters_with_issues,
)


def active_triage_issue_scope(
    plan: dict,
    state: dict | None = None,
) -> set[str] | None:
    """Return the active triage issue scope, or None when no scope is frozen.

    `None` means "do not scope" for legacy/non-triage flows.
    An empty set means a frozen triage run exists but none of its issues are live.
    """
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if not isinstance(meta, dict) or "active_triage_issue_ids" not in meta:
        return None
    raw = meta.get("active_triage_issue_ids")
    # Malformed legacy values mean "no frozen scope", not an empty one. An
    # explicit empty list is a real workflow-only triage scope.
    if not isinstance(raw, list) or any(
        not isinstance(item, str) or not item.strip() for item in raw
    ):
        return None
    frozen = active_triage_issue_ids(plan, state)
    if state is None:
        return frozen
    return live_active_triage_issue_ids(plan, state)


def scoped_manual_clusters_with_issues(
    plan: dict,
    state: dict | None = None,
) -> list[str]:
    """Return manual clusters relevant to the current triage session."""
    scope = active_triage_issue_scope(plan, state)
    clusters = coerce_mapping(plan.get("clusters"))
    names = manual_clusters_with_issues(plan)
    if scope is None:
        return names
    raw_scope = (coerce_mapping(plan.get("epic_triage_meta")) or {}).get("active_triage_issue_ids")
    if not scope and isinstance(raw_scope, list) and not raw_scope:
        # A workflow-only triage still validates its current manual work,
        # without retroactively enriching completed historical clusters or
        # re-opening review packets frozen out of this cycle.
        return [
            name
            for name in names
            if coerce_mapping(clusters.get(name)).get("execution_status") == "active"
        ]
    return [
        name for name in names if set(cluster_issue_ids(coerce_mapping(clusters.get(name)))) & scope
    ]


def triage_scoped_plan(
    plan: dict,
    state: dict | None = None,
) -> dict:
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


def unenriched_clusters(
    plan: dict,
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
        missing: list[str] = []
        if not cluster.get("description"):
            missing.append("description")
        steps = coerce_sequence(cluster.get("action_steps"))
        issue_count = len(issue_ids)
        if not steps:
            missing.append("action_steps")
        elif issue_count < 5 and len(steps) < issue_count:
            planned_ids = {
                ref
                for step in steps
                if isinstance(step, dict)
                for ref in (coerce_sequence(step.get("issue_refs")))
                if isinstance(ref, str)
            }
            if not set(issue_ids).issubset(planned_ids):
                missing.append(
                    f"action_steps (have {len(steps)}, need >= {issue_count} "
                    f"or issue_refs covering all {issue_count} issues)"
                )
        if missing:
            gaps.append((name, missing))
    return gaps


def unclustered_review_issues(plan: dict, state: dict | None = None) -> list[str]:
    """Return review issue IDs that aren't in any manual cluster.

    When *state* is provided, uses open review/concerns issues from state
    (the canonical source). Falls back to scanning queue_order for backwards
    compatibility.
    """
    clusters = coerce_mapping(plan.get("clusters"))
    clustered_ids: set[str] = set()
    for cluster in clusters.values():
        if not cluster.get("auto"):
            clustered_ids.update(cluster_issue_ids(cluster))
    skipped_ids = {
        fid for fid in (coerce_mapping(plan.get("skipped")) or {}).keys() if isinstance(fid, str)
    }
    protected_ids = protected_review_issue_ids(plan)

    if state is not None:
        # Only count review-type issues for ledger purposes — mechanical
        # defects are covered by cluster-level backlog decisions, not
        # per-item ledger entries.
        review_ids = [
            fid for fid, finding in (work_items_of(state) or coerce_mapping(state.get("issues"))).items()
            if finding.get("status") == "open"
            and is_review_work_item(finding)
            and fid not in protected_ids
        ]
        triage_scope = active_triage_issue_scope(plan, state)
        if triage_scope is not None:
            review_ids = [fid for fid in review_ids if fid in triage_scope]
    else:
        review_ids = [
            fid
            for fid in coerce_sequence(plan.get("queue_order"))
            if not is_synthetic_id(fid)
            and (fid.startswith("review::") or fid.startswith("concerns::"))
            and fid not in protected_ids
        ]

    return [
        fid for fid in review_ids if fid not in clustered_ids and fid not in skipped_ids
    ]


def value_check_targets(plan: dict, state: dict | None = None) -> list[str]:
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
