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

import re

import pytest

import amussis.app.commands.scan.reporting.presentation as presentation_mod
from amussis.app.commands.plan.triage.confirmations.basic import (
    MIN_ATTESTATION_LEN,
)
from amussis.app.commands.plan.triage.stages import strategize
from amussis.app.commands.scan.reporting import summary as summary_mod
from amussis.app.commands.scan.reporting import text as text_mod
from amussis.app.cli_support.parser import create_parser
from amussis.app.runners.triage.stage_prompts_validation import (
    render_validation_requirements,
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


# ---------------------------------------------------------------------------
# The guide is derived from the engine's real split
# ---------------------------------------------------------------------------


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
        """Once a subjective dimension is assessed, the guide prints 25/75."""
        state = _blended_state()

        summary_mod._print_score_guide(state)

        out = capsys.readouterr().out
        assert "25% mechanical + 75% subjective" in out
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


# ---------------------------------------------------------------------------
# Help / requirements strings match their enforcing constants
# ---------------------------------------------------------------------------


class TestAttestationHelp:
    def test_help_states_the_enforced_minimum(self, capsys) -> None:
        """The help must name MIN_ATTESTATION_LEN, not a stale number."""
        parser = create_parser(langs=["python"], detector_names=["unused"])
        with pytest.raises(SystemExit):
            parser.parse_args(["plan", "triage", "--help"])

        out = capsys.readouterr().out
        # argparse wraps the help text, so the minimum may sit on the next
        # line: match "min <N> <wrap> chars" wherever the wrap lands. The <N>
        # is MIN_ATTESTATION_LEN itself, so changing the constant fails here.
        pattern = rf"min {MIN_ATTESTATION_LEN}\s+chars"
        assert re.search(pattern, out), out
        assert "min 30" not in out


class TestShowRequirements:
    def test_every_listed_score_trend_is_accepted_by_the_stage(self) -> None:
        """--show-requirements must list exactly what the validator accepts."""
        text = render_validation_requirements("strategize")
        listed = text.split("score_trend must be one of: ", 1)[1]
        listed = listed.split("\n", 1)[0]
        values = [v.strip() for v in listed.split(",")]

        # Derive the accepted set from the validator's own source, the way it
        # enforces it: the literal set in the ``score_trend`` membership test.
        import ast
        import inspect

        source = inspect.getsource(strategize._parse_briefing)
        accepted = None
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Compare):
                continue
            operands = [node.left, *node.comparators]
            names = [
                c.value
                for c in ast.walk(node)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            ]
            if "score_trend" not in names:
                continue
            for operand in operands:
                if isinstance(operand, (ast.Set, ast.Tuple, ast.List)):
                    accepted = {
                        e.value
                        for e in operand.elts
                        if isinstance(e, ast.Constant)
                    }
        assert accepted, "could not derive the accepted set from the validator"
        assert set(values) == accepted

    def test_recovering_is_listed(self) -> None:
        assert "recovering" in render_validation_requirements("strategize")
