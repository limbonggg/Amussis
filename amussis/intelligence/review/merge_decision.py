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
    # issue_merge resolutions only: the id of the primary the duplicate was
    # folded into, so a later re-report can honor the merge after the
    # primary's ``detail.merged_from`` may itself have been rewritten.
    merged_into: str

class ReviewIssueDetailPayload(TypedDict, total=False):
    """Issue detail fields used by conceptual merge logic."""

    holistic: bool
    dimension: str
    related_files: list[str]
    evidence: list[str]
    suggestion: str
    merged_from: list[str]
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
    # Only the explicit holistic pipeline id
    # ``review::.::holistic::<dimension>::<identifier>[::<hash>]`` names a
    # concept. Any other shape (e.g. ordinary ``review::<file>::<name>`` ids)
    # yields nothing: falling back to ``parts[-2]`` made the *file segment*
    # the identity for plain per-file ids, so unrelated findings in one file
    # looked identifier-equal, and dimension-only ids inferred identity from
    # the dimension alone.
    if len(parts) < 5 or parts[0] != "review" or parts[2] != "holistic":
        return ""
    tail = parts[4:]
    # A trailing 8-char lowercase hex is a dedup hash suffix (same
    # convention as the state filter's name-segment matching), not part
    # of the concept identity. It is optional: a bare id is valid too, and
    # an identifier that is itself 8-hex keeps its single-segment tail.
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
        # Identifier match still requires at least one corroborating signal
        return similarity >= 0.3 or files_overlap

    return similarity >= similarity_threshold and files_overlap

def _merge_groups(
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

def _merge_issue_details(
    primary: ReviewIssueStatePayload,
    duplicate: ReviewIssueStatePayload,
) -> None:
    primary_detail = primary.setdefault("detail", {})
    duplicate_detail = coerce_mapping(duplicate.get("detail"))

    merge_list_fields(primary_detail, duplicate_detail, ("related_files", "evidence"))
    pick_longer_text(primary_detail, duplicate_detail, "suggestion")
    track_merged_from(primary_detail, duplicate.get("id", ""))

def _similarity_threshold(args: argparse.Namespace) -> float:
    try:
        similarity = float(getattr(args, "similarity", 0.8))
    except (TypeError, ValueError):
        similarity = 0.8
    if not 0.0 <= similarity <= 1.0:
        # The help advertises a 0-1 threshold. Clamping an out-of-range value
        # silently answered a question the user did not ask ("merge
        # everything" for 5, "merge nothing" for -3), so the range is refused
        # as the usage error it is.
        raise UsageError(f"--similarity must be between 0 and 1, got: {similarity}")
    return similarity

def _open_holistic_review_issues(
    items: list[ReviewIssueStatePayload],
) -> list[ReviewIssueStatePayload]:
    return [
        issue
        for issue in items
        if issue.get("detector") == "review"
        and coerce_mapping(issue.get("detail")).get("holistic")
    ]
