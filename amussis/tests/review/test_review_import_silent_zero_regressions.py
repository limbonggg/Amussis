"""Regressions: a malformed review payload must never score nothing silently.

Two silent-zero paths are covered here:

* unknown dimension keys were dropped by batch normalization without a word;
* the holistic review cache was stamped "reviewed" even when the import carried
  no usable score, so the next run skipped the dimensions never reviewed.
"""

from __future__ import annotations

import json
import logging

from amussis.intelligence.review.batch.core_normalize import normalize_batch_result
from amussis.intelligence.review.importing.holistic import import_holistic_issues
from amussis.state import empty_state as build_empty_state


def test_zero_result_batch_leaves_review_cache_unchanged():
    state = build_empty_state()
    state["review_cache"] = {
        "files": {"src/a.py": {"reviewed_at": "2026-01-01T00:00:00+00:00"}},
        "holistic": {
            "reviewed_at": "2026-01-01T00:00:00+00:00",
            "file_count_at_review": 12,
            "issue_count": 3,
        },
    }
    before = json.loads(json.dumps(state["review_cache"]))

    import_holistic_issues({"issues": [], "assessments": {}}, state, "python")

    assert state["review_cache"] == before


def test_unknown_batch_assessment_dimension_is_named_in_a_warning(caplog):
    payload = {
        "assessments": {"logic_clarity": 90.0, "code_quality": 90.0},
        "dimension_notes": {
            "logic_clarity": {
                "evidence": ["branching logic diverges across handlers"],
                "impact_scope": "module",
                "fix_scope": "single_edit",
                "confidence": "high",
                "issues_preventing_higher_score": "",
            }
        },
        "dimension_judgment": {
            "logic_clarity": {
                "dimension_character": (
                    "Control-flow choices are easy to follow but inconsistent."
                ),
                "score_rationale": (
                    "Branch structure is readable in isolation, yet equivalent "
                    "handlers use incompatible predicate logic that undermines "
                    "coherence."
                ),
            },
            "ghost_dimension": {
                "dimension_character": "This dimension was never assessed.",
                "score_rationale": (
                    "A judgment for a dimension the batch never scored must not "
                    "be imported without saying so."
                ),
            },
        },
        "context_updates": {
            "phantom_dimension": {
                "add": [
                    {
                        "header": "stale header",
                        "description": "belongs to a dimension outside this batch",
                    }
                ]
            }
        },
        "issues": [],
    }

    with caplog.at_level(
        logging.WARNING,
        logger="amussis.intelligence.review.batch.core_normalize",
    ):
        assessments, _issues, _notes, _judgment, _quality, _ctx = normalize_batch_result(
            payload,
            {"logic_clarity"},
            max_batch_issues=5,
            abstraction_sub_axes=(),
        )

    assert set(assessments) == {"logic_clarity"}
    assert "code_quality" in caplog.text
    assert "ghost_dimension" in caplog.text
    assert "phantom_dimension" in caplog.text
