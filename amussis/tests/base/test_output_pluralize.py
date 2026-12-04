"""Tests for the tiny English pluralization helper used by terminal output."""

from __future__ import annotations

from amussis.base.output.pluralize import plural_word, pluralize


def test_pluralize_formats_singular_and_plural_counts() -> None:
    assert pluralize(0, "file") == "0 files"
    assert pluralize(1, "file") == "1 file"
    assert pluralize(2, "file") == "2 files"


def test_pluralize_accepts_an_irregular_plural() -> None:
    assert pluralize(1, "entry", "entries") == "1 entry"
    assert pluralize(3, "entry", "entries") == "3 entries"


def test_plural_word_is_for_sites_that_format_the_count_separately() -> None:
    assert plural_word(1, "issue") == "issue"
    assert plural_word(2, "issue") == "issues"
