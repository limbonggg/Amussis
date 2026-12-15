"""Ranking and grouping helpers for work queue selection."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_text
from amussis.base.enums import Status
from amussis.base.git_churn import collect_file_churn
from amussis.base.project_root import get_project_root
from amussis.base.registry import DETECTORS
from amussis.base.text_utils import slugify
from amussis.engine.plan_triage import TRIAGE_STAGE_ORDER
from amussis.engine.plan_state import is_judgment_detector
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.results.impact import get_dimension_for_detector
from amussis.engine._state.filtering import path_scoped_issues
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.confidence_order import CONFIDENCE_ORDER
from amussis.engine._work_queue.behavioral import behavioral_multiplier
from amussis.engine._work_queue.helpers import (
    ACTION_TYPE_PRIORITY,
    detail_dict,
    is_review_issue,
    is_subjective_issue,
    primary_command_for_issue,
    review_issue_weight,
    scope_matches,
    status_matches,
    supported_fixers_for_item,
    workflow_stage_name,
)
from amussis.engine._work_queue.ranking_output import (
    group_queue_items,
    item_explain,
    subjective_score_value,
)
from amussis.engine._work_queue.synthetic import subjective_strict_scores
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.zones import should_skip_detector_in_zone

logger = logging.getLogger(__name__)

_TIER_PLANNED = 0
_TIER_EXISTING = 1
_TIER_NEW = 2

_RANK_INITIAL_REVIEW = -3
_RANK_WORKFLOW = -2
_RANK_TRIAGE_STAGE = -1
_RANK_CLUSTER = 0
_RANK_ISSUE = 1

def _item_file_path(item: WorkQueueItem) -> str:
    """Project-relative file for a queue item, detail spelling first."""
    detail_file = coerce_text(detail_dict(item).get("file"))
    if detail_file:
        return detail_file
    return coerce_text(item.get("file"))


def _count_issues_per_file(
    items: Iterable[WorkQueueItem],
) -> dict[str, int]:
    """Open-issue density per file, counting cluster members once each."""
    counts: dict[str, int] = {}
    for item in items:
        files = [_item_file_path(item)]
        members = item.get("members")
        if isinstance(members, list):
            files.extend(_item_file_path(member) for member in members)
        for file in files:
            if file:
                normalized = file.replace("\\", "/")
                counts[normalized] = counts.get(normalized, 0) + 1
    return counts


def _hotspot_multipliers(
    items: Iterable[WorkQueueItem],
    churn: Mapping[str, int],
) -> dict[str, float]:
    """Per-file behavioral multipliers, computed once per distinct file."""
    issue_counts = _count_issues_per_file(items)
    multipliers: dict[str, float] = {}
    for item in items:
        file = _item_file_path(item)
        if not file:
            continue
        normalized = file.replace("\\", "/")
        if normalized not in multipliers:
            multipliers[normalized] = behavioral_multiplier(
                normalized, churn, issue_counts
            )
    return multipliers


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


def enrich_with_impact(
    items: list[WorkQueueItem],
    dimension_scores: dict[str, Any],
    *,
    project_root: Path | str | None = None,
) -> None:
    """Stamp ``estimated_impact`` on each item based on dimension-level headroom.

    Impact = ``overall_per_point * headroom`` where headroom = ``100 - score``.
    Items in dimensions with more score headroom sort first. File-scoped
    items in behavioral hotspots (recent git churn × open-issue density)
    are boosted by up to 1.5x and carry ``behavioral_hotspot`` metadata;
    the boost changes queue order only, never scores.
    """
    if not dimension_scores:
        for item in items:
            item["estimated_impact"] = 0.0
        return

    churn = collect_file_churn(get_project_root(project_root=project_root))
    hotspot_multipliers = _hotspot_multipliers(items, churn) if churn else {}

    breakdown = compute_health_breakdown(dimension_scores, score_key="strict")
    entries = breakdown.get("entries", [])

    dim_impact: dict[str, dict[str, float]] = {}
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        per_point = float(entry.get("overall_per_point", 0.0))
        score = float(entry.get("score", 0.0))
        headroom = 100.0 - score
        dim_impact[name.lower()] = {"per_point": per_point, "headroom": headroom}

    # Register dimension-key aliases so canonical assessment requests
    # (which carry detail["dimension"], not the display name) resolve.
    from amussis.engine.scorecard.projection import all_subjective_entries

    for projected in all_subjective_entries({"dimension_scores": dimension_scores}):
        entry_name = str(projected.get("name", "")).strip().lower()
        target = dim_impact.get(entry_name)
        if target is None:
            continue
        raw_cli_keys = projected.get("cli_keys")
        cli_keys: list[Any] = raw_cli_keys if isinstance(raw_cli_keys, list) else []
        for alias in (
            str(projected.get("dimension_key", "")).strip().lower(),
            *[str(k).strip().lower() for k in cli_keys],
        ):
            if alias:
                dim_impact.setdefault(alias, target)

    for item in items:
        impact = _compute_item_impact(item, dim_impact, get_dimension_for_detector)
        multiplier = 1.0
        file = _item_file_path(item)
        if file and hotspot_multipliers:
            multiplier = hotspot_multipliers.get(file.replace("\\", "/"), 1.0)
        if multiplier > 1.0:
            impact *= multiplier
            item["behavioral_hotspot"] = round(multiplier, 3)
        item["estimated_impact"] = impact


def _compute_item_impact(
    item: WorkQueueItem,
    dim_impact: dict[str, dict[str, float]],
    get_dimension_for_detector,
) -> float:
    """Compute impact value for a single queue item."""
    kind = item.get("kind", "issue")

    if kind == "subjective_dimension" or item.get("is_subjective") or is_subjective_issue(item):
        detail = detail_dict(item)
        dim_name = str(detail.get("dimension_name", "")).strip()
        entry = dim_impact.get(dim_name.lower()) if dim_name else None
        if entry is None:
            # Canonical assessment requests carry the dimension key,
            # not the display name; enrich_with_impact registers aliases.
            dim_key = str(detail.get("dimension", "")).strip().lower()
            if dim_key:
                entry = dim_impact.get(dim_key)
        if entry:
            return entry["per_point"] * entry["headroom"]
        return 0.0

    detector = item.get("detector", "")
    if detector:
        dimension = get_dimension_for_detector(detector)
        if dimension:
            entry = dim_impact.get(dimension.name.lower())
            if entry:
                return entry["per_point"] * entry["headroom"]

    return 0.0


def build_issue_items(
    state: StateModel,
    *,
    scan_path: str | None,
    status_filter: str,
    scope: str | None,
    chronic: bool,
    forced_ids: set[str] | None = None,
) -> list[WorkQueueItem]:
    scoped = path_scoped_issues((work_items_of(state) or coerce_mapping(state.get("issues"))), scan_path)
    subjective_scores = subjective_strict_scores(state)
    out: list[WorkQueueItem] = []
    forced_ids = forced_ids or set()

    for issue_id, issue in scoped.items():
        if issue.get("suppressed"):
            continue
        if not status_matches(issue.get("status", Status.OPEN), status_filter):
            continue
        if should_skip_detector_in_zone(issue.get("zone"), issue.get("detector")):
            continue
        if chronic and not (
            issue.get("status") == Status.OPEN and issue.get("reopen_count", 0) >= 2
        ):
            continue

        detector = issue.get("detector", "")
        meta = DETECTORS.get(detector)
        if issue_id not in forced_ids and meta and meta.standalone_threshold:
            threshold_rank = CONFIDENCE_ORDER.get(meta.standalone_threshold, 9)
            issue_rank = CONFIDENCE_ORDER.get(issue.get("confidence", "low"), 9)
            if issue_rank > threshold_rank:
                continue

        item = cast(WorkQueueItem, dict(issue))
        item["id"] = issue_id
        item["kind"] = "issue"
        item["action_type"] = meta.action_type if meta is not None else "manual_fix"
        item["is_review"] = is_review_issue(item)
        item["is_subjective"] = is_subjective_issue(item)
        item["review_weight"] = (
            review_issue_weight(item) if item["is_review"] else None
        )
        subjective_score = None
        if item["is_subjective"]:
            detail = detail_dict(issue)
            dim_name = detail.get("dimension_name", "")
            dim_key = detail.get("dimension", "") or slugify(dim_name)
            subjective_score = subjective_scores.get(
                dim_key, subjective_scores.get(dim_name.lower(), 100.0)
            )
        item["subjective_score"] = subjective_score
        supported_fixers = supported_fixers_for_item(state, item)
        item["primary_command"] = primary_command_for_issue(
            item,
            supported_fixers=supported_fixers,
        )
        if (
            item["action_type"] == "auto_fix"
            and not item["primary_command"].startswith("amussis autofix ")
        ):
            item["action_type"] = "manual_fix"

        if not scope_matches(item, scope):
            continue
        out.append(item)

    return out


def _judgment_preference(item: WorkQueueItem) -> int:
    """Rank judgment detectors ahead of all non-judgment detectors."""
    return 0 if is_judgment_detector(str(item.get("detector", ""))) else 1


def _natural_sort_key(item: WorkQueueItem) -> tuple:
    """Compute natural (non-plan-aware) ranking for queue items."""
    kind = item.get("kind", "issue")

    if (
        kind == "subjective_dimension" or is_subjective_issue(item)
    ) and item.get("initial_review"):
        return (_RANK_INITIAL_REVIEW, 0, subjective_score_value(item), item.get("id", ""))

    if kind == "workflow_stage":
        blocked_penalty = 1 if item.get("is_blocked") else 0
        stage_index = _workflow_stage_index(item)
        return (_RANK_TRIAGE_STAGE, blocked_penalty, stage_index, item.get("id", ""))

    if kind == "workflow_action":
        return (_RANK_WORKFLOW, 0, 0, item.get("id", ""))

    if kind == "cluster":
        action_pri = ACTION_TYPE_PRIORITY.get(
            item.get("action_type", "manual_fix"), 3
        )
        return (
            _RANK_CLUSTER,
            action_pri,
            -int(cast(int, item.get("member_count", 0))),
            item.get("id", ""),
        )

    impact = item.get("estimated_impact", 0.0)

    if kind == "subjective_dimension" or item.get("is_subjective") or is_subjective_issue(item):
        return (
            _RANK_ISSUE,
            _judgment_preference(item),
            -impact,
            subjective_score_value(item),
            0,
            0,
            item.get("id", ""),
        )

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


def item_sort_key(item: WorkQueueItem) -> tuple[Any, ...]:
    """Unified sort key: plan position first, then natural ranking.

    When ``_plan_position`` is stamped (by :func:`stamp_plan_sort_keys`),
    planned items sort first in plan order, then existing items by natural
    ranking, then newly-discovered items by natural ranking.

    When no plan fields are stamped, falls back to pure natural ranking.
    """
    # Initial-review canonical requests lead the queue on a fresh
    # boundary, ahead of plan-positioned objectives: they are owed
    # before execution begins, and carry no queue_order position.
    if is_subjective_issue(item) and item.get("initial_review"):
        return (
            _RANK_INITIAL_REVIEW,
            0,
            subjective_score_value(item),
            item.get("id", ""),
        )

    plan_pos = item.get("_plan_position")

    if plan_pos is not None:
        kind = item.get("kind", "issue")
        if kind == "workflow_stage":
            blocked = 1 if item.get("is_blocked") else 0
            stage_idx = _workflow_stage_index(item)
            return (_TIER_PLANNED, plan_pos, blocked, stage_idx, item.get("id", ""))
        return (_TIER_PLANNED, 0, plan_pos, item.get("id", ""))

    is_new = item.get("_is_new", False)
    group = _TIER_NEW if is_new else _TIER_EXISTING
    return (group, *_natural_sort_key(item))


__all__ = [
    "build_issue_items",
    "enrich_with_impact",
    "item_explain",
    "item_sort_key",
    "subjective_score_value",
    "group_queue_items",
]
