"""Sort-key helpers for work queue ranking."""

import logging
from typing import Any, cast

from amussis.base.coercions import coerce_count
from amussis.engine.confidence_order import CONFIDENCE_ORDER
from amussis.engine.plan_state import is_judgment_detector
from amussis.engine.plan_triage import TRIAGE_STAGE_ORDER
from amussis.engine._work_queue.helpers import (
    ACTION_TYPE_PRIORITY,
    detail_dict,
    is_subjective_issue,
    workflow_stage_name,
)
from amussis.engine._work_queue.ranking_output import subjective_score_value
from amussis.engine._work_queue.types import WorkQueueItem

logger = logging.getLogger(__name__)

_RANK_INITIAL_REVIEW = -3
_RANK_WORKFLOW = -2
_RANK_TRIAGE_STAGE = -1
_RANK_CLUSTER = 0
_RANK_ISSUE = 1
_TIER_PLANNED = 0


def _workflow_stage_index(item: WorkQueueItem) -> int:
    raw_index = item.get("stage_index")
    if raw_index is not None:
        if isinstance(raw_index, int):
            return raw_index
        if isinstance(raw_index, str):
            stripped = raw_index.strip()
            if stripped.lstrip("-").isdigit():
                return int(stripped)
        logger.warning("Invalid workflow stage index %r", raw_index)
    return TRIAGE_STAGE_ORDER.get(workflow_stage_name(item).lower(), 0)


def _judgment_preference(item: WorkQueueItem) -> int:
    """Rank judgment detectors ahead of all non-judgment detectors."""
    return 0 if is_judgment_detector(str(item.get("detector", ""))) else 1


def _initial_review_key(item: WorkQueueItem) -> tuple:
    return (
        _RANK_INITIAL_REVIEW,
        0,
        subjective_score_value(item),
        item.get("id", ""),
    )


def _is_initial_review_item(item: WorkQueueItem, kind: str) -> bool:
    return (
        kind == "subjective_dimension" or is_subjective_issue(item)
    ) and bool(item.get("initial_review"))


def _is_subjective_rank_item(item: WorkQueueItem, kind: str) -> bool:
    return (
        kind == "subjective_dimension"
        or bool(item.get("is_subjective"))
        or is_subjective_issue(item)
    )


def _workflow_stage_key(item: WorkQueueItem) -> tuple:
    blocked_penalty = 1 if item.get("is_blocked") else 0
    stage_index = _workflow_stage_index(item)
    return (_RANK_TRIAGE_STAGE, blocked_penalty, stage_index, item.get("id", ""))


def _cluster_key(item: WorkQueueItem) -> tuple:
    action_pri = ACTION_TYPE_PRIORITY.get(
        item.get("action_type", "manual_fix"), 3
    )
    return (
        _RANK_CLUSTER,
        action_pri,
        -int(cast(int, item.get("member_count", 0))),
        item.get("id", ""),
    )


def _subjective_issue_key(item: WorkQueueItem) -> tuple:
    impact = item.get("estimated_impact", 0.0)
    return (
        _RANK_ISSUE,
        _judgment_preference(item),
        -impact,
        subjective_score_value(item),
        0,
        0,
        item.get("id", ""),
    )


def _mechanical_issue_key(item: WorkQueueItem) -> tuple:
    impact = item.get("estimated_impact", 0.0)
    detail = detail_dict(item)
    review_weight = float(item.get("review_weight", 0.0) or 0.0)
    return (
        _RANK_ISSUE,
        _judgment_preference(item),
        -impact,
        CONFIDENCE_ORDER.get(item.get("confidence", "low"), 9),
        -review_weight,
        -(coerce_count(detail.get("count")) or 0),
        item.get("id", ""),
    )


def _natural_sort_key(item: WorkQueueItem) -> tuple:
    """Compute natural (non-plan-aware) ranking for queue items."""
    kind = item.get("kind", "issue")

    if _is_initial_review_item(item, kind):
        return _initial_review_key(item)
    if kind == "workflow_stage":
        return _workflow_stage_key(item)
    if kind == "workflow_action":
        return (_RANK_WORKFLOW, 0, 0, item.get("id", ""))
    if kind == "cluster":
        return _cluster_key(item)
    if _is_subjective_rank_item(item, kind):
        return _subjective_issue_key(item)
    return _mechanical_issue_key(item)


def _planned_sort_key(item: WorkQueueItem, plan_pos: Any) -> tuple[Any, ...]:
    if item.get("kind", "issue") == "workflow_stage":
        blocked = 1 if item.get("is_blocked") else 0
        stage_idx = _workflow_stage_index(item)
        return (_TIER_PLANNED, plan_pos, blocked, stage_idx, item.get("id", ""))
    return (_TIER_PLANNED, 0, plan_pos, item.get("id", ""))


__all__ = [
    "_initial_review_key",
    "_natural_sort_key",
    "_planned_sort_key",
]
