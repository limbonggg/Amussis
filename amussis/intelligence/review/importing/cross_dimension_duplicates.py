"""Warn-only cross-dimension duplicate visibility for review imports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.intelligence.review.issue_merge import normalize_word_set

# Conservative by design: only exact-or-near-exact normalized summaries
# (word-set Jaccard >= 0.9 on the same file) count as likely duplicates.
# Two reviewers who independently describe the *same defect* on the same
# file usually converge on near-identical wording; genuinely different
# defects on one file rarely share 90% of their vocabulary. The flag is
# informational only — it never merges, resolves, or re-scores anything
# (the merge dimension gate in ``merge_decision`` stays the sole owner of
# cross-dimension duplicate disposition, and it auto-merges nothing).
CROSS_DIMENSION_SIMILARITY_THRESHOLD = 0.9


def _normalized_summary_words(summary: str) -> frozenset[str]:
    return frozenset(normalize_word_set(summary))


def _summary_similarity(left: frozenset[str], right: frozenset[str]) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _issue_file(issue: Mapping[str, Any]) -> str:
    detail = coerce_mapping(issue.get("detail"))
    for candidate in (issue.get("file"), detail.get("concern_file")):
        raw = str(candidate or "").strip().replace("\\", "/")
        while raw.startswith("./"):
            raw = raw[2:]
        if raw and raw != ".":
            return raw
    related = detail.get("related_files", [])
    if isinstance(related, list):
        for entry in related:
            raw = str(entry or "").strip().replace("\\", "/")
            while raw.startswith("./"):
                raw = raw[2:]
            if raw and raw != ".":
                return raw
    return ""


def _issue_dimension(issue: Mapping[str, Any]) -> str:
    detail = coerce_mapping(issue.get("detail"))
    return str(detail.get("dimension", "") or "").strip()


def annotate_cross_dimension_duplicates(
    review_issues: list[dict[str, Any]],
    *,
    threshold: float = CROSS_DIMENSION_SIMILARITY_THRESHOLD,
) -> list[str]:
    """Flag likely cross-dimension duplicates on imported findings.

    Two findings on the SAME file, filed under different dimensions, whose
    summaries are exact-or-near-exact normalized matches are annotated on
    both records with ``cross_dimension_flags`` (the other dimensions) and
    ``cross_dimension_duplicate_of`` (the other issue ids). Returns warning
    lines for the import outcome; the annotation rides in ``detail`` and
    has zero disposition effect.
    """
    warnings: list[str] = []
    if len(review_issues) < 2:
        return warnings

    by_file: dict[str, list[tuple[int, frozenset[str], str, str]]] = {}
    for index, issue in enumerate(review_issues):
        target = _issue_file(issue)
        if not target:
            continue
        words = _normalized_summary_words(str(issue.get("summary", "") or ""))
        if not words:
            continue
        by_file.setdefault(target, []).append(
            (index, words, _issue_dimension(issue), str(issue.get("id", "") or ""))
        )

    flagged_ids: dict[int, tuple[set[str], list[str]]] = {}
    for target, group in by_file.items():
        if len(group) < 2:
            continue
        for left_pos in range(len(group)):
            left_index, left_words, left_dim, left_id = group[left_pos]
            if not left_dim:
                continue
            for right_pos in range(left_pos + 1, len(group)):
                right_index, right_words, right_dim, right_id = group[right_pos]
                if not right_dim or right_dim == left_dim:
                    continue
                if _summary_similarity(left_words, right_words) < threshold:
                    continue
                for index, other_dim, other_id in (
                    (left_index, right_dim, right_id),
                    (right_index, left_dim, left_id),
                ):
                    dims, ids = flagged_ids.setdefault(index, (set(), []))
                    dims.add(other_dim)
                    if other_id and other_id not in ids:
                        ids.append(other_id)

    if not flagged_ids:
        return warnings

    for index in sorted(flagged_ids):
        dims, ids = flagged_ids[index]
        issue = review_issues[index]
        detail = issue.setdefault("detail", {})
        if not isinstance(detail, dict):
            continue
        detail["cross_dimension_flags"] = sorted(dims)
        if ids:
            detail["cross_dimension_duplicate_of"] = sorted(ids)

    for index in sorted(flagged_ids):
        dims, _ids = flagged_ids[index]
        issue = review_issues[index]
        detail = coerce_mapping(issue.get("detail"))
        warnings.append(
            "possible cross-dimension duplicate on "
            f"{_issue_file(issue) or '?'}: {detail.get('dimension', '?')} finding "
            f"{str(issue.get('id', '?'))} also filed under "
            f"{', '.join(sorted(dims))} with a near-identical summary "
            "(warn-only; no merge or disposition applied)"
        )
    return warnings


__all__ = [
    "CROSS_DIMENSION_SIMILARITY_THRESHOLD",
    "annotate_cross_dimension_duplicates",
]
