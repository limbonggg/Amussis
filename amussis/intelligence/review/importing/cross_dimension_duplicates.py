"""Warn-only cross-dimension duplicate visibility for review imports."""

from __future__ import annotations

import re
from collections.abc import Mapping
from difflib import SequenceMatcher
from typing import Any, NamedTuple

from amussis.base.coercions import coerce_mapping

# Conservative by design: a same-file cross-dimension pair counts as a
# likely duplicate only when its summaries are near-identical once both
# are reduced to normalized content tokens (see ``_normalized_tokens``):
# either the token-set Jaccard or the ``SequenceMatcher`` ratio on the
# normalized joined text reaches 0.85. Two reviewers who independently
# describe the *same defect* usually converge on the same content words
# (order, inflection, and stopwords vary); genuinely different defects
# on one file share neither tokens nor character sequence at that level,
# even when they share boilerplate phrasing. The flag is informational
# only — it never merges, resolves, or re-scores anything (the merge
# dimension gate in ``merge_decision`` stays the sole owner of
# cross-dimension duplicate disposition, and it auto-merges nothing).
CROSS_DIMENSION_SIMILARITY_THRESHOLD = 0.85

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Small fixed stopword set: function words that carry no defect identity,
# so two summaries differing only in them still count as the same defect
# described twice, while boilerplate built from content words still
# counts against similarity.
_STOPWORDS = frozenset(
    (
        "the a an and or but than then so as at by for from in into of on to "
        "with is are was were be been being it its this that these those "
        "there here has have had do does did can could should would may "
        "might must when while during before after between through over "
        "under again once only very just also per via"
    ).split()
)

# Naive stemming only: strip inflection suffixes (repeatedly, so
# "classes" converges with "class") when at least this many stem
# characters remain, so short words ("gas") survive. A final "s" is
# never stripped off a doubled "ss", which is what makes
# class/classes and pass/passes share one stem.
_MIN_STEM_LENGTH = 3
_SUFFIXES = ("ing", "ed", "es", "s")


def _stem(token: str) -> str:
    while True:
        for suffix in _SUFFIXES:
            if suffix == "s" and token.endswith("ss"):
                continue
            if (
                token.endswith(suffix)
                and len(token) - len(suffix) >= _MIN_STEM_LENGTH
            ):
                token = token[: -len(suffix)]
                break
        else:
            return token


def _normalized_tokens(summary: str) -> tuple[str, ...]:
    """Content tokens of *summary*: lowered, split, de-stopped, stemmed.

    Order-preserving and deduplicated, so the joined text feeds
    ``SequenceMatcher`` on the same normalized form the Jaccard sees.
    """
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_RE.findall(summary.lower()):
        if len(raw) >= 3 and raw not in _STOPWORDS:
            token = _stem(raw)
            if token not in seen:
                seen.add(token)
                tokens.append(token)
    return tuple(tokens)


def _normalized_summary_words(summary: str) -> frozenset[str]:
    return frozenset(_normalized_tokens(summary))


def _summary_similarity(
    left: frozenset[str],
    right: frozenset[str],
    *,
    left_text: str = "",
    right_text: str = "",
) -> float:
    if not left or not right:
        return 0.0
    union = left | right
    jaccard = len(left & right) / len(union) if union else 0.0
    if not left_text or not right_text:
        return jaccard
    ratio = SequenceMatcher(None, left_text, right_text).ratio()
    return max(jaccard, ratio)


def _normalized_issue_path(value: object) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw


def _non_empty_issue_path(value: object) -> str:
    raw = _normalized_issue_path(value)
    if raw and raw != ".":
        return raw
    return ""


def _issue_file(issue: Mapping[str, Any]) -> str:
    detail = coerce_mapping(issue.get("detail"))
    for candidate in (issue.get("file"), detail.get("concern_file")):
        path = _non_empty_issue_path(candidate)
        if path:
            return path
    related = detail.get("related_files", [])
    if isinstance(related, list):
        for entry in related:
            path = _non_empty_issue_path(entry)
            if path:
                return path
    return ""


def _issue_dimension(issue: Mapping[str, Any]) -> str:
    detail = coerce_mapping(issue.get("detail"))
    return str(detail.get("dimension", "") or "").strip()


class _IssueEntry(NamedTuple):
    issue_index: int
    words: frozenset[str]
    dimension: str
    issue_id: str
    text: str


def _issue_group_entry(
    index: int, issue: Mapping[str, Any]
) -> tuple[str, _IssueEntry] | None:
    target = _issue_file(issue)
    if not target:
        return None
    tokens = _normalized_tokens(str(issue.get("summary", "") or ""))
    if not tokens:
        return None
    return target, _IssueEntry(
        issue_index=index,
        words=frozenset(tokens),
        dimension=_issue_dimension(issue),
        issue_id=str(issue.get("id", "") or ""),
        text=" ".join(tokens),
    )


def _index_issues_by_file(
    review_issues: list[dict[str, Any]],
) -> dict[str, list[_IssueEntry]]:
    by_file: dict[str, list[_IssueEntry]] = {}
    for index, issue in enumerate(review_issues):
        grouped = _issue_group_entry(index, issue)
        if grouped is None:
            continue
        target, entry = grouped
        by_file.setdefault(target, []).append(entry)
    return by_file


def _is_duplicate_pair(
    left: _IssueEntry, right: _IssueEntry, threshold: float
) -> bool:
    if not right.dimension or right.dimension == left.dimension:
        return False
    similarity = _summary_similarity(
        left.words,
        right.words,
        left_text=left.text,
        right_text=right.text,
    )
    if similarity < threshold:
        return False
    return True


def _flag_pair(
    flagged_ids: dict[int, tuple[set[str], list[str]]],
    left: _IssueEntry,
    right: _IssueEntry,
) -> None:
    for index, other_dim, other_id in (
        (left.issue_index, right.dimension, right.issue_id),
        (right.issue_index, left.dimension, left.issue_id),
    ):
        dims, ids = flagged_ids.setdefault(index, (set(), []))
        dims.add(other_dim)
        if other_id and other_id not in ids:
            ids.append(other_id)


def _record_pairs_for_left(
    group: list[_IssueEntry],
    left_pos: int,
    left: _IssueEntry,
    threshold: float,
    flagged_ids: dict[int, tuple[set[str], list[str]]],
) -> None:
    if not left.dimension:
        return
    for right_pos in range(left_pos + 1, len(group)):
        right = group[right_pos]
        if _is_duplicate_pair(left, right, threshold):
            _flag_pair(flagged_ids, left, right)


def _collect_flagged_pairs(
    by_file: dict[str, list[_IssueEntry]], threshold: float
) -> dict[int, tuple[set[str], list[str]]]:
    flagged_ids: dict[int, tuple[set[str], list[str]]] = {}
    for group in by_file.values():
        if len(group) < 2:
            continue
        for left_pos, left in enumerate(group):
            _record_pairs_for_left(group, left_pos, left, threshold, flagged_ids)
    return flagged_ids


def _apply_duplicate_annotations(
    review_issues: list[dict[str, Any]],
    flagged_ids: dict[int, tuple[set[str], list[str]]],
) -> None:
    for index in sorted(flagged_ids):
        dims, ids = flagged_ids[index]
        issue = review_issues[index]
        detail = issue.setdefault("detail", {})
        if not isinstance(detail, dict):
            continue
        detail["cross_dimension_flags"] = sorted(dims)
        if ids:
            detail["cross_dimension_duplicate_of"] = sorted(ids)


def _duplicate_warning(issue: Mapping[str, Any], dims: set[str]) -> str:
    detail = coerce_mapping(issue.get("detail"))
    return (
        "possible cross-dimension duplicate on "
        f"{_issue_file(issue) or '?'}: {detail.get('dimension', '?')} finding "
        f"{str(issue.get('id', '?'))} also filed under "
        f"{', '.join(sorted(dims))} with a near-identical summary "
        "(warn-only; no merge or disposition applied)"
    )


def _append_duplicate_warnings(
    review_issues: list[dict[str, Any]],
    flagged_ids: dict[int, tuple[set[str], list[str]]],
    warnings: list[str],
) -> None:
    for index in sorted(flagged_ids):
        dims, _ids = flagged_ids[index]
        warnings.append(_duplicate_warning(review_issues[index], dims))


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

    by_file = _index_issues_by_file(review_issues)
    flagged_ids = _collect_flagged_pairs(by_file, threshold)
    if not flagged_ids:
        return warnings

    _apply_duplicate_annotations(review_issues, flagged_ids)
    _append_duplicate_warnings(review_issues, flagged_ids, warnings)
    return warnings


__all__ = [
    "CROSS_DIMENSION_SIMILARITY_THRESHOLD",
    "_normalized_tokens",
    "_summary_similarity",
    "annotate_cross_dimension_duplicates",
]
