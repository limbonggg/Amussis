"""Contract: assessment dimension keys are canonicalised, unambiguous, real.

Four bugs met at the same boundary. The import validator compared raw
spellings against raw spellings, so an issue written ``naming-quality`` could
not satisfy the ``naming_quality`` assessment it belonged to; two keys that
normalise to the same dimension both validated and then collided in the store,
last-wins; a key naming no dimension at all was reported to the operator as
an "unknown dimension" warning while the payload imported as if it scored
something; and the whitelist was the *prompt* map, which could carry rubrics
for dimensions the language does not score, so an assessment for such a
prompt-only name imported cleanly and was then dropped by the scoring pool.
The whitelist is the dimension list -- the same list the scorecard is built
from.
"""

from __future__ import annotations

import json

import pytest

from amussis.intelligence.review.importing.parse import (
    ImportParseOptions,
    ImportPayloadLoadError,
    load_import_issues_data,
)

_ATTEST = (
    "I validated this review was completed without awareness of overall score "
    "and is unbiased."
)

def _load(tmp_path, payload: dict, *, lang_name: str | None = "python"):
    payload_path = tmp_path / "issues.json"
    payload_path.write_text(json.dumps(payload))
    return load_import_issues_data(
        str(payload_path),
        options=ImportParseOptions(
            lang_name=lang_name,
            trusted_assessment_source=True,
            trusted_assessment_label="test",
            manual_attest=_ATTEST,
        ),
    )

def test_issue_dimension_spelling_matches_assessment_key(tmp_path):
    """A hyphenated issue dimension satisfies the underscored assessment.

    The store normalises both before writing, so refusing this payload
    rejected a review whose stored result would have been correct.
    """
    parsed = _load(
        tmp_path,
        {
            "assessments": {"naming_quality": 65.0},
            "dimension_judgment": {"naming_quality": {"dimension_character": "mixed", "score_rationale": "evidence"}},
            "issues": [
                {
                    "dimension": "naming-quality",
                    "identifier": "vague_names",
                    "summary": "Helper names hide their side effects",
                    "related_files": ["src/helpers.py"],
                    "evidence": ["load_state both reads and rewrites the file."],
                    "suggestion": "Rename to load_and_migrate_state.",
                    "confidence": "high",
                }
            ],
        },
    )

    assert parsed["assessments"]["naming_quality"] == 65.0

def test_dimension_notes_spelling_matches_assessment_key(tmp_path):
    """dimension_notes evidence is matched on the canonical dimension name."""
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "assessments": {"Naming Quality": 95.0},
            "dimension_judgment": {"Naming Quality": {"dimension_character": "mixed", "score_rationale": "evidence"}},
            "dimension_notes": {
                "naming-quality": {
                    "evidence": ["names read as what the function does"],
                    "issues_preventing_higher_score": "residual generic names",
                }
            },
        },
    )

    assert parsed["assessments"]["Naming Quality"] == 95.0

def test_colliding_assessment_keys_are_refused(tmp_path):
    """Two keys for one dimension are refused, naming both spellings."""
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {
                "issues": [],
                "assessments": {"naming-quality": 100.0, "naming_quality": 20.0},
            },
        )

    message = str(exc_info.value)
    assert "'naming-quality'" in message
    assert "'naming_quality'" in message
    assert "normalise to 'naming_quality'" in message

def test_collision_is_refused_for_any_scores(tmp_path):
    """The refusal is about ambiguity, not about which score looks better."""
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {
                "issues": [],
                "assessments": {"naming-quality": 100.0, "naming_quality": 100.0},
            },
        )

    assert "naming_quality" in str(exc_info.value)

def test_unknown_assessment_dimension_is_refused_for_a_language(tmp_path):
    """A key naming no dimension of the language is refused, not warned about."""
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, {"issues": [], "assessments": {"naming_qualityy": 100.0}})

    message = str(exc_info.value)
    assert "'naming_qualityy'" in message
    assert "'python'" in message
    assert "Valid dimensions:" in message

def test_unknown_assessment_dimension_without_language_is_not_refused(tmp_path):
    """Without a language there is no dimension set to validate against."""
    parsed = _load(
        tmp_path,
        {"issues": [], "assessments": {"naming_qualityy": 100.0}, "dimension_judgment": {"naming_qualityy": {"dimension_character": "mixed", "score_rationale": "evidence"}}, "dimension_notes": {"naming_qualityy": {"issues_preventing_higher_score": "residual debt"}}},
        lang_name=None,
    )

    assert parsed["assessments"]["naming_qualityy"] == 100.0

def test_custom_prefixed_dimension_is_refused_as_unscoreable(tmp_path):
    """A name outside the language's dimension list is not scoreable.

    The scorecard is built from ``load_dimensions_for_lang(lang)[0]`` and the
    scoring pool drops every assessment key outside that list, so a
    ``custom_*`` assessment would be stored and then never read. The import
    refuses it instead of storing a score nothing counts.
    """
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {"issues": [], "assessments": {"custom_house_style": 100.0}},
        )

    message = str(exc_info.value)
    assert "'custom_house_style'" in message
    assert "never counted" in message

def test_former_prompt_only_dimension_is_refused_as_unscoreable(tmp_path):
    """A rubric is not a scoreable dimension — the whitelist is the dimension list.

    ``comment_quality`` used to carry a prompt in the shared dimension data
    while no language scored it: exactly the shape this contract closes. The
    prompt entry is cut, and the name is still refused because the scorecard
    is built from the dimension list and the scoring pool drops every key
    outside it. Accepting the assessment would store a score that is never
    counted, so the door refuses it and names the set that would have landed.
    """
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {"issues": [], "assessments": {"comment_quality": 100.0}},
        )

    message = str(exc_info.value)
    assert "'comment_quality'" in message
    assert "never counted" in message
    valid = message.split("Valid dimensions:", 1)[1]
    assert "comment_quality" not in valid
    assert "authorization_coherence" not in valid
    assert "naming_quality" in valid

def test_issues_only_import_keeps_its_issues_despite_a_bad_assessment_key(tmp_path):
    """An untrusted import discards assessments but must still import issues.

    ``_apply_issues_only_policy`` empties ``assessments`` by contract, so the
    key check has nothing to refuse in that mode; running it before the policy
    would hard-fail a payload whose scores were never going to be stored and
    throw away findings the operator can still use.
    """
    payload_path = tmp_path / "issues.json"
    payload_path.write_text(
        json.dumps(
            {
                "assessments": {"naming_qualityy": 92.0},
                "issues": [
                    {
                        "dimension": "naming_quality",
                        "identifier": "vague_names",
                        "summary": "Helper names hide their side effects",
                        "related_files": ["src/helpers.py"],
                        "evidence": ["load_state both reads and rewrites the file."],
                        "suggestion": "Rename to load_and_migrate_state.",
                        "confidence": "high",
                    }
                ],
            }
        )
    )

    parsed = load_import_issues_data(str(payload_path))

    assert parsed["assessments"] == {}
    assert len(parsed["issues"]) == 1
    assert parsed["issues"][0]["dimension"] == "naming_quality"

def test_issue_dimension_is_canonicalised_in_the_payload(tmp_path):
    """The issue the store receives carries the canonical dimension key.

    Downstream ``validate_and_build_issues`` compares the issue dimension
    against the raw prompt keys and skips a mismatch, so leaving the reviewer's
    hyphenated spelling in the payload would silently drop the issue.
    """
    parsed = _load(
        tmp_path,
        {
            "issues": [
                {
                    "dimension": "Naming Quality",
                    "identifier": "vague_names",
                    "summary": "Helper names hide their side effects",
                    "related_files": ["src/helpers.py"],
                    "evidence": ["load_state both reads and rewrites the file."],
                    "suggestion": "Rename to load_and_migrate_state.",
                    "confidence": "high",
                }
            ],
        },
    )

    assert parsed["issues"][0]["dimension"] == "naming_quality"
