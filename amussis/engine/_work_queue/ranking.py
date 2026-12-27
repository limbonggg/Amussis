"""Ranking and grouping helpers for work queue selection."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.enums import Status
from amussis.base.git_churn import collect_file_churn
from amussis.base.project_root import get_project_root
from amussis.base.registry import DETECTORS
from amussis.base.text_utils import slugify
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.results.impact import get_dimension_for_detector
from amussis.engine._state.filtering import path_scoped_issues
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.confidence_order import CONFIDENCE_ORDER
from amussis.engine._work_queue.behavioral import behavioral_multiplier
from amussis.engine._work_queue.helpers import (
    detail_dict,
    is_review_issue,
    is_subjective_issue,
    primary_command_for_issue,
    review_issue_weight,
    scope_matches,
    status_matches,
    supported_fixers_for_item,
)
from amussis.engine._work_queue.ranking_output import (
    group_queue_items,
    item_explain,
    subjective_score_value,
)
from amussis.engine._work_queue.ranking_sort import (
    _initial_review_key,
    _natural_sort_key,
    _planned_sort_key,
)
from amussis.engine._work_queue.synthetic import subjective_strict_scores
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.zones import should_skip_detector_in_zone

_TIER_EXISTING = 1
_TIER_NEW = 2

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


def _dimension_impact_map(
    dimension_scores: dict[str, Any],
) -> dict[str, dict[str, float]]:
    """Map lowercased dimension names and aliases to headroom impact data."""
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

    _register_dimension_aliases(dim_impact, dimension_scores)
    return dim_impact


def _register_dimension_aliases(
    dim_impact: dict[str, dict[str, float]],
    dimension_scores: dict[str, Any],
) -> None:
    """Register dimension-key aliases so canonical assessment requests resolve.

    Canonical assessment requests carry ``detail["dimension"]`` rather than
    the display name, so aliases map back to the display-name entry.
    """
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


def _apply_item_impact(
    item: WorkQueueItem,
    dim_impact: dict[str, dict[str, float]],
    hotspot_multipliers: Mapping[str, float],
) -> None:
    impact = _compute_item_impact(item, dim_impact, get_dimension_for_detector)
    multiplier = 1.0
    file = _item_file_path(item)
    if file and hotspot_multipliers:
        multiplier = hotspot_multipliers.get(file.replace("\\", "/"), 1.0)
    if multiplier > 1.0:
        impact *= multiplier
        item["behavioral_hotspot"] = round(multiplier, 3)
    item["estimated_impact"] = impact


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
    dim_impact = _dimension_impact_map(dimension_scores)

    for item in items:
        _apply_item_impact(item, dim_impact, hotspot_multipliers)


def _subjective_dimension_impact(
    item: WorkQueueItem,
    dim_impact: dict[str, dict[str, float]],
) -> float:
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


def _detector_impact(
    item: WorkQueueItem,
    dim_impact: dict[str, dict[str, float]],
    get_dimension_for_detector: Callable[[str], Any],
) -> float:
    detector = item.get("detector", "")
    if not detector:
        return 0.0
    dimension = get_dimension_for_detector(detector)
    if not dimension:
        return 0.0
    entry = dim_impact.get(dimension.name.lower())
    if entry:
        return entry["per_point"] * entry["headroom"]
    return 0.0


def _compute_item_impact(
    item: WorkQueueItem,
    dim_impact: dict[str, dict[str, float]],
    get_dimension_for_detector: Callable[[str], Any],
) -> float:
    """Compute impact value for a single queue item."""
    kind = item.get("kind", "issue")

    if (
        kind == "subjective_dimension"
        or item.get("is_subjective")
        or is_subjective_issue(item)
    ):
        return _subjective_dimension_impact(item, dim_impact)
    return _detector_impact(item, dim_impact, get_dimension_for_detector)


def _is_chronic_open(issue: Mapping[str, Any]) -> bool:
    return issue.get("status") == Status.OPEN and issue.get("reopen_count", 0) >= 2


def _issue_passes_basic_filters(
    issue: Mapping[str, Any],
    *,
    status_filter: str,
    chronic: bool,
) -> bool:
    if issue.get("suppressed"):
        return False
    if not status_matches(issue.get("status", Status.OPEN), status_filter):
        return False
    if should_skip_detector_in_zone(issue.get("zone"), issue.get("detector")):
        return False
    if chronic and not _is_chronic_open(issue):
        return False
    return True


def _passes_standalone_threshold(
    issue_id: str,
    issue: Mapping[str, Any],
    meta: Any,
    forced_ids: set[str],
) -> bool:
    if issue_id in forced_ids or meta is None or not meta.standalone_threshold:
        return True
    threshold_rank = CONFIDENCE_ORDER.get(meta.standalone_threshold, 9)
    issue_rank = CONFIDENCE_ORDER.get(issue.get("confidence", "low"), 9)
    return issue_rank <= threshold_rank


def _issue_subjective_score(
    item: WorkQueueItem,
    subjective_scores: Mapping[str, float],
) -> float | None:
    if not item.get("is_subjective"):
        return None
    detail = detail_dict(item)
    dim_name = detail.get("dimension_name", "")
    dim_key = detail.get("dimension", "") or slugify(dim_name)
    return subjective_scores.get(
        dim_key, subjective_scores.get(dim_name.lower(), 100.0)
    )


def _build_issue_item(
    state: StateModel,
    issue_id: str,
    issue: Mapping[str, Any],
    meta: Any,
    subjective_scores: Mapping[str, float],
) -> WorkQueueItem:
    item = cast(WorkQueueItem, dict(issue))
    item["id"] = issue_id
    item["kind"] = "issue"
    item["action_type"] = meta.action_type if meta is not None else "manual_fix"
    item["is_review"] = is_review_issue(item)
    item["is_subjective"] = is_subjective_issue(item)
    item["review_weight"] = (
        review_issue_weight(item) if item["is_review"] else None
    )
    item["subjective_score"] = _issue_subjective_score(item, subjective_scores)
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
    return item


def build_issue_items(
    state: StateModel,
    *,
    scan_path: str | None,
    status_filter: str,
    scope: str | None,
    chronic: bool,
    forced_ids: set[str] | None = None,
) -> list[WorkQueueItem]:
    scoped = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))),
        scan_path,
    )
    subjective_scores = subjective_strict_scores(state)
    out: list[WorkQueueItem] = []
    forced = forced_ids or set()

    for issue_id, issue in scoped.items():
        if not _issue_passes_basic_filters(
            issue, status_filter=status_filter, chronic=chronic
        ):
            continue
        meta = DETECTORS.get(issue.get("detector", ""))
        if not _passes_standalone_threshold(issue_id, issue, meta, forced):
            continue
        item = _build_issue_item(state, issue_id, issue, meta, subjective_scores)
        if not scope_matches(item, scope):
            continue
        out.append(item)

    return out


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
        return _initial_review_key(item)

    plan_pos = item.get("_plan_position")

    if plan_pos is not None:
        return _planned_sort_key(item, plan_pos)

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
