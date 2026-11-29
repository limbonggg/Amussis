"""The strategize briefing gate must enforce the minimums it advertises.

``--show-requirements`` and ``docs/SKILL.md`` document 100+ chars for
``executive_summary`` and 50+ chars for each of the four ``*_guidance``
fields. These tests pin the enforcement in ``_parse_briefing`` — a thin field
is a raised ``TriageValidationError`` (exit 2, reason on stderr), not prose on
stdout — and the rendered requirements text to the same constants so the two
cannot drift.
"""

from __future__ import annotations

import json

import pytest

from amussis.app.commands.plan.triage.stages import strategize
from amussis.app.runners.triage import stage_prompts_validation
from amussis.base.exception_sets import TriageValidationError

# The documented contract (docs/SKILL.md): executive_summary 100+ chars and
# every guidance field 50+ chars.
_EXEC_SUMMARY_MIN = 100
_GUIDANCE_MIN = 50
_GUIDANCE_FIELD_NAMES = (
    "observe_guidance",
    "reflect_guidance",
    "organize_guidance",
    "sense_check_guidance",
)


def _valid_briefing(**overrides) -> dict:
    """A briefing sitting exactly at the documented minimums — valid."""
    briefing = {
        "score_trend": "stable",
        "debt_trend": "stable",
        "executive_summary": "e" * _EXEC_SUMMARY_MIN,
        "focus_dimensions": [{"name": "naming"}],
    }
    for field in _GUIDANCE_FIELD_NAMES:
        briefing[field] = "g" * _GUIDANCE_MIN
    briefing.update(overrides)
    return briefing


class TestParseBriefingMinimums:
    def test_accepts_a_briefing_at_exactly_the_minimums(self) -> None:
        briefing = strategize._parse_briefing(json.dumps(_valid_briefing()))
        assert isinstance(briefing, dict)
        assert briefing["score_trend"] == "stable"

    def test_rejects_executive_summary_one_char_below_minimum(self, capsys) -> None:
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(
                    _valid_briefing(executive_summary="e" * (_EXEC_SUMMARY_MIN - 1))
                )
            )
        assert excinfo.value.exit_code == 2
        assert (
            f"executive_summary is {_EXEC_SUMMARY_MIN - 1} chars, needs {_EXEC_SUMMARY_MIN}+"
            in str(excinfo.value)
        )
        # The refusal is a raised reason on stderr, never prose on stdout.
        assert "executive_summary" not in capsys.readouterr().out

    @pytest.mark.parametrize("field", _GUIDANCE_FIELD_NAMES)
    def test_rejects_each_guidance_one_char_below_minimum(self, field, capsys) -> None:
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(_valid_briefing(**{field: "g" * (_GUIDANCE_MIN - 1)}))
            )
        assert excinfo.value.exit_code == 2
        assert f"{field} is {_GUIDANCE_MIN - 1} chars, needs {_GUIDANCE_MIN}+" in str(
            excinfo.value
        )
        assert field not in capsys.readouterr().out

    def test_rejects_a_thin_guidance_even_when_every_field_is_present(
        self, capsys
    ) -> None:
        """The anti-gaming hole: a 1-char guidance must not satisfy the gate."""
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(_valid_briefing(observe_guidance="x"))
            )
        assert excinfo.value.exit_code == 2
        assert "observe_guidance is 1 chars, needs 50+" in str(excinfo.value)
        assert "observe_guidance" not in capsys.readouterr().out

    def test_rejection_message_names_every_short_field_and_its_minimum(
        self, capsys
    ) -> None:
        """One refusal must name EVERY short field, with its own length and minimum."""
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(
                    _valid_briefing(
                        executive_summary="e" * (_EXEC_SUMMARY_MIN - 1),
                        observe_guidance="g" * (_GUIDANCE_MIN - 1),
                    )
                )
            )
        assert excinfo.value.exit_code == 2
        message = str(excinfo.value)
        assert message == (
            "Strategize briefing fields too short: "
            f"executive_summary is {_EXEC_SUMMARY_MIN - 1} chars, needs {_EXEC_SUMMARY_MIN}+, "
            f"observe_guidance is {_GUIDANCE_MIN - 1} chars, needs {_GUIDANCE_MIN}+"
        )
        assert "executive_summary" in message
        assert "observe_guidance" in message
        assert str(_EXEC_SUMMARY_MIN) in message
        assert str(_GUIDANCE_MIN) in message
        assert message not in capsys.readouterr().out


class TestGateConstants:
    def test_minimums_live_in_named_constants_matching_the_contract(self) -> None:
        assert strategize._MIN_EXECUTIVE_SUMMARY_LEN == _EXEC_SUMMARY_MIN
        assert strategize._MIN_GUIDANCE_LEN == _GUIDANCE_MIN

    def test_minimum_map_covers_exec_summary_and_all_four_guidance_fields(
        self,
    ) -> None:
        assert strategize._GUIDANCE_FIELDS == _GUIDANCE_FIELD_NAMES
        assert strategize._MIN_FIELD_LENGTHS == {
            "executive_summary": _EXEC_SUMMARY_MIN,
            **{field: _GUIDANCE_MIN for field in _GUIDANCE_FIELD_NAMES},
        }


class TestRequirementsTextMatchesTheGate:
    def test_every_guidance_field_is_listed_with_the_minimum(self) -> None:
        text = stage_prompts_validation.render_validation_requirements("strategize")
        for field in _GUIDANCE_FIELD_NAMES:
            assert field in text
        assert f"must each be {_GUIDANCE_MIN}+ characters" in text
        assert (
            f"executive_summary must be {_EXEC_SUMMARY_MIN}+ characters" in text
        )

    def test_the_whole_block_is_derived_from_the_gate_constants(self) -> None:
        """Pin the rendered block so text and gate cannot drift silently."""
        expected = (
            "## Validation Requirements\n"
            "- Output must be valid JSON matching the StrategistBriefing schema\n"
            f"- executive_summary must be {strategize._MIN_EXECUTIVE_SUMMARY_LEN}+ characters\n"
            f"- {', '.join(strategize._GUIDANCE_FIELDS)} must each be "
            f"{strategize._MIN_GUIDANCE_LEN}+ characters\n"
            "- focus_dimensions must list at least 1 dimension\n"
            f"- score_trend must be one of: "
            f"{', '.join(stage_prompts_validation._SCORE_TREND_VALUES)}\n"
            f"- debt_trend must be one of: "
            f"{', '.join(stage_prompts_validation._DEBT_TREND_VALUES)}\n"
        )
        assert (
            stage_prompts_validation._validation_requirements("strategize")
            == expected
        )
