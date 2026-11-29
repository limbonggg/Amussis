"""Regression tests for assessment score integrity on review imports (M2).

A malformed assessment payload used to be coerced to a score of 0 (silent data
loss) or raise a bare ``TypeError`` mid-import. These tests pin the replacement
contract: usable scores are stored, unusable ones are rejected at the import
boundary with an actionable message, and a rejected payload never partially
mutates state.
"""

from __future__ import annotations

import copy
import json

import pytest

from amussis.app.commands.review.importing.cmd import do_import
from amussis.app.commands.review.importing.output import print_import_load_errors
from amussis.base.exception_sets import PacketValidationError
from amussis.intelligence.review.importing.assessments import store_assessments
from amussis.intelligence.review.importing.holistic import import_holistic_issues
from amussis.intelligence.review.importing.parse import (
    ImportPayloadLoadError,
    load_import_issues_data,
)

def _write_import_payload(tmp_path, assessments: dict[str, object]):
    payload_path = tmp_path / "issues.json"
    payload_path.write_text(json.dumps({"issues": [], "assessments": assessments}))
    return payload_path

def _colorize(text: str, _style: str) -> str:
    return text

@pytest.mark.parametrize(
    ("payload", "expected_score"),
    [
        ({"naming_quality": {"score": 85}}, 85),
        ({"naming_quality": 85}, 85),
    ],
)
def test_store_assessments_stores_usable_scores(empty_state, payload, expected_score):
    """Rows 1-2: a number or an object with a numeric score is stored as-is."""
    store_assessments(empty_state, payload, "holistic")
    assert empty_state["subjective_assessments"]["naming_quality"]["score"] == expected_score

@pytest.mark.parametrize(
    "payload",
    [
        {"naming_quality": "85"},
        {"naming_quality": {"score": "85"}},
        {"naming_quality": {"rationale": "ok"}},
    ],
)
def test_store_assessments_rejects_unusable_scores(empty_state, payload):
    """Rows 3-5: unusable scores raise ValueError instead of storing 0."""
    before = copy.deepcopy(empty_state)

    with pytest.raises(ValueError) as exc_info:
        store_assessments(empty_state, payload, "holistic")

    message = str(exc_info.value)
    assert "naming_quality" in message
    assert repr(payload["naming_quality"]) in message
    assert empty_state["subjective_assessments"] == {}
    assert empty_state == before

def test_store_assessments_rejects_numeric_string_not_type_error(empty_state):
    """``{'score': '85'}`` must be a precise ValueError, never a bare TypeError."""
    with pytest.raises(ValueError) as exc_info:
        store_assessments(empty_state, {"naming_quality": {"score": "85"}}, "holistic")
    assert not isinstance(exc_info.value, TypeError)
    assert "numeric strings are not accepted" in str(exc_info.value)

def test_store_assessments_invalid_entry_does_not_partially_mutate(empty_state):
    """One bad entry refuses the whole store; earlier good entries are not written."""
    empty_state["subjective_assessments"]["naming_quality"] = {
        "score": 70,
        "source": "holistic",
        "assessed_at": "2026-01-01T00:00:00+00:00",
    }
    before = copy.deepcopy(empty_state)

    with pytest.raises(ValueError, match="type_safety"):
        store_assessments(
            empty_state,
            {"logic_clarity": 90, "type_safety": "85"},
            "holistic",
        )

    assert empty_state == before
    assert "logic_clarity" not in empty_state["subjective_assessments"]

def test_store_assessments_keeps_component_and_judgment_cleaning(empty_state):
    """The score coercion change must not disturb component/judgment cleaning."""
    store_assessments(
        empty_state,
        {
            "abstraction_fitness": {
                "score": 71,
                "components": ["Abstraction Leverage", " ", 42],
                "component_scores": {"Abstraction Leverage": 74, "bad": "n/a"},
            }
        },
        "holistic",
        dimension_judgment={"abstraction_fitness": {"dimension_character": "lean"}},
    )
    stored = empty_state["subjective_assessments"]["abstraction_fitness"]
    assert stored["score"] == 71
    assert stored["components"] == ["Abstraction Leverage"]
    assert stored["component_scores"] == {"Abstraction Leverage": 74}
    assert stored["judgment"] == {"dimension_character": "lean"}

@pytest.mark.parametrize(
    "payload",
    [
        {"naming_quality": "85"},
        {"naming_quality": {"score": "85"}},
        {"naming_quality": {"rationale": "ok"}},
    ],
)
def test_import_boundary_rejects_unusable_scores(tmp_path, payload):
    """The import boundary refuses the payload and names the dimension + value."""
    payload_path = _write_import_payload(tmp_path, payload)

    with pytest.raises(ImportPayloadLoadError) as exc_info:
        load_import_issues_data(str(payload_path))

    joined = " ".join(exc_info.value.errors)
    assert "naming_quality" in joined
    assert repr(payload["naming_quality"]) in joined

def test_import_boundary_renders_actionable_error(tmp_path, capsys):
    """The rejection reaches the user through print_import_load_errors."""
    payload_path = _write_import_payload(tmp_path, {"naming_quality": "85"})

    with pytest.raises(ImportPayloadLoadError) as exc_info:
        load_import_issues_data(str(payload_path))
    print_import_load_errors(
        exc_info.value.errors,
        import_file=str(payload_path),
        colorize_fn=_colorize,
    )

    stderr = capsys.readouterr().err
    assert "Error:" in stderr
    assert "naming_quality" in stderr
    assert "'85'" in stderr

def test_import_boundary_accepts_numeric_scores(tmp_path):
    """Valid numeric payloads still load (no false rejection)."""
    payload_path = _write_import_payload(
        tmp_path,
        {"naming_quality": 85, "logic_clarity": {"score": 70}},
    )

    payload = load_import_issues_data(str(payload_path))

    assert payload["issues"] == []

def test_holistic_import_rejects_bad_assessment_without_mutation(empty_state):
    """The core import path refuses the payload before mutating state."""
    before = copy.deepcopy(empty_state)

    with pytest.raises(ValueError, match="naming_quality"):
        import_holistic_issues(
            {"issues": [], "assessments": {"naming_quality": "85"}},
            empty_state,
            "typescript",
        )

    assert empty_state == before

def test_do_import_reports_error_and_leaves_state_untouched(
    tmp_path, empty_state, mock_lang, capsys
):
    """CLI import path surfaces the error and writes nothing on rejection."""
    payload_path = _write_import_payload(tmp_path, {"naming_quality": {"score": "85"}})
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"work_items": {}, "scan_count": 3}))
    state_before = copy.deepcopy(empty_state)
    state_file_before = state_file.read_text()

    with pytest.raises(PacketValidationError):
        do_import(str(payload_path), empty_state, mock_lang, state_file)

    assert empty_state == state_before
    assert state_file.read_text() == state_file_before
    stderr = capsys.readouterr().err
    assert "naming_quality" in stderr
    assert "'85'" in stderr
