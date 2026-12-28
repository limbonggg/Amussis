"""Shared triage-start policy used by sync and command entrypoints."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.schema.constants import (
    TRIAGE_IDS,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._plan.policy.stale import open_review_ids
from amussis.engine._plan.policy.subjective import (
    SubjectiveVisibility,
    _is_evidence_only,
    compute_subjective_visibility,
)
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
    work_items_of,
)
from amussis.engine._plan.schema import executable_objective_ids
from amussis.engine._state.filtering import issue_in_scan_scope
from amussis.engine.contracts.state_types import StateModel

from .context import has_objective_backlog, is_mid_cycle

TriageStartAction = Literal["inject", "defer", "already_active"]


@dataclass(frozen=True)
class TriageStartDecision:
    action: TriageStartAction
    reason: str


def _has_unfinished_stage_records(plan: PlanModel) -> bool:
    """True when stage reports exist but are still unconfirmed."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    triage_stages = coerce_mapping(meta.get("triage_stages")) if isinstance(meta, dict) else {}
    return bool(recorded_unconfirmed_triage_stage_names(triage_stages))


def _owned_triage_ids(plan: PlanModel, meta: dict[str, Any]) -> set[str]:
    owned = set(meta.get("triaged_ids", [])) | set(coerce_sequence(plan.get("promoted_ids")))
    for cluster in coerce_mapping(plan.get("clusters")).values():
        if not cluster.get("auto") or cluster.get("user_modified"):
            owned.update(coerce_sequence(cluster.get("issue_ids")))
    return owned


def _remaining_visibility(
    plan: PlanModel,
    state: StateModel | dict,
    issues: Mapping[str, Any],
    pending: set[str],
) -> SubjectiveVisibility:
    existing = {
        issue_id: issue for issue_id, issue in issues.items() if issue_id not in pending
    }
    filtered_state = {**state, "work_items": existing, "issues": existing}
    return compute_subjective_visibility(cast(StateModel, filtered_state), plan=plan)


def _pending_issue_eligible(issue: Mapping[str, Any], state: StateModel | dict) -> bool:
    return (
        not issue.get("suppressed")
        and not _is_evidence_only(issue)
        and issue_in_scan_scope(
            str(issue.get("file", "")), scan_path_of(state)
        )
    )


def _eligible_pending_count(
    plan: PlanModel,
    state: StateModel | dict,
    issues: Mapping[str, Any],
    pending: set[str],
) -> int:
    eligible_pending = executable_objective_ids(
        {
            issue_id
            for issue_id in pending
            if _pending_issue_eligible(issues[issue_id], state)
        },
        plan,
    )
    return len(eligible_pending)


def _has_existing_repairs_before_triage(
    plan: PlanModel,
    state: StateModel | dict,
    policy: SubjectiveVisibility | None,
) -> bool:
    """Exclude findings awaiting classification from their own triage gate."""
    if not has_objective_backlog(state, policy):
        return False
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    owned = _owned_triage_ids(plan, meta)
    pending = open_review_ids(cast(StateModel, state)) - owned
    if not pending:
        return True

    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    remaining = _remaining_visibility(plan, state, issues, pending)
    if remaining.has_objective_backlog:
        return True
    if policy is None:
        return False
    return policy.objective_count > _eligible_pending_count(
        plan, state, issues, pending
    )


def _is_attested_override(explicit_start: bool, attested_override: bool) -> bool:
    return explicit_start and attested_override


def _unfinished_stage_decision(
    explicit_start: bool, attested_override: bool
) -> TriageStartDecision:
    if _is_attested_override(explicit_start, attested_override):
        return TriageStartDecision(action="inject", reason="attested_override")
    return TriageStartDecision(
        action="defer",
        reason="unfinished_triage_stage_records",
    )


def _is_planning_lifecycle(plan: PlanModel) -> bool:
    refresh_state = plan.get("refresh_state")
    return isinstance(refresh_state, dict) and refresh_state.get("lifecycle_phase") == "plan"


def _should_defer_for_objective_backlog(
    plan: PlanModel,
    state: StateModel | dict,
    policy: SubjectiveVisibility | None,
    explicit_start: bool,
) -> bool:
    return (
        not _is_planning_lifecycle(plan)
        and (not explicit_start or not subjective_synthesis_suppressed(state))
        and is_mid_cycle(plan)
        and _has_existing_repairs_before_triage(plan, state, policy)
    )


def decide_triage_start(
    plan: PlanModel,
    state: StateModel | dict | None,
    *,
    policy: SubjectiveVisibility | None = None,
    explicit_start: bool = False,
    attested_override: bool = False,
) -> TriageStartDecision:
    """Return whether triage should inject now, defer, or is already active."""
    order = set(coerce_sequence(plan.get("queue_order")))
    if order & TRIAGE_IDS:
        return TriageStartDecision(action="already_active", reason="already_active")
    if _has_unfinished_stage_records(plan):
        return _unfinished_stage_decision(explicit_start, attested_override)

    if state is None:
        return TriageStartDecision(action="inject", reason="no_state_available")

    if _should_defer_for_objective_backlog(plan, state, policy, explicit_start):
        if _is_attested_override(explicit_start, attested_override):
            return TriageStartDecision(action="inject", reason="attested_override")
        return TriageStartDecision(action="defer", reason="objective_backlog_mid_cycle")

    return TriageStartDecision(action="inject", reason="default")


__all__ = ["TriageStartAction", "TriageStartDecision", "decide_triage_start"]
