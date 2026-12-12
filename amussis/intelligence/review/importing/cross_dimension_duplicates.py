"""Warn-only cross-dimension duplicate visibility for review imports."""

from __future__ import annotations

import re
from collections.abc import Mapping
from difflib import SequenceMatcher
from typing import Any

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

    by_file: dict[str, list[tuple[int, frozenset[str], str, str, str]]] = {}
    for index, issue in enumerate(review_issues):
        target = _issue_file(issue)
        if not target:
            continue
        tokens = _normalized_tokens(str(issue.get("summary", "") or ""))
        if not tokens:
            continue
        by_file.setdefault(target, []).append(
            (
                index,
                frozenset(tokens),
                _issue_dimension(issue),
                str(issue.get("id", "") or ""),
                " ".join(tokens),
            )
        )

    flagged_ids: dict[int, tuple[set[str], list[str]]] = {}
    for target, group in by_file.items():
        if len(group) < 2:
            continue
        for left_pos in range(len(group)):
            left_index, left_words, left_dim, left_id, left_text = group[left_pos]
            if not left_dim:
                continue
            for right_pos in range(left_pos + 1, len(group)):
                right_index, right_words, right_dim, right_id, right_text = (
                    group[right_pos]
                )
                if not right_dim or right_dim == left_dim:
                    continue
                if (
                    _summary_similarity(
                        left_words,
                        right_words,
                        left_text=left_text,
                        right_text=right_text,
                    )
                    < threshold
                ):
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
    "_normalized_tokens",
    "_summary_similarity",
    "annotate_cross_dimension_duplicates",
]
