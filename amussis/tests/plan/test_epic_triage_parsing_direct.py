"""Direct coverage tests for epic triage parsing helpers."""

from __future__ import annotations

import pytest

import amussis.engine._plan.triage.parsing as parsing_mod


def test_extract_issue_citations_matches_full_ids_and_suffixes() -> None:
    valid_ids = {
        "review::abcdef12",
        "concerns::1234abcd",
        "review::feedface",
    }
    text = (
        "Keep review::abcdef12. Also reconsider 1234abcd and feedface "
        "while ignoring deadbeef."
    )

    cited = parsing_mod.extract_issue_citations(text, valid_ids)

    assert cited == {
        "review::abcdef12",
        "concerns::1234abcd",
        "review::feedface",
    }


def test_extract_issue_citations_ignores_unknown_matches() -> None:
    valid_ids = {"review::abcdef12"}

    cited = parsing_mod.extract_issue_citations(
        "noise review::badc0de0 and 00112233",
        valid_ids,
    )

    assert cited == set()


def test_extract_issue_citations_matches_hierarchical_ids_and_bracket_short_ids() -> None:
    valid_ids = {
        "review::.::holistic::abstraction_fitness::planmodel_used_as_parameter_bag",
        "review::.::holistic::api_surface_coherence::triage_runner_result_shape_drift",
        "review::.::holistic::type_safety::zone_enum_string_literal_comparison",
    }
    text = (
        "Focus on review::.::holistic::abstraction_fitness::planmodel_used_as_parameter_bag "
        "and [triage_r]. Ignore [deadbeef]. Also include [zone_enu]."
    )

    cited = parsing_mod.extract_issue_citations(text, valid_ids)

    assert cited == {
        "review::.::holistic::abstraction_fitness::planmodel_used_as_parameter_bag",
        "review::.::holistic::api_surface_coherence::triage_runner_result_shape_drift",
        "review::.::holistic::type_safety::zone_enum_string_literal_comparison",
    }


@pytest.mark.parametrize(
    "valid_ids",
    [
        {"review::alpha::deadbeef", "review::beta::deadbeef"},
        {
            "review::alpha::deadbeef",
            "review::beta::deadbeef",
            "review::gamma::deadbeef",
        },
    ],
)
def test_extract_issue_citations_rejects_ambiguous_bare_hex(valid_ids) -> None:
    assert parsing_mod.extract_issue_citations("deadbeef", valid_ids) == set()

