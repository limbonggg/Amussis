"""Pure decision core for merging conceptually duplicate review issues."""

from __future__ import annotations

import argparse
import re
from typing import Any, TypedDict

from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import UsageError
from amussis.intelligence.review.issue_merge import (
    merge_list_fields,
    normalize_word_set,
    pick_longer_text,
    track_merged_from,
)

class ResolutionAttestationPayload(TypedDict, total=False):
    """Resolution metadata attached to auto-resolved duplicate issues."""

    kind: str
    text: str
    attested_at: str
    scan_verified: bool
    merged_into: str

class ReviewIssueDetailPayload(TypedDict, total=False):
    """Issue detail fields used by conceptual merge logic."""

    holistic: bool
    dimension: str
    related_files: list[str]
    evidence: list[str]
    suggestion: str
    merged_from: list[str]
    concern_verdict: str
    merged_at: str

class ReviewIssueStatePayload(TypedDict, total=False):
    """Open review issue contract used during merge grouping and resolution."""

    id: str
    detector: str
    summary: str
    detail: ReviewIssueDetailPayload
    status: str
    resolved_at: str
    note: str
    origin: str
    resolution_attestation: ResolutionAttestationPayload | dict[str, Any]

def _summary_similarity(a: str, b: str) -> float:
    left = normalize_word_set(a)
    right = normalize_word_set(b)
    if not left or not right:
        return 0.0
    overlap = len(left & right)
    union = len(left | right)
    return float(overlap) / float(union) if union else 0.0

_HEX8_RE = re.compile(r"^[0-9a-f]{8}$")

def _parse_holistic_identifier(issue_id: str) -> str:
    parts = [part for part in str(issue_id).split("::") if part]
    if len(parts) < 5 or parts[0] != "review" or parts[2] != "holistic":
        return ""
    tail = parts[4:]
    if len(tail) > 1 and _HEX8_RE.match(tail[-1]):
        tail = tail[:-1]
    candidate = "::".join(tail).strip()
    if not candidate or candidate in {"holistic", "changed", "stale", "unreviewed"}:
        return ""
    return candidate

def _related_files_set(issue: ReviewIssueStatePayload) -> set[str]:
    related = coerce_mapping(issue.get("detail")).get("related_files", [])
    if not isinstance(related, list):
        return set()
    return {str(path).strip() for path in related if str(path).strip()}

def _same_issue_concept(
    left: ReviewIssueStatePayload,
    right: ReviewIssueStatePayload,
    *,
    similarity_threshold: float,
) -> bool:
    left_detail = coerce_mapping(left.get("detail"))
    right_detail = coerce_mapping(right.get("detail"))
    if left_detail.get("dimension") != right_detail.get("dimension"):
        return False

    left_summary = str(left.get("summary", "")).strip()
    right_summary = str(right.get("summary", "")).strip()
    similarity = _summary_similarity(left_summary, right_summary)

    left_files = _related_files_set(left)
    right_files = _related_files_set(right)
    files_overlap = not left_files or not right_files or bool(left_files & right_files)

    left_identifier = _parse_holistic_identifier(left.get("id", ""))
    right_identifier = _parse_holistic_identifier(right.get("id", ""))
    if left_identifier and right_identifier and left_identifier == right_identifier:
        return similarity >= 0.3 or files_overlap

    return similarity >= similarity_threshold and files_overlap

def merge_groups(
    open_holistic: list[ReviewIssueStatePayload],
    *,
    similarity_threshold: float,
) -> list[list[ReviewIssueStatePayload]]:
    consumed: set[str] = set()
    merge_groups: list[list[ReviewIssueStatePayload]] = []
    for candidate in open_holistic:
        candidate_id = candidate.get("id", "")
        if not candidate_id or candidate_id in consumed:
            continue
        group = [candidate]
        consumed.add(candidate_id)
        for other in open_holistic:
            other_id = other.get("id", "")
            if not other_id or other_id in consumed:
                continue
            if _same_issue_concept(
                candidate,
                other,
                similarity_threshold=similarity_threshold,
            ):
                consumed.add(other_id)
                group.append(other)
        if len(group) > 1:
            merge_groups.append(group)
    return merge_groups

def merge_issue_details(
    primary: ReviewIssueStatePayload,
    duplicate: ReviewIssueStatePayload,
) -> None:
    primary_detail = primary.setdefault("detail", {})
    duplicate_detail = coerce_mapping(duplicate.get("detail"))

    merge_list_fields(primary_detail, duplicate_detail, ("related_files", "evidence"))
    pick_longer_text(primary_detail, duplicate_detail, "suggestion")
    track_merged_from(primary_detail, duplicate.get("id", ""))

def similarity_threshold(args: argparse.Namespace) -> float:
    try:
        similarity = float(getattr(args, "similarity", 0.8))
    except (TypeError, ValueError):
        similarity = 0.8
    if not 0.0 <= similarity <= 1.0:
        raise UsageError(f"--similarity must be between 0 and 1, got: {similarity}")
    return similarity


def _is_imported_confirmed_concern(issue: ReviewIssueStatePayload) -> bool:
    """Mirror of the state semantics for the pure merge payload core.

    Imported confirmed concerns persist with the ``concerns`` detector, an
    exact ``confirmed`` verdict, and ``review_import`` origin; scan-origin
    concern signals carry no confirmed verdict and stay excluded.
    """
    detail = coerce_mapping(issue.get("detail"))
    return (
        issue.get("detector") == "concerns"
        and str(detail.get("concern_verdict", "")).strip().lower() == "confirmed"
        and str(issue.get("origin", "")).strip() != "scan"
    )


def open_holistic_review_issues(
    items: list[ReviewIssueStatePayload],
) -> list[ReviewIssueStatePayload]:
    return [
        issue
        for issue in items
        if coerce_mapping(issue.get("detail")).get("holistic")
        and (
            issue.get("detector") == "review"
            or _is_imported_confirmed_concern(issue)
        )
    ]

__all__ = [
    "ResolutionAttestationPayload",
    "ReviewIssueDetailPayload",
    "ReviewIssueStatePayload",
    "merge_groups",
    "merge_issue_details",
    "open_holistic_review_issues",
    "similarity_threshold",
]
