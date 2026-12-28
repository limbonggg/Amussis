"""Coarse lifecycle mode + display phase (see lifecycle package for derivation)."""

from __future__ import annotations


from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.semantics import cluster_is_active
from amussis.engine._plan.lifecycle.constants import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    LIFECYCLE_PHASE_EXECUTE,
    LIFECYCLE_PHASE_REVIEW_INITIAL,
    LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
    LIFECYCLE_PHASE_SCAN,
    LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
    LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
)
from amussis.engine._plan.lifecycle.phase import derive_display_phase as _derive_display_phase
from amussis.engine._plan.lifecycle.phase import user_facing_mode
from amussis.engine._plan.lifecycle.signals import LifecycleSignals
from amussis.engine._plan.lifecycle.refresh_markers import (
    current_lifecycle_phase,
    invalidate_postflight_scan,
    mark_postflight_scan_completed,
    mark_subjective_review_completed,
    migrate_legacy_phase,
    postflight_scan_pending,
    carry_forward_subjective_review,
    subjective_review_completed_for_scan,
)
from amussis.engine.contracts.plan_types import EpicTriageMeta, PlanModel
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._plan.schema import live_planned_queue_ids


def _has_triage_queue_entry(queue_order: list) -> bool:
    return any(
        isinstance(issue_id, str) and issue_id.startswith("triage::")
        for issue_id in queue_order
    )


def _triaged_id_set(meta: EpicTriageMeta) -> set[str]:
    return {
        issue_id
        for issue_id in meta.get("triaged_ids", [])
        if isinstance(issue_id, str) and issue_id
    }


def _review_packet_is_open(triaged_ids: set[str], open_ids: set[str]) -> bool:
    return bool(triaged_ids) and bool(open_ids) and open_ids <= triaged_ids


def _is_live_issue_id(issue_id: object, live_ids: set[str]) -> bool:
    return isinstance(issue_id, str) and issue_id in live_ids


def _cluster_references_live_issue(cluster: object, live_ids: set[str]) -> bool:
    if not isinstance(cluster, dict) or not cluster_is_active(cluster):
        return False
    issue_ids = cluster.get("issue_ids")
    if not isinstance(issue_ids, list):
        return False
    return any(_is_live_issue_id(issue_id, live_ids) for issue_id in issue_ids)


def _has_active_cluster_with_live_ids(plan: PlanModel, live_ids: set[str]) -> bool:
    return any(
        _cluster_references_live_issue(cluster, live_ids)
        for cluster in coerce_mapping(plan["clusters"]).values()
    )


def has_live_triaged_execution_board(plan: PlanModel, state: StateModel) -> bool:
    """Return whether completed triage owns a live active review packet."""
    from amussis.engine._plan.policy.stale import open_review_ids

    meta = plan["epic_triage_meta"]
    if not isinstance(meta, dict) or not meta.get("last_completed_at"):
        return False
    if meta.get("triage_stages"):
        return False
    if _has_triage_queue_entry(coerce_sequence(plan["queue_order"])):
        return False

    triaged_ids = _triaged_id_set(meta)
    open_ids = open_review_ids(state)
    if not _review_packet_is_open(triaged_ids, open_ids):
        return False
    live_ids = triaged_ids & open_ids & live_planned_queue_ids(plan)
    if not live_ids:
        return False
    return _has_active_cluster_with_live_ids(plan, live_ids)



def derive_display_phase(
    *,
    has_initial_review: bool,
    has_postflight_assessment: bool,
    has_workflow: bool,
    has_triage: bool,
    has_review_postflight: bool,
    has_execution: bool,
    fresh_boundary: bool,
    prefer_scan: bool,
    has_reassessment_blockers: bool = False,
    has_promoted_execution: bool = False,
) -> str:
    """Return the canonical display phase from normalized boolean signals.

    Keyword shim over :func:`_plan.lifecycle.phase.derive_display_phase`.  The
    derivation itself lives in the lifecycle package now; this
    signature stays because it is the documented public entry point used by
    ``sync/pipeline.py`` and by the phase-derivation tests.
    """
    return _derive_display_phase(
        LifecycleSignals(
            has_initial_review=has_initial_review,
            has_postflight_assessment=has_postflight_assessment,
            has_workflow=has_workflow,
            has_triage=has_triage,
            has_review_postflight=has_review_postflight,
            has_execution=has_execution,
            fresh_boundary=fresh_boundary,
            prefer_scan=prefer_scan,
            has_reassessment_blockers=has_reassessment_blockers,
            has_promoted_execution=has_promoted_execution,
        )
    )



__all__ = [
    "LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT",
    "LIFECYCLE_PHASE_EXECUTE",
    "LIFECYCLE_PHASE_REVIEW_INITIAL",
    "LIFECYCLE_PHASE_REVIEW_POSTFLIGHT",
    "LIFECYCLE_PHASE_SCAN",
    "LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT",
    "LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT",
    "carry_forward_subjective_review",
    "invalidate_postflight_scan",
    "current_lifecycle_phase",
    "derive_display_phase",
    "has_live_triaged_execution_board",
    "mark_postflight_scan_completed",
    "mark_subjective_review_completed",
    "migrate_legacy_phase",
    "postflight_scan_pending",
    "subjective_review_completed_for_scan",
    "user_facing_mode",
]
