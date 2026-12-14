"""The strategize briefing gate enforces presence, not character counts.

``--show-requirements`` documents which fields must be present and
non-empty. These tests pin that enforcement in ``_parse_briefing`` — a
missing or blank field is a raised ``TriageValidationError`` (exit 2,
reason on stderr), not prose on stdout — and the rendered requirements
text to the same field list so the two cannot drift.

There are no length quotas: a 100-char filler summary used to pass while
an honest short one was refused, which proved length was never evidence
of a real briefing. Short non-empty fields are accepted.
"""

from __future__ import annotations

import json

import pytest

from amussis.app.commands.plan.triage.stages import strategize
from amussis.app.commands.plan.triage.prompts import stage_prompts_validation
from amussis.base.exception_sets import TriageValidationError

_GUIDANCE_FIELD_NAMES = (
    "observe_guidance",
    "reflect_guidance",
    "organize_guidance",
    "sense_check_guidance",
)


def _valid_briefing(**overrides) -> dict:
    """A briefing with short but present fields — valid."""
    briefing = {
        "score_trend": "stable",
        "debt_trend": "stable",
        "executive_summary": "Short summary.",
        "focus_dimensions": [{"name": "naming"}],
    }
    for field in _GUIDANCE_FIELD_NAMES:
        briefing[field] = "g"
    briefing.update(overrides)
    return briefing


class TestParseBriefingPresence:
    def test_accepts_short_non_empty_fields(self) -> None:
        briefing = strategize._parse_briefing(json.dumps(_valid_briefing()))
        assert isinstance(briefing, dict)
        assert briefing["score_trend"] == "stable"

    def test_rejects_blank_executive_summary(self, capsys) -> None:
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(_valid_briefing(executive_summary="   "))
            )
        assert excinfo.value.exit_code == 2
        assert "missing required fields: executive_summary" in str(excinfo.value)
        assert "executive_summary" not in capsys.readouterr().out

    @pytest.mark.parametrize("field", _GUIDANCE_FIELD_NAMES)
    def test_rejects_each_blank_guidance(self, field, capsys) -> None:
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(_valid_briefing(**{field: ""}))
            )
        assert excinfo.value.exit_code == 2
        assert f"missing required fields: {field}" in str(excinfo.value)
        assert field not in capsys.readouterr().out

    def test_rejection_message_names_every_blank_field(self, capsys) -> None:
        """One refusal must name EVERY blank field."""
        with pytest.raises(TriageValidationError) as excinfo:
            strategize._parse_briefing(
                json.dumps(
                    _valid_briefing(executive_summary=" ", observe_guidance="")
                )
            )
        assert excinfo.value.exit_code == 2
        message = str(excinfo.value)
        assert message == (
            "Strategize report missing required fields: "
            "executive_summary, observe_guidance"
        )
        assert message not in capsys.readouterr().out


class TestGuidanceFields:
    def test_guidance_fields_cover_all_four_guidance_fields(self) -> None:
        assert strategize.GUIDANCE_FIELDS == _GUIDANCE_FIELD_NAMES


class TestRequirementsTextMatchesTheGate:
    def test_every_guidance_field_is_listed_as_present_and_non_empty(self) -> None:
        text = stage_prompts_validation.format_validation_requirements("strategize")
        for field in _GUIDANCE_FIELD_NAMES:
            assert field in text
        assert "must each be present and non-empty" in text
        assert "executive_summary must be present and non-empty" in text
        assert "+ characters" not in text

    def test_the_whole_block_matches_the_gate(self) -> None:
        """Pin the rendered block so text and gate cannot drift silently."""
        expected = (
            "## Validation Requirements\n"
            "- Output must be valid JSON matching the StrategistBriefing schema\n"
            "- executive_summary must be present and non-empty\n"
            f"- {', '.join(strategize.GUIDANCE_FIELDS)} must each be "
            "present and non-empty\n"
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
