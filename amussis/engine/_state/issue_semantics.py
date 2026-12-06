"""Canonical work-item taxonomy and semantic helpers.

The definitions live in :mod:`amussis.engine.contracts.issues`; this module
re-exports them so existing callers keep their import path while the codebase
moves to the contract module. New code should import the contract directly.
"""

from __future__ import annotations

from typing import Any, Mapping

from amussis.engine.contracts.issues import (
    ASSESSMENT_REQUEST,
    MECHANICAL_DEFECT,
    REVIEW_CONCERN,
    REVIEW_DEFECT,
    REVIEW_IMPORT_ORIGIN,
    SCAN_ORIGIN,
    SCORING_EXCLUDED_DETECTORS,
    SYNTHETIC_TASK_ORIGIN,
    WORK_ITEM_KINDS,
    WORK_ITEM_ORIGINS,
    WorkItemKind,
    WorkItemOrigin,
    _detail_dict,
    ensure_work_item_semantics,
    infer_work_item_kind,
    infer_work_item_origin,
    normalized_work_item_kind,
    normalized_work_item_origin,
)

SYNTHETIC_PREFIXES = ("triage::", "workflow::", "subjective::", "strategy::")


def is_synthetic_id(issue_id: str) -> bool:
    """Return True when a raw plan ID refers to synthetic queue work."""
    return any(issue_id.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)


def is_defect_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) in {
        MECHANICAL_DEFECT,
        REVIEW_DEFECT,
        REVIEW_CONCERN,
    }


def is_objective_finding(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == MECHANICAL_DEFECT


def is_review_finding(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == REVIEW_DEFECT


def is_concern_finding(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == REVIEW_CONCERN


def is_review_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) in {REVIEW_DEFECT, REVIEW_CONCERN}


def is_triage_finding(issue: Mapping[str, Any]) -> bool:
    return is_defect_work_item(issue)


def is_assessment_request(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == ASSESSMENT_REQUEST


def is_non_objective_issue(issue: Mapping[str, Any]) -> bool:
    return not is_objective_finding(issue)


def counts_toward_objective_backlog(issue: Mapping[str, Any]) -> bool:
    return is_objective_finding(issue)


def is_import_only_issue(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_origin(issue) == REVIEW_IMPORT_ORIGIN


def is_scoring_excluded_detector(detector: object) -> bool:
    detector_name = str(detector or "").strip()
    return detector_name in SCORING_EXCLUDED_DETECTORS


__all__ = [
    "ASSESSMENT_REQUEST",
    "MECHANICAL_DEFECT",
    "REVIEW_CONCERN",
    "REVIEW_DEFECT",
    "REVIEW_IMPORT_ORIGIN",
    "SCAN_ORIGIN",
    "SCORING_EXCLUDED_DETECTORS",
    "SYNTHETIC_PREFIXES",
    "SYNTHETIC_TASK_ORIGIN",
    "counts_toward_objective_backlog",
    "ensure_work_item_semantics",
    "infer_work_item_kind",
    "infer_work_item_origin",
    "is_assessment_request",
    "is_concern_finding",
    "is_defect_work_item",
    "is_import_only_issue",
    "is_non_objective_issue",
    "is_objective_finding",
    "is_review_finding",
    "is_review_work_item",
    "is_scoring_excluded_detector",
    "is_synthetic_id",
    "is_triage_finding",
    "normalized_work_item_kind",
    "normalized_work_item_origin",
    "WORK_ITEM_KINDS",
    "WORK_ITEM_ORIGINS",
]
