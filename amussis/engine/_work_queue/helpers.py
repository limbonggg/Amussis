"""Predicates and small utilities for work queue items."""

from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.enums import issue_status_tokens
from amussis.base.registry import DETECTORS, DetectorMeta
from amussis.base.shell_quoting import quote_shell_arg
from amussis.engine.plan_state import ACTION_TYPE_AUTO_FIX, is_triage_id
from amussis.engine.contracts.issues import (
    is_assessment_request,
    is_review_defect_work_item,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._work_queue.types import WorkQueueItem

_OCCURRENCE_SUFFIX_RE = re.compile(r"#\d+$")

ALL_STATUSES = set(issue_status_tokens(include_all=True))
ACTION_TYPE_PRIORITY = {"auto_fix": 0, "refactor": 1, "manual_fix": 2, "reorganize": 3}
ATTEST_EXAMPLE = (
    "State what you changed or why this disposition is right."
)


def detail_dict(item: WorkQueueItem | dict[str, Any]) -> dict[str, Any]:
    """Return issue detail as a dict; tolerate legacy/non-dict payloads."""
    detail = item.get("detail")
    return detail if isinstance(detail, dict) else {}


def status_matches(item_status: str, status_filter: str) -> bool:
    return status_filter == "all" or item_status == status_filter


def is_subjective_issue(item: WorkQueueItem | dict[str, Any]) -> bool:
    return is_assessment_request(item)


def is_review_issue(item: WorkQueueItem | dict[str, Any]) -> bool:
    return is_review_defect_work_item(item)


def is_subjective_queue_item(item: WorkQueueItem | dict[str, Any]) -> bool:
    """True for subjective work items, including collapsed subjective clusters."""
    if item.get("kind") == "subjective_dimension":
        return True
    if is_assessment_request(item):
        return True
    if item.get("kind") == "cluster":
        members = cast(list[WorkQueueItem], item.get("members", []))
        return bool(members) and all(is_subjective_queue_item(m) for m in members)
    return False


def is_auto_fix_item(item: WorkQueueItem | dict[str, Any]) -> bool:
    """Return True when a queue item semantically represents auto-fix work."""
    action_type = str(item.get("action_type") or "").strip()
    if action_type:
        return action_type == ACTION_TYPE_AUTO_FIX
    command = str(item.get("primary_command") or "").strip()
    return command.startswith("amussis autofix ") and "--dry-run" in command


def review_issue_weight(item: WorkQueueItem | dict[str, Any]) -> float:
    """Return review issue weight aligned with issues list ordering."""
    confidence = str(item.get("confidence", "low")).lower()
    weight_by_confidence = {
        "high": 1.0,
        "medium": 0.7,
        "low": 0.3,
    }
    weight = weight_by_confidence.get(confidence, 0.3)
    if detail_dict(item).get("holistic"):
        weight *= 10.0
    return float(weight)


def _glob_scope_matches(scope: str, candidates: tuple[str, ...]) -> bool:
    return any(fnmatch(candidate, scope) for candidate in candidates)


def _subjective_scope_matches(
    lowered: str, item_id: str, dimension: str, summary: str
) -> bool:
    return (
        lowered in item_id.lower()
        or lowered in dimension.lower()
        or lowered in summary.lower()
    )


def _hash_scope_matches(lowered: str, item_id: str) -> bool:
    return (
        item_id.lower().endswith("::" + lowered)
        or _OCCURRENCE_SUFFIX_RE.sub("", item_id.rsplit("::", 1)[-1]).lower()
        == lowered
    )


def _path_scope_matches(scope: str, detector: str, filepath: str) -> bool:
    return (
        detector == scope
        or filepath == scope
        or filepath.startswith(scope.rstrip("/") + "/")
    )


def scope_matches(item: WorkQueueItem | dict[str, Any], scope: str | None) -> bool:
    """Apply show-style pattern matching against a queue item."""
    if not scope:
        return True

    item_id = coerce_text(item.get("id"))
    detector = coerce_text(item.get("detector"))
    filepath = coerce_text(item.get("file"))
    summary = coerce_text(item.get("summary"))
    dimension = coerce_text(detail_dict(item).get("dimension_name"))
    kind = coerce_text(item.get("kind"))

    if "*" in scope:
        return _glob_scope_matches(
            scope, (item_id, filepath, detector, dimension, summary)
        )
    if "::" in scope:
        return item_id.startswith(scope)

    lowered = scope.lower()
    if kind == "subjective_dimension":
        return _subjective_scope_matches(lowered, item_id, dimension, summary)
    if len(lowered) >= 8 and re.fullmatch(r"[0-9a-f]+", lowered):
        return _hash_scope_matches(lowered, item_id)
    return _path_scope_matches(scope, detector, filepath)


def workflow_stage_name(item: WorkQueueItem | dict[str, Any]) -> str:
    """Resolve the triage stage name from an item, with fallbacks."""
    stage_name = str(item.get("stage_name", "")).strip()
    if stage_name:
        return stage_name

    stage_name = str(detail_dict(item).get("stage", "")).strip()
    if stage_name:
        return stage_name

    item_id = str(item.get("id", "")).strip()
    if is_triage_id(item_id):
        return item_id.split("::", 1)[1]
    return ""


def supported_fixers_for_item(
    state: StateModel, item: WorkQueueItem
) -> set[str] | None:
    """Return supported fixers for an item's language when known."""
    lang = str(item.get("lang", "") or "").strip()
    if not lang:
        return None

    caps_obj = state.get("lang_capabilities")
    if not isinstance(caps_obj, dict):
        return None
    lang_caps_obj = caps_obj.get(lang)
    if not isinstance(lang_caps_obj, dict):
        return None

    fixers = lang_caps_obj.get("fixers")
    if not isinstance(fixers, list):
        return None
    return {fixer for fixer in fixers if isinstance(fixer, str)}


def _available_autofixers(
    item: WorkQueueItem,
    meta: DetectorMeta | None,
    supported_fixers: set[str] | None,
) -> list[str]:
    if meta is None or meta.action_type != "auto_fix" or not meta.fixers:
        return []
    return [
        fixer
        for fixer in meta.fixers
        if supported_fixers is not None
        and fixer in supported_fixers
        and fixer_matches_issue(item, fixer)
    ]


def _assessment_primary_command(item: WorkQueueItem) -> str | None:
    if not is_assessment_request(item):
        return None
    dim_key = (coerce_mapping(item.get("detail"))).get("dimension", "")
    if dim_key:
        return (
            "amussis review --prepare --dimensions "
            f"{quote_shell_arg(str(dim_key))}"
        )
    return "amussis review --prepare"


def primary_command_for_issue(
    item: WorkQueueItem, *, supported_fixers: set[str] | None = None
) -> str:
    detector = item.get("detector", "")
    available_fixers = _available_autofixers(
        item, DETECTORS.get(detector), supported_fixers
    )
    if available_fixers:
        return f"amussis autofix {available_fixers[0]} --dry-run"
    assessment_command = _assessment_primary_command(item)
    if assessment_command is not None:
        return assessment_command
    item_id = quote_shell_arg(str(item.get("id", "")))
    return (
        f"amussis plan resolve {item_id} "
        '--note "<what you did>" --confirm'
    )


def fixer_matches_issue(item: WorkQueueItem | dict[str, Any], fixer: str) -> bool:
    """Return whether detector metadata assigns this fixer to this issue subtype."""
    detector = item.get("detector", "")
    meta = DETECTORS.get(detector)
    if meta is None:
        return False
    detail_match = next(
        (
            (detail_key, expected_value)
            for candidate_fixer, detail_key, expected_value in meta.fixer_detail_matches
            if candidate_fixer == fixer
        ),
        None,
    )
    if detail_match is None:
        return fixer in meta.fixers
    detail = detail_dict(item)
    return detail.get(detail_match[0]) == detail_match[1]


__all__ = [
    "ALL_STATUSES",
    "ATTEST_EXAMPLE",
    "detail_dict",
    "fixer_matches_issue",
    "is_auto_fix_item",
    "is_review_issue",
    "is_subjective_issue",
    "is_subjective_queue_item",
    "primary_command_for_issue",
    "review_issue_weight",
    "scope_matches",
    "status_matches",
    "supported_fixers_for_item",
    "workflow_stage_name",
]
