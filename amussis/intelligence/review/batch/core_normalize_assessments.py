"""Assessment and dimension-judgment normalization for batch payloads."""

from __future__ import annotations

import logging

from amussis.base.output.terminal import format_name_list
from amussis.base.rounding import display_score
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.feedback_contract import (
    DIMENSION_NOTE_ISSUES_KEY,
    HIGH_SCORE_ISSUES_NOTE_THRESHOLD,
    LEGACY_DIMENSION_NOTE_ISSUES_KEY,
)

from .core_models import (
    BatchDimensionJudgmentPayload,
    BatchDimensionNotePayload,
)

# Records stay under the facade module's logger name: batch warnings are part
# of ``core_normalize``'s observable log surface (operator filters, caplog).
logger = logging.getLogger("amussis.intelligence.review.batch.core_normalize")


def _validate_dimension_note(
    key: str,
    note_raw: object,
) -> tuple[list[object], str, str, str, str]:
    """Validate a single dimension_notes entry and return parsed fields.

    Returns (evidence, impact_scope, fix_scope, confidence, issues_preventing_higher_score).
    Raises ValueError on invalid structure.
    """
    if not isinstance(note_raw, dict):
        raise ValueError(
            f"dimension_notes missing object for assessed dimension: {key}"
        )
    evidence = note_raw.get("evidence")
    impact_scope = note_raw.get("impact_scope")
    fix_scope = note_raw.get("fix_scope")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError(
            f"dimension_notes.{key}.evidence must be a non-empty array"
        )
    if not isinstance(impact_scope, str) or not impact_scope.strip():
        raise ValueError(
            f"dimension_notes.{key}.impact_scope must be a non-empty string"
        )
    if not isinstance(fix_scope, str) or not fix_scope.strip():
        raise ValueError(
            f"dimension_notes.{key}.fix_scope must be a non-empty string"
        )

    confidence_raw = str(note_raw.get("confidence", "medium")).strip().lower()
    confidence = (
        confidence_raw if confidence_raw in {"high", "medium", "low"} else "medium"
    )
    issues_note = str(note_raw.get(DIMENSION_NOTE_ISSUES_KEY, "")).strip()
    if not issues_note:
        issues_note = str(note_raw.get(LEGACY_DIMENSION_NOTE_ISSUES_KEY, "")).strip()
    return evidence, impact_scope, fix_scope, confidence, issues_note


def _normalize_abstraction_sub_axes(
    note_raw: dict[str, object],
    abstraction_sub_axes: tuple[str, ...],
) -> dict[str, float]:
    """Extract and clamp abstraction_fitness sub-axis scores from a note."""
    sub_axes_raw = note_raw.get("sub_axes")
    if sub_axes_raw is not None and not isinstance(sub_axes_raw, dict):
        raise ValueError(
            "dimension_notes.abstraction_fitness.sub_axes must be an object"
        )
    if not isinstance(sub_axes_raw, dict):
        return {}

    normalized: dict[str, float] = {}
    for axis in abstraction_sub_axes:
        axis_value = sub_axes_raw.get(axis)
        if axis_value is None:
            continue
        if isinstance(axis_value, bool) or not isinstance(axis_value, int | float):
            raise ValueError(
                f"dimension_notes.abstraction_fitness.sub_axes.{axis} "
                "must be numeric"
            )
        normalized[axis] = display_score(
            max(0.0, min(100.0, float(axis_value)))
        )
    return normalized


def _validate_dimension_judgment(
    key: str,
    raw: object,
    *,
    require_complete: bool = False,
    log_fn,
) -> BatchDimensionJudgmentPayload | None:
    """Validate a single dimension_judgment entry. Returns cleaned payload or None."""
    if not isinstance(raw, dict):
        if require_complete:
            raise ValueError(f"dimension_judgment.{key} must be an object")
        log_fn(f"  dimension_judgment.{key}: expected object, skipping")
        return None

    strengths = _normalize_dimension_judgment_strengths(
        key,
        raw.get("strengths"),
        require_complete=require_complete,
    )

    dimension_character = _normalize_dimension_judgment_text(
        key,
        raw.get("dimension_character"),
        field_name="dimension_character",
        require_complete=False,
        log_fn=log_fn,
    )
    if require_complete and not dimension_character:
        raise ValueError(
            f"dimension_judgment.{key} must include dimension_character"
        )

    score_rationale = _normalize_dimension_judgment_text(
        key,
        raw.get("score_rationale"),
        field_name="score_rationale",
        require_complete=require_complete,
        log_fn=log_fn,
        min_length=50,
    )

    if not dimension_character and not score_rationale and not strengths:
        return None

    result: BatchDimensionJudgmentPayload = {}
    if strengths:
        result["strengths"] = strengths
    if dimension_character:
        result["dimension_character"] = dimension_character
    if score_rationale:
        result["score_rationale"] = score_rationale
    return result


def _normalize_dimension_judgment_strengths(
    key: str,
    strengths_raw: object,
    *,
    require_complete: bool,
) -> list[str]:
    """Normalize the optional strengths list for one dimension judgment."""
    if isinstance(strengths_raw, list):
        return [
            str(item).strip()
            for item in strengths_raw[:5]
            if isinstance(item, str) and str(item).strip()
        ]
    return []


def _normalize_dimension_judgment_text(
    key: str,
    raw_value: object,
    *,
    field_name: str,
    require_complete: bool,
    log_fn,
    min_length: int | None = None,
) -> str:
    """Normalize one textual dimension-judgment field."""
    value = raw_value.strip() if isinstance(raw_value, str) else ""
    if not value:
        if require_complete:
            raise ValueError(
                f"dimension_judgment.{key}.{field_name} must be a non-empty string"
            )
        log_fn(f"  dimension_judgment.{key}.{field_name}: missing or empty")
        return ""
    if min_length is not None and len(value) < min_length:
        raise ValueError(
            f"dimension_judgment.{key}.{field_name}: "
            f"too short ({len(value)} chars, want ≥{min_length})"
        )
    return value



def _normalize_assessments_and_notes(
    *,
    raw_assessments: dict[object, object],
    raw_dimension_notes: dict[object, object],
    allowed_dims: set[str],
    abstraction_sub_axes: tuple[str, ...],
) -> tuple[dict[str, float], dict[str, BatchDimensionNotePayload], float]:
    """Normalize assessment scores and their required dimension notes."""
    assessments: dict[str, float] = {}
    dimension_notes: dict[str, BatchDimensionNotePayload] = {}
    high_score_missing_issue_note = 0.0
    unknown_dimensions: set[str] = set()
    for key, value in raw_assessments.items():
        if not isinstance(key, str) or not key.strip():
            continue
        canonical_key = normalize_dimension_name(key)
        if canonical_key not in allowed_dims:
            unknown_dimensions.add(key.strip())
            continue
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        score = display_score(max(0.0, min(100.0, float(value))))
        note_raw = raw_dimension_notes.get(key)
        if note_raw is None and canonical_key != key:
            note_raw = raw_dimension_notes.get(canonical_key)
        evidence, impact_scope, fix_scope, confidence, issues_note = (
            _validate_dimension_note(canonical_key, note_raw)
        )
        if not isinstance(note_raw, dict):
            raise ValueError(
                f"dimension_notes missing object for assessed dimension: {canonical_key}"
            )
        if score > HIGH_SCORE_ISSUES_NOTE_THRESHOLD and not issues_note:
            high_score_missing_issue_note += 1

        note_payload: BatchDimensionNotePayload = {
            "evidence": [str(item).strip() for item in evidence if str(item).strip()],
            "impact_scope": impact_scope.strip(),
            "fix_scope": fix_scope.strip(),
            "confidence": confidence,
            "issues_preventing_higher_score": issues_note,
        }
        if canonical_key == "abstraction_fitness":
            normalized_sub_axes = _normalize_abstraction_sub_axes(
                note_raw, abstraction_sub_axes
            )
            if normalized_sub_axes:
                note_payload["sub_axes"] = normalized_sub_axes

        assessments[canonical_key] = score
        dimension_notes[canonical_key] = note_payload
    if unknown_dimensions:
        logger.warning(
            "dropping assessment(s) for dimension(s) outside this batch's declared "
            "scope: %s",
            format_name_list(sorted(unknown_dimensions)),
        )
    return assessments, dimension_notes, high_score_missing_issue_note


def _normalize_dimension_judgments(
    *,
    assessments: dict[str, float],
    raw_judgment: dict[object, object],
    log_fn,
) -> dict[str, BatchDimensionJudgmentPayload]:
    """Normalize required dimension_judgment entries for assessed dimensions."""
    dimension_judgment: dict[str, BatchDimensionJudgmentPayload] = {}
    for key in assessments:
        if key not in raw_judgment:
            raise ValueError(
                f"dimension_judgment missing entry for assessed dimension: {key}"
            )
        validated = _validate_dimension_judgment(
            key,
            raw_judgment.get(key),
            require_complete=True,
            log_fn=log_fn,
        )
        if validated is None:
            raise ValueError(
                f"dimension_judgment.{key} must include dimension_character and score_rationale"
            )
        dimension_judgment[key] = validated
    unknown_dimensions = sorted(
        key.strip()
        for key in raw_judgment
        if isinstance(key, str)
        and key.strip()
        and key not in assessments
    )
    if unknown_dimensions:
        logger.warning(
            "ignoring dimension_judgment for dimension(s) this batch did not "
            "assess: %s",
            format_name_list(unknown_dimensions),
        )
    return dimension_judgment

