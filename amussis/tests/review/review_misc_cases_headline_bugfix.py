"""Headline regression tests for review-related suffix handling."""

from __future__ import annotations

from amussis.intelligence.narrative.headline import compute_headline


class TestHeadlineBugFix:
    def test_headline_no_typeerror_when_headline_none_with_review_suffix(self):
        """Regression: None + review_suffix used to TypeError on concatenation.

        ``_compute_headline_inner`` returns None here, so the whole sentence is
        the review suffix.  Pinning the exact string is what makes this fail if
        the None-guard is removed: the old version crashed with
        ``TypeError: unsupported operand type(s) for +: 'NoneType' and 'str'``.
        """
        result = compute_headline(
            "stagnation",
            {},
            {},
            None,
            None,
            None,
            None,  # obj_strict=None → headline_inner falls through to None
            {"open": 0},
            [],
            open_by_detector={"review": 5},
        )

        assert result == " (5 review work items pending)"

    def test_headline_review_only_no_security_no_inner(self):
        """When only review_suffix exists, it is returned without a prefix."""
        result = compute_headline(
            "stagnation",
            {},
            {},
            None,
            None,
            None,
            None,
            {"open": 0},
            [],
            open_by_detector={"review": 3},
        )

        assert result == " (3 review work items pending)"
