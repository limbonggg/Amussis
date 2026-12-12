"""Warn-only cross-dimension duplicate annotation tests.

Two dimensions filing near-identical summaries on the same file must be
annotated in detail metadata with a visible import warning — and nothing
else may change: statuses, scores, and merge grouping stay untouched
(``merge_decision``'s dimension gate remains the sole disposition owner).
"""

from __future__ import annotations

import pytest

from amussis.intelligence.review.importing.cross_dimension_duplicates import (
    CROSS_DIMENSION_SIMILARITY_THRESHOLD,
    _normalized_tokens,
    _summary_similarity,
    annotate_cross_dimension_duplicates,
)
from amussis.intelligence.review.merge_decision import merge_groups


def _issue(dimension: str, summary: str, *, file: str = "src/a.py") -> dict:
    return {
        "id": f"review::holistic::{dimension}::x",
        "file": file,
        "summary": summary,
        "detector": "review",
        "status": "open",
        "detail": {
            "holistic": True,
            "dimension": dimension,
            "related_files": [file],
        },
    }


def test_same_file_cross_dimension_duplicate_is_annotated_both_sides() -> None:
    issues = [
        _issue("abstraction_fitness", "Wrapper forwards every call without added behavior"),
        _issue("logic_clarity", "Wrapper forwards every call without added behavior!"),
        _issue("type_safety", "Return annotation omits the None path entirely"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert issues[0]["detail"]["cross_dimension_flags"] == ["logic_clarity"]
    assert issues[1]["detail"]["cross_dimension_flags"] == ["abstraction_fitness"]
    assert issues[0]["detail"]["cross_dimension_duplicate_of"] == [issues[1]["id"]]
    assert issues[1]["detail"]["cross_dimension_duplicate_of"] == [issues[0]["id"]]
    assert "cross_dimension_flags" not in issues[2]["detail"]
    assert len(warnings) == 2
    assert all("warn-only" in warning for warning in warnings)
    assert all("src/a.py" in warning for warning in warnings)


def test_distinct_defects_on_same_file_are_not_flagged() -> None:
    issues = [
        _issue("naming_quality", "Generic verb manage hides the mutation intent"),
        _issue("error_consistency", "Catch block swallows the original exception context"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert warnings == []
    assert all("cross_dimension_flags" not in issue["detail"] for issue in issues)


def test_same_dimension_duplicates_are_not_cross_dimension_flags() -> None:
    issues = [
        _issue("logic_clarity", "Identical branches on both sides of the check"),
        _issue("logic_clarity", "Identical branches on both sides of the check"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert warnings == []
    assert all("cross_dimension_flags" not in issue["detail"] for issue in issues)


def test_annotation_preserves_suppression_fingerprint() -> None:
    """Annotation keys are excluded from fingerprint identity.

    ``detail`` feeds ``issue_suppression_fingerprint``; writing the
    warn-only keys before merge must not churn suppression matching, or
    operator suppressions against pre-annotation findings stop matching.
    """
    from amussis.engine._state.filtering import issue_suppression_fingerprint

    issues = [
        _issue("abstraction_fitness", "Wrapper forwards every call without added behavior"),
        _issue("logic_clarity", "Wrapper forwards every call without added behavior"),
    ]
    before = [issue_suppression_fingerprint(issue) for issue in issues]

    annotate_cross_dimension_duplicates(issues)

    after = [issue_suppression_fingerprint(issue) for issue in issues]
    assert after == before
    # Sanity: the annotation really was written (not a vacuous pass).
    assert issues[0]["detail"]["cross_dimension_flags"] == ["logic_clarity"]


# --- normalized-token similarity: paraphrase recall -----------------------


def _similarity(left: str, right: str) -> float:
    left_tokens = _normalized_tokens(left)
    right_tokens = _normalized_tokens(right)
    return _summary_similarity(
        frozenset(left_tokens),
        frozenset(right_tokens),
        left_text=" ".join(left_tokens),
        right_text=" ".join(right_tokens),
    )


def test_normalization_drops_stopwords_and_stems_inflections() -> None:
    assert _normalized_tokens("The wrapper forwards every call") == (
        "wrapper",
        "forward",
        "every",
        "call",
    )
    assert _normalized_tokens("Functions return expected errors") == (
        "function",
        "return",
        "expect",
        "error",
    )


def test_normalization_keeps_short_stems_intact() -> None:
    """The min-stem guard must not mangle short words.

    ``gas`` keeps its trailing s (a 2-char stem would remain), and the
    doubled-s guard keeps ``class``/``pass`` whole while ``classes`` /
    ``passes`` strip their ``es`` down to the same stems.
    """
    assert _normalized_tokens("gas") == ("gas",)
    assert _normalized_tokens("class classes pass passes") == ("class", "pass")


def test_paraphrase_reworded_same_defect_is_flagged() -> None:
    """Same defect, reordered/inflected wording: flagged at 0.85.

    The raw token-set Jaccard was 4/7 (shared wording too divergent);
    after stopword removal, stemming, and the SequenceMatcher arm the
    pair scores 6/7 and flags.
    """
    assert _similarity(
        "Lookup ignores stale cache entry timestamps",
        "Cache lookup ignores stale entry timestamp values",
    ) == pytest.approx(0.8571428571428571)

    issues = [
        _issue("state_consistency", "Lookup ignores stale cache entry timestamps"),
        _issue("error_consistency", "Cache lookup ignores stale entry timestamp values"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert issues[0]["detail"]["cross_dimension_flags"] == ["error_consistency"]
    assert issues[1]["detail"]["cross_dimension_flags"] == ["state_consistency"]
    assert len(warnings) == 2
    assert all("warn-only" in warning for warning in warnings)


def test_inflected_paraphrase_of_same_defect_is_flagged() -> None:
    """Plural/verb-inflection variants of one summary normalize identically."""
    issues = [
        _issue("type_safety", "Function returns None instead of raising the expected error"),
        _issue("error_consistency", "Functions return None instead of raising expected errors"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert issues[0]["detail"]["cross_dimension_flags"] == ["error_consistency"]
    assert issues[1]["detail"]["cross_dimension_flags"] == ["type_safety"]
    assert len(warnings) == 2


def test_unrelated_summaries_on_same_file_are_not_flagged() -> None:
    issues = [
        _issue("type_safety", "Return annotation omits the None path entirely"),
        _issue("abstraction_fitness", "Wrapper forwards every call without added behavior"),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert warnings == []
    assert all("cross_dimension_flags" not in issue["detail"] for issue in issues)


def test_shared_boilerplate_distinct_defects_are_not_flagged() -> None:
    """False-positive guard: shared boilerplate must not flag distinct defects.

    Both summaries share the handler/processing/module framing prose, but
    the defect content (validate schema vs retry connections) differs, so
    the normalized similarity stays well under 0.85.
    """
    left = (
        "Handler should validate input schema before processing request "
        "payloads in this module during handling"
    )
    right = (
        "Handler should retry failed connections before processing request "
        "retries in this module during handling"
    )
    assert _similarity(left, right) == pytest.approx(0.6461538461538462)
    assert _similarity(left, right) < CROSS_DIMENSION_SIMILARITY_THRESHOLD

    issues = [
        _issue("error_consistency", left),
        _issue("logic_clarity", right),
    ]

    warnings = annotate_cross_dimension_duplicates(issues)

    assert warnings == []
    assert all("cross_dimension_flags" not in issue["detail"] for issue in issues)


def test_threshold_boundary_at_and_below() -> None:
    """Pairs straddling 0.85 must flag / not flag respectively."""
    at = _similarity(
        "alpha bravo charlie delta echo",
        "alpha bravo charlie delta echo foxtrot",
    )
    below = _similarity(
        "alpha bravo charlie delta echo golf",
        "alpha bravo charlie delta hotel india",
    )

    assert at >= CROSS_DIMENSION_SIMILARITY_THRESHOLD
    assert below < CROSS_DIMENSION_SIMILARITY_THRESHOLD

    flagged = [
        _issue("naming_quality", "alpha bravo charlie delta echo"),
        _issue("logic_clarity", "alpha bravo charlie delta echo foxtrot"),
    ]
    annotate_cross_dimension_duplicates(flagged)
    assert flagged[0]["detail"]["cross_dimension_flags"] == ["logic_clarity"]

    unflagged = [
        _issue("naming_quality", "alpha bravo charlie delta echo golf"),
        _issue("logic_clarity", "alpha bravo charlie delta hotel india"),
    ]
    assert annotate_cross_dimension_duplicates(unflagged) == []
    assert all(
        "cross_dimension_flags" not in issue["detail"] for issue in unflagged
    )


def test_annotation_has_zero_merge_effect() -> None:
    """The dimension gate still refuses cross-dimension merges after flagging."""
    issues = [
        _issue("abstraction_fitness", "Wrapper forwards every call without added behavior"),
        _issue("logic_clarity", "Wrapper forwards every call without added behavior"),
    ]
    annotate_cross_dimension_duplicates(issues)

    groups = merge_groups(issues, similarity_threshold=0.8)

    assert groups == []
    assert all(issue["status"] == "open" for issue in issues)
