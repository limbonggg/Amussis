"""Tests for dimension name normalization (dimensions/__init__.py)."""

from __future__ import annotations

from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.holistic import (
    DIMENSION_PROMPTS,
    DIMENSIONS,
)

# ---------------------------------------------------------------------------
# normalize_dimension_name
# ---------------------------------------------------------------------------

def test_normalize_simple_snake_case():
    assert normalize_dimension_name("naming_quality") == "naming_quality"

def test_normalize_strips_whitespace():
    assert normalize_dimension_name("  naming_quality  ") == "naming_quality"

def test_normalize_lowercases():
    assert normalize_dimension_name("Naming_Quality") == "naming_quality"
    assert normalize_dimension_name("NAMING_QUALITY") == "naming_quality"

def test_normalize_replaces_hyphens_with_underscores():
    assert normalize_dimension_name("naming-quality") == "naming_quality"

def test_normalize_collapses_whitespace_to_underscores():
    assert normalize_dimension_name("naming  quality") == "naming_quality"

def test_normalize_combined_transformations():
    assert normalize_dimension_name("  Custom-Foo  Bar ") == "custom_foo_bar"

def test_normalize_empty_string():
    assert normalize_dimension_name("") == ""

def test_normalize_whitespace_only():
    assert normalize_dimension_name("   ") == ""

def test_normalize_idempotent():
    """Normalizing an already-normalized name returns the same value."""
    for name in ["naming_quality", "custom_foo", "cross_module_architecture"]:
        assert normalize_dimension_name(normalize_dimension_name(name)) == name

# ---------------------------------------------------------------------------
# prompt/default data sanity (dimensions/holistic.py)
# ---------------------------------------------------------------------------

def test_dimension_prompts_is_nonempty():
    """Sanity check: there should be at least a few dimension prompts."""
    assert len(DIMENSION_PROMPTS) >= 5

def test_dimensions_is_nonempty():
    """Sanity check: there should be at least a few default dimensions."""
    assert len(DIMENSIONS) >= 5
