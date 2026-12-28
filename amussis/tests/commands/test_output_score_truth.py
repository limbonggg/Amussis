"""The product's own output must not contradict the engine's scoring model.

Three reporting surfaces used to hardcode ``overall = 25% mechanical + 75%
subjective``. The engine's pools are dynamic — a project with no assessed
subjective dimension has an EMPTY subjective pool and scores 100% mechanical
(``_pool_fractions`` returns ``(1.0, 0.0)`` when ``subjective_avg`` is
``None``) — so on exactly the projects that message greets, it lied.

The guide is now derived from the same breakdown the live ``Score recipe``
line prints, so the two cannot disagree. These tests pin that equality, the
objective-only truthfulness, and two help/requirements strings that must
match the constants that enforce them.
"""

from __future__ import annotations

import ast
import inspect
import re

import pytest

import amussis.app.output.presentation as presentation_mod
from amussis.app.commands.plan.triage.stages import strategize
from amussis.app.commands.scan.reporting import summary as summary_mod
from amussis.app.commands.scan.reporting import text as text_mod
from amussis.app.cli_support.parser import create_parser
from amussis.app.commands.plan.triage.prompts.stage_prompts_validation import (
    format_validation_requirements,
)

FAKE_SCORING = __import__(
    "amussis.engine._scoring.results.core", fromlist=["compute_health_breakdown"]
)


def _state(dim_scores: dict) -> dict:
    return {"dimension_scores": dim_scores}


def _objective_only_state() -> dict:
    return _state(
        {
            "Structure": {"score": 92.0, "detectors": {"smell": {"potential": 10}}},
        }
    )


def _blended_state() -> dict:
    return _state(
        {
            "Structure": {"score": 92.0, "detectors": {"smell": {"potential": 10}}},
            "Naming consistency": {
                "score": 40.0,
                "detectors": {
                    "subjective_assessment": {"assessment_count": 3, "pass_rate": 0.4}
                },
            },
        }
    )


def _split_for(state: dict) -> str:
    split, _mode = presentation_mod.score_split_for_state(
        state, scoring_mod=FAKE_SCORING
    )
    return split


def _compare_constant_strings(node: ast.Compare) -> set[str]:
    return {
        c.value
        for c in ast.walk(node)
        if isinstance(c, ast.Constant) and isinstance(c.value, str)
    }


def _accepted_values_from_compare(node: ast.Compare) -> set[str] | None:
    if "score_trend" not in _compare_constant_strings(node):
        return None
    accepted: set[str] | None = None
    for operand in (node.left, *node.comparators):
        if isinstance(operand, (ast.Set, ast.Tuple, ast.List)):
            accepted = {
                e.value
                for e in operand.elts
                if isinstance(e, ast.Constant)
            }
    return accepted


def _accepted_score_trends() -> set[str]:
    source = inspect.getsource(strategize._parse_briefing)
    accepted = None
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Compare):
            continue
        values = _accepted_values_from_compare(node)
        if values is not None:
            accepted = values
    assert accepted, "could not derive the accepted set from the validator"
    return accepted


class TestObjectiveOnlyTruthfulness:
    def test_objective_only_state_never_claims_the_fixed_split(self, capsys) -> None:
        """On an objective-only project the guide must NOT print 25/75."""
        state = _objective_only_state()

        summary_mod._print_score_guide(state)

        out = capsys.readouterr().out
        assert "25% mechanical" not in out
        assert "100% mechanical" in out
        assert "the subjective pool is empty" in out

    def test_blended_state_prints_the_real_split(self, capsys) -> None:
        """Once a subjective dimension is assessed, the guide prints its share.

        The fixture's subjective row carries no persisted configured weight,
        so it resolves to the 1.0 default: 1/123 of the 75% budget, i.e.
        99% mechanical + 1% subjective under coverage scaling — blended, not 25/75 and
        not objective-only.
        """
        state = _blended_state()

        summary_mod._print_score_guide(state)

        out = capsys.readouterr().out
        assert "99% mechanical + 1% subjective" in out
        assert "the subjective pool is empty" not in out


class TestGuideMatchesLiveRecipe:
    def test_guide_split_equals_the_recipe_split_for_the_same_state(self) -> None:
        """The guide and the live ``Score recipe`` line cannot disagree."""
        for state in (_objective_only_state(), _blended_state()):
            guide_lines = presentation_mod.score_guide_lines(
                state, scoring_mod=FAKE_SCORING
            )
            recipe_lines = presentation_mod._score_recipe_lines(
                **_recipe_kwargs(state)
            )
            guide_split = guide_lines[0].split("=", 1)[1].split("(")[0].strip()
            recipe_split = recipe_lines[0].split("=", 1)[1].strip()
            assert guide_split == recipe_split


def _recipe_kwargs(state: dict) -> dict:
    breakdown = FAKE_SCORING.compute_health_breakdown(state["dimension_scores"])
    return {
        "mech_frac": breakdown["mechanical_fraction"],
        "subj_frac": breakdown["subjective_fraction"],
        "mech_avg": breakdown["mechanical_avg"],
        "subj_avg": breakdown["subjective_avg"],
    }


class TestWorkflowGuide:
    def test_workflow_guide_with_split_states_it(self) -> None:
        guide = text_mod.build_workflow_guide("ATTEST", score_split="100% mechanical")
        assert "100% mechanical" in guide
        assert "25% mechanical + 75% subjective" not in guide

    def test_workflow_guide_without_split_stops_asserting_one(self) -> None:
        guide = text_mod.build_workflow_guide("ATTEST")
        assert "25% mechanical + 75% subjective" not in guide
        assert "Score recipe" in guide

    def test_workflow_guide_verified_channel_charges_unverified_resolutions(self) -> None:
        guide = text_mod.build_workflow_guide("ATTEST", score_split="100% mechanical")
        assert "Strict today" in guide
        assert "unverified resolutions stay charged until a scan corroborates them" in guide
        assert "only credits fixes the scanner has confirmed" not in guide


class TestAttestationHelp:
    def test_help_states_no_char_minimum(self, capsys) -> None:
        """The help must not advertise a char-count attestation minimum.

        Length quotas were removed as theater; the help names only the
        attestation's role, so it cannot drift from an enforced number
        that no longer exists.
        """
        parser = create_parser(langs=["python"], detector_names=["unused"])
        with pytest.raises(SystemExit):
            parser.parse_args(["plan", "triage", "--help"])

        out = capsys.readouterr().out
        assert "--attestation" in out
        assert not re.search(r"min\s+\d+\s+chars", out), out
        assert "80+ chars" not in out


class TestShowRequirements:
    def test_every_listed_score_trend_is_accepted_by_the_stage(self) -> None:
        """--show-requirements must list exactly what the validator accepts."""
        text = format_validation_requirements("strategize")
        listed = text.split("score_trend must be one of: ", 1)[1]
        listed = listed.split("\n", 1)[0]
        values = [v.strip() for v in listed.split(",")]

        accepted = _accepted_score_trends()
        assert set(values) == accepted

    def test_recovering_is_listed(self) -> None:
        assert "recovering" in format_validation_requirements("strategize")
