"""Helper implementations for review-import assessment storage."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from amussis.base.coercions import coerce_sequence
from amussis.base.text_utils import is_numeric
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import coerce_assessment_score
from amussis.intelligence.review.dimensions import normalize_dimension_name

if TYPE_CHECKING:
    from amussis.state_io import (
        SubjectiveAssessment,
        SubjectiveAssessmentJudgment,
    )


def _clean_judgment_strengths(raw: object) -> list[str]:
    if isinstance(raw, str):
        # A bare prose string is a common single-entry shape (reviewers
        # write one paragraph); accept it rather than dropping it silently.
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [
            str(item).strip()
            for item in raw[:5]
            if isinstance(item, str) and str(item).strip()
        ]
    return []


def _clean_optional_text(raw: object) -> str:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


def clean_judgment(raw: dict[str, Any]) -> SubjectiveAssessmentJudgment | None:
    """Validate and clean a dimension judgment payload. Returns None if empty."""
    strengths = _clean_judgment_strengths(raw.get("strengths"))
    dimension_character = _clean_optional_text(raw.get("dimension_character"))
    score_rationale = _clean_optional_text(raw.get("score_rationale"))
    if not strengths and not dimension_character and not score_rationale:
        return None
    result: SubjectiveAssessmentJudgment = {}
    if strengths:
        result["strengths"] = strengths
    if dimension_character:
        result["dimension_character"] = dimension_character
    if score_rationale:
        result["score_rationale"] = score_rationale
    return result


def assessment_score_or_raise(dimension_name: Any, value: Any) -> float:
    """Coerce an assessment value to a score or reject it with context."""
    score = coerce_assessment_score(value)
    if score is None:
        raise ValueError(
            f"assessment for dimension {dimension_name!r} has no usable numeric "
            f"score: {value!r}; expected a number between 0 and 100 or an object "
            "with a numeric 'score' (numeric strings are not accepted)"
        )
    return score


def _clean_component_labels(raw: object) -> list[str]:
    return [
        item.strip()
        for item in coerce_sequence(raw)
        if isinstance(item, str) and item.strip()
    ]


def _clean_component_scores(raw: object) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, float] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if not is_numeric(value):
            continue
        cleaned[key.strip()] = round(max(0.0, min(100.0, float(value))), 1)
    return cleaned


def clean_assessment_components(
    value_obj: dict[str, Any],
) -> tuple[list[str], dict[str, float]]:
    """Clean component labels and bounded numeric component scores."""
    return (
        _clean_component_labels(value_obj.get("components")),
        _clean_component_scores(value_obj.get("component_scores")),
    )


def clean_assessment_judgment(
    judgments: dict[str, Any],
    dimension_name: Any,
    dimension_key: str,
) -> SubjectiveAssessmentJudgment | None:
    """Clean the optional judgment narrative for one dimension."""
    judgment_raw = judgments.get(dimension_name) or judgments.get(dimension_key)
    if isinstance(judgment_raw, dict):
        return clean_judgment(judgment_raw)
    return None


def _apply_prior_verdict(
    entry: SubjectiveAssessment,
    existing: object,
    score: float,
) -> None:
    """Carry the replaced verdict forward as prev_* before overwrite.

    Read from the pre-write store; a placeholder/reset prior carries no
    verdict, so prev_score stays absent and no delta is fabricated. A
    same-score re-store writes no prev_* keys: nothing changed, and
    re-stamping a zero delta on every identical import is pure churn.
    """
    if not isinstance(existing, dict) or existing.get("placeholder") is True:
        return
    prior_score = coerce_assessment_score(existing)
    if prior_score is None or prior_score == score:
        return
    entry["prev_score"] = prior_score
    entry["delta"] = round(score - prior_score, 1)
    prior_at = existing.get("assessed_at")
    if isinstance(prior_at, str) and prior_at:
        entry["prev_assessed_at"] = prior_at


def build_assessment_entry(
    *,
    score: float,
    source: str,
    now: str,
    value_obj: dict[str, Any],
    cleaned_judgment: SubjectiveAssessmentJudgment | None,
    existing: object,
) -> SubjectiveAssessment:
    """Build one stored assessment, carrying prior-verdict delta metadata."""
    cleaned_components, cleaned_scores = clean_assessment_components(value_obj)
    entry: SubjectiveAssessment = {
        "score": score,
        "source": source,
        "assessed_at": now,
    }
    if cleaned_components:
        entry["components"] = cleaned_components
    if cleaned_scores:
        entry["component_scores"] = cleaned_scores
    if cleaned_judgment:
        entry["judgment"] = cleaned_judgment
    _apply_prior_verdict(entry, existing, score)
    return entry


def existing_assessment_store(state: StateModel) -> dict:
    existing_store = state.get("subjective_assessments")
    return existing_store if isinstance(existing_store, dict) else {}


def is_protected_holistic_entry(existing: object, source: str) -> bool:
    return (
        isinstance(existing, dict)
        and existing.get("source") == "holistic"
        and source == "per_file"
    )


def pending_assessment_entry(
    dimension_name: Any,
    value: Any,
    *,
    store: dict,
    source: str,
    now: str,
    judgments: dict,
) -> tuple[str, SubjectiveAssessment] | None:
    score = assessment_score_or_raise(dimension_name, value)
    dimension_key = normalize_dimension_name(str(dimension_name))
    if not dimension_key:
        return None
    existing = store.get(dimension_key)
    if is_protected_holistic_entry(existing, source):
        return None
    value_obj = value if isinstance(value, dict) else {}
    cleaned_judgment = clean_assessment_judgment(
        judgments, dimension_name, dimension_key
    )
    entry = build_assessment_entry(
        score=score,
        source=source,
        now=now,
        value_obj=value_obj,
        cleaned_judgment=cleaned_judgment,
        existing=existing,
    )
    return dimension_key, entry


def store_pending_assessments(
    state: StateModel,
    pending: list[tuple[str, SubjectiveAssessment]],
) -> dict[str, dict[str, Any]]:
    deltas: dict[str, dict[str, Any]] = {}
    if not pending:
        return deltas
    target = state.setdefault("subjective_assessments", {})
    if not isinstance(target, dict):
        raise ValueError(
            "state['subjective_assessments'] must be an object; "
            f"got {type(target).__name__}"
        )
    for dimension_key, entry in pending:
        target[dimension_key] = entry
        if "prev_score" in entry:
            deltas[dimension_key] = {
                "prev_score": entry["prev_score"],
                "score": entry["score"],
                "delta": entry.get("delta"),
                "prev_assessed_at": entry.get("prev_assessed_at"),
            }
    return deltas
