"""Retire subjective dimensions from the plan queue.

Dimensions surface through status/score and canonical
``subjective_review::`` assessment requests in state; they complete by
re-review import. This module only prunes retired ``subjective::*``
rows and exposes the current dimension id sets for phase gating.
"""

from __future__ import annotations

from typing import Any, cast

from amussis.base.coercions import coerce_mapping
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.engine._plan.schema.constants import SUBJECTIVE_PREFIX, QueueSyncResult
from amussis.engine._plan.policy import stale as stale_policy_mod
from amussis.engine._plan.policy.subjective import SubjectiveVisibility
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine.contracts.state_types import StateModel



_DEFER_META_KEY = "subjective_defer_meta"
_DEFER_IDS_FIELD = "deferred_review_ids"
_FORCE_IDS_KEY = "force_visible_ids"


def current_unscored_ids(state: StateModel) -> set[str]:
    """Return the set of ``subjective::<slug>`` IDs that are currently unscored (placeholder).

    Checks ``subjective_assessments`` first; when that dict is empty
    (common before any reviews have been run), falls through to
    ``dimension_scores`` which carries placeholder metadata from scan.
    """
    return stale_policy_mod.current_unscored_ids(
        state,
        subjective_prefix=SUBJECTIVE_PREFIX,
    )


def current_stale_ids(state: StateModel) -> set[str]:
    """Return ``subjective::<slug>`` IDs whose assessments are currently stale.

    Staleness is scan-age based: the assessment predates the last reset
    boundary, so a fresh review is owed before the score can be trusted.
    """
    return stale_policy_mod.current_stale_ids(
        state,
        subjective_prefix=SUBJECTIVE_PREFIX,
    )


def current_under_target_ids(
    state: StateModel,
    *,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
) -> set[str]:
    """Return ``subjective::<slug>`` IDs that are under target but not stale or unscored.

    These are dimensions whose assessment is still current (not needing refresh)
    but whose score hasn't reached the target yet.
    """
    return stale_policy_mod.current_under_target_ids(
        state,
        target_strict=target_strict,
        subjective_prefix=SUBJECTIVE_PREFIX,
    )


def _prune_subjective_ids(
    order: list[str],
    *,
    keep_ids: set[str],
    pruned: list[str],
) -> None:
    """Remove subjective IDs from *order* that are not in *keep_ids*, appending removed to *pruned*."""
    to_remove = [
        fid for fid in order
        if fid.startswith(SUBJECTIVE_PREFIX)
        and fid not in keep_ids
    ]
    for fid in to_remove:
        order.remove(fid)
        pruned.append(fid)


def _skipped_subjective_ids(plan: PlanModel) -> set[str]:
    """Return subjective IDs that are currently skipped in the plan."""
    skipped = coerce_mapping(plan["skipped"])
    return {
        str(fid)
        for fid in skipped
        if isinstance(fid, str) and fid.startswith(SUBJECTIVE_PREFIX)
    }


def _prune_skipped_subjective_ids(
    order: list[str],
    *,
    skipped_ids: set[str],
    pruned: list[str],
) -> None:
    """Repair invalid overlap by removing skipped subjective IDs from queue order."""
    if not skipped_ids:
        return
    to_remove = [fid for fid in order if fid in skipped_ids]
    for fid in to_remove:
        order.remove(fid)
        pruned.append(fid)


def _clear_defer_meta(plan: PlanModel) -> None:
    cast(dict[str, Any], plan).pop(_DEFER_META_KEY, None)


def sync_subjective_dimensions(
    plan: PlanModel,
    state: StateModel,
    *,
    policy: SubjectiveVisibility | None = None,
) -> QueueSyncResult:
    """Retire synthetic subjective dimension rows from the plan queue.

    Subjective dimensions no longer occupy ``queue_order``: health is
    visible in status/score and canonical ``subjective_review::`` requests
    in state, and a dimension completes by re-review import. This sync
    only prunes retired ``subjective::*`` rows (and their skip/promotion
    residue) so those ids can never reappear as resolvable queue work.
    The deferral meta that paced under-target re-review is dropped with
    them; visibility policy still computes the id sets for phase gating.
    """
    ensure_plan_defaults(plan)
    result = QueueSyncResult()
    order: list[str] = plan["queue_order"]
    _clear_defer_meta(plan)
    _prune_skipped_subjective_ids(
        order,
        skipped_ids=_skipped_subjective_ids(plan),
        pruned=result.pruned,
    )
    _prune_subjective_ids(order, keep_ids=set(), pruned=result.pruned)
    if result.pruned:
        pruned_set = set(result.pruned)
        promoted = plan.get("promoted_ids")
        if isinstance(promoted, list):
            plan["promoted_ids"] = [
                issue_id for issue_id in promoted if issue_id not in pruned_set
            ]
    return result


__all__ = [
    "current_under_target_ids",
    "current_unscored_ids",
    "sync_subjective_dimensions",
]
