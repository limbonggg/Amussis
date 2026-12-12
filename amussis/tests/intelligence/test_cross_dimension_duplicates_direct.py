"""Warn-only cross-dimension duplicate annotation tests.

Two dimensions filing near-identical summaries on the same file must be
annotated in detail metadata with a visible import warning — and nothing
else may change: statuses, scores, and merge grouping stay untouched
(``merge_decision``'s dimension gate remains the sole disposition owner).
"""

from __future__ import annotations

from amussis.intelligence.review.importing.cross_dimension_duplicates import (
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
