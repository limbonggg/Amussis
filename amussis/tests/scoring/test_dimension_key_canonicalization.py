"""One canonical dimension-key helper with one non-string rule.

Both definitions agreed for strings and diverged for everything else: the
base helper stringified the value (``None`` became ``"none"``), the scoring
helper returned an empty key. A dimension key is a string, so a non-string
input has no canonical name and must read as absent at both sites.
"""

from __future__ import annotations

import pytest

from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name


@pytest.mark.parametrize(
    "value",
    [None, 123, 4.5, True, ["naming"], {"dimension": "naming"}],
)
def test_non_string_inputs_are_not_canonicalized_into_a_name(value: object) -> None:
    assert normalize_dimension_name(value) == ""


def test_strings_keep_the_canonical_snake_case_form() -> None:
    assert normalize_dimension_name("  Naming-Quality  ") == "naming_quality"
    assert normalize_dimension_name("design  coherence") == "design_coherence"
    assert normalize_dimension_name("") == ""


def test_scoring_assessment_keys_use_the_same_non_string_rule() -> None:
    from amussis.engine._scoring.subjective.core import _normalized_assessments

    assert _normalized_assessments({1: {"score": 50}}, allowed=None) == {}
    assert _normalized_assessments(
        {"Naming-Quality": {"score": 50}}, allowed=None
    ) == {"naming_quality": {"score": 50}}
