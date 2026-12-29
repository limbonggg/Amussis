"""Pure decision core for merging conceptually duplicate review issues."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from typing import Any, TypedDict, cast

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
    concern_file: str
    merged_at: str

class ReviewIssueStatePayload(TypedDict, total=False):
    """Open review issue contract used during merge grouping and resolution."""

    id: str
    detector: str
    summary: str
    file: str
    detail: ReviewIssueDetailPayload
    status: str
    suppressed: bool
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
_NON_HOLISTIC_IDENTIFIER_TAILS = frozenset(
    {"holistic", "changed", "stale", "unreviewed"}
)


def _holistic_identifier_tail(issue_id: str) -> list[str] | None:
    parts = [part for part in str(issue_id).split("::") if part]
    if len(parts) < 5 or parts[0] != "review" or parts[2] != "holistic":
        return None
    return parts[4:]


def _strip_identifier_hash(tail: list[str]) -> list[str]:
    if len(tail) > 1 and _HEX8_RE.match(tail[-1]):
        return tail[:-1]
    return tail


def _parse_holistic_identifier(issue_id: str) -> str:
    tail = _holistic_identifier_tail(issue_id)
    if tail is None:
        return ""
    candidate = "::".join(_strip_identifier_hash(tail)).strip()
    if not candidate or candidate in _NON_HOLISTIC_IDENTIFIER_TAILS:
        return ""
    return candidate

def _related_files_set(issue: ReviewIssueStatePayload) -> set[str]:
    related = coerce_mapping(issue.get("detail")).get("related_files", [])
    if not isinstance(related, list):
        return set()
    return {str(path).strip() for path in related if str(path).strip()}

def _normalized_target_file(issue: ReviewIssueStatePayload) -> str:
    """Return a confirmed concern's target file, or ``""`` when unknown.

    The holistic producer stores the payload's ``concern_file`` solely as
    the issue ``file`` (via ``make_issue``); it is not copied into
    ``detail``. So ``file`` wins when it names a real path. Only when
    ``file`` is empty (or ``"."``, the placeholder ``make_issue`` writes
    for an empty file) does an explicit ``detail.concern_file`` on a
    payload-shaped row count, so crafted rows cannot override the
    produced target with a field the producer never writes.
    """
    detail = coerce_mapping(issue.get("detail"))
    for candidate in (issue.get("file"), detail.get("concern_file")):
        raw = str(candidate or "").strip().replace("\\", "/")
        while raw.startswith("./"):
            raw = raw[2:]
        if raw and raw != ".":
            return raw
    return ""

def _related_files_overlap(
    left: ReviewIssueStatePayload,
    right: ReviewIssueStatePayload,
) -> bool:
    left_files = _related_files_set(left)
    right_files = _related_files_set(right)
    return not left_files or not right_files or bool(left_files & right_files)


def _imported_targets_compatible(
    left: ReviewIssueStatePayload,
    right: ReviewIssueStatePayload,
) -> bool:
    # Two imported confirmed concerns are per-target findings (their
    # ``concern_file`` is baked into the id/file), so identical summaries
    # over a shared related file must not merge different targets and
    # close one unfixed. Ordinary review pairs keep the concept rules below.
    if not (_is_imported_confirmed_concern(left) and _is_imported_confirmed_concern(right)):
        return True
    left_target = _normalized_target_file(left)
    right_target = _normalized_target_file(right)
    return bool(left_target) and left_target == right_target


def _holistic_identifiers_match(
    left: ReviewIssueStatePayload,
    right: ReviewIssueStatePayload,
) -> bool:
    left_identifier = _parse_holistic_identifier(left.get("id", ""))
    right_identifier = _parse_holistic_identifier(right.get("id", ""))
    return bool(left_identifier) and left_identifier == right_identifier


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
    if not _imported_targets_compatible(left, right):
        return False

    similarity = _summary_similarity(
        str(left.get("summary", "")).strip(),
        str(right.get("summary", "")).strip(),
    )
    files_overlap = _related_files_overlap(left, right)
    if _holistic_identifiers_match(left, right):
        return similarity >= 0.3 or files_overlap
    return similarity >= similarity_threshold and files_overlap

def _unconsumed_issues(
    items: list[ReviewIssueStatePayload],
    consumed: set[str],
) -> Iterator[tuple[ReviewIssueStatePayload, str]]:
    for item in items:
        item_id = item.get("id", "")
        if item_id and item_id not in consumed:
            yield item, item_id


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
        for other, other_id in _unconsumed_issues(open_holistic, consumed):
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
    primary_detail = cast(dict[str, Any], primary.setdefault("detail", {}))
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


def _is_open_holistic_review_candidate(issue: ReviewIssueStatePayload) -> bool:
    """Whether *issue* is an unsuppressed holistic review row eligible to merge."""
    if issue.get("suppressed"):
        return False
    if not coerce_mapping(issue.get("detail")).get("holistic"):
        return False
    return (
        issue.get("detector") == "review"
        or _is_imported_confirmed_concern(issue)
    )


def open_holistic_review_issues(
    items: list[ReviewIssueStatePayload],
) -> list[ReviewIssueStatePayload]:
    # Suppressed rows (``suppressed: True``, status still ``open``) are
    # permanently silenced, so they must never be merge candidates: as
    # ranking winners they would keep the hidden row and close the active
    # duplicate. This gate feeds both the dry-run preview and the
    # persisted merge, which re-derive groups through this filter.
    return [
        issue for issue in items if _is_open_holistic_review_candidate(issue)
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
