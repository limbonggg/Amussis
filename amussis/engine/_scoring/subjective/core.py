"""Subjective-dimension scoring helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from amussis.base.coercions import coerce_percent
from amussis.base.subjective_dimension_catalog import DISPLAY_NAMES
from amussis.base.subjective_dimensions_metadata import (
    default_dimension_keys,
    dimension_display_name,
    dimension_weight,
)
from amussis.base.text_utils import is_numeric
from amussis.engine._scoring.policy.core import SUBJECTIVE_CHECKS
from amussis.base.rounding import display_score
from amussis.engine._state.issue_semantics import _detail_dict, is_review_work_item


def _display_fallback(dim_name: str) -> str:
    words = dim_name.replace("_", " ")
    return words[0].upper() + words[1:] if words else words


def _normalize_dimension_key(dim_name: object) -> str:
    if not isinstance(dim_name, str):
        return ""
    return "_".join(dim_name.strip().lower().replace("-", "_").split())


def _primary_lang_from_issues(issues: dict) -> str | None:
    counts: dict[str, int] = {}
    for issue in issues.values():
        if not isinstance(issue, dict):
            continue
        raw_lang = issue.get("lang")
        if not isinstance(raw_lang, str) or not raw_lang.strip():
            continue
        key = raw_lang.strip().lower()
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda name: counts[name])


def _dimension_display_name(dim_name: str, *, lang_name: str | None) -> str:
    return str(dimension_display_name(dim_name, lang_name=lang_name))


def _dimension_weight(dim_name: str, *, lang_name: str | None) -> float:
    return float(dimension_weight(dim_name, lang_name=lang_name))


def _compute_dimension_score(
    assessment: dict | None, has_assessment: bool,
) -> tuple[float, float, float]:
    """Compute (score, pass_rate, assessment_score) for a dimension.

    Three inputs decide the result, and only the first is scored:

    * a live assessment: its own 0-100 score is the dimension score and
      ``score / 100`` is its pass rate, which the caller multiplies by
      ``SUBJECTIVE_CHECKS`` to state the shortfall in check units.
    * an assessment marked ``placeholder`` or ``scan_reset_subjective``
      (``reset_pending``): 0.0 for both, *even when a score is present*. The
      verdict was withdrawn, so the recorded number is stale by definition.
    * no assessment at all: 0.0 for both, and the entry is flagged
      ``placeholder`` so a reader can tell "unmeasured" from "measured zero".

    Open review findings are deliberately not an input: they are the evidence
    the reviewer weighed when writing that score, so charging them here would
    count one judgment twice (see ``append_subjective_dimensions``).
    """
    # ``assessment`` is persisted input and, for a review import, model-authored.
    # ``float(assessment.get("score", 0))`` raised ``TypeError`` on ``null`` and
    # ``ValueError`` on ``"abc"`` — inside ``scan``'s rescoring, so the command
    # died. ``NaN``/``inf`` were worse than a crash: ``min(100.0, ...)`` turned
    # them into a **perfect 100.0**, the one score nobody investigates. An
    # unreadable assessment reads 0.0, the same direction every other degraded
    # score takes, so it over-flags instead of silently awarding full marks.
    assessment_value = (
        coerce_percent(assessment.get("score")) if isinstance(assessment, dict) else None
    )
    assessment_score = 0.0 if assessment_value is None else assessment_value
    reset_pending = bool(
        isinstance(assessment, dict)
        and (
            assessment.get("reset_by") == "scan_reset_subjective"
            or assessment.get("source") == "scan_reset_subjective"
            or assessment.get("placeholder") is True
        )
    )
    if reset_pending:
        score = 0.0
        pass_rate = 0.0
    elif has_assessment:
        score = assessment_score
        pass_rate = score / 100.0
    else:
        score = 0.0
        pass_rate = 0.0
    return score, pass_rate, assessment_score


def _extract_components(assessment: dict) -> tuple[list[str], dict[str, float]]:
    """Extract component names and scores from an assessment dict."""
    components: list[str] = []
    component_scores: dict[str, float] = {}
    raw_components = assessment.get("components")
    if isinstance(raw_components, list):
        components = [
            str(item).strip()
            for item in raw_components
            if isinstance(item, str) and item.strip()
        ]
    raw_component_scores = assessment.get("component_scores")
    if isinstance(raw_component_scores, dict):
        for key, value in raw_component_scores.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if not is_numeric(value):
                continue
            component_scores[key.strip()] = display_score(
                max(0.0, min(100.0, float(value)))
            )
    return components, component_scores


def _normalized_allowed_dimensions(
    allowed_dimensions: set[str] | None,
) -> set[str] | None:
    if allowed_dimensions is None:
        return None
    return {_normalize_dimension_key(name) for name in allowed_dimensions}


def _default_dimensions(allowed: set[str] | None) -> list[str]:
    default_dimensions: list[str] = []
    for raw_dim in default_dimension_keys():
        dim = _normalize_dimension_key(raw_dim)
        if not dim:
            continue
        if allowed is not None and dim not in allowed:
            continue
        default_dimensions.append(dim)
    return default_dimensions


def _placeholder_assessment(payload: object) -> bool:
    return isinstance(payload, dict) and (
        payload.get("placeholder") is True
        or payload.get("source") == "scan_reset_subjective"
        or payload.get("reset_by") == "scan_reset_subjective"
    )


def _normalized_assessments(
    assessments: dict | None,
    *,
    allowed: set[str] | None,
) -> dict[str, dict]:
    assessed: dict[str, dict] = {}
    for raw_dim, payload in (assessments or {}).items():
        dim = _normalize_dimension_key(raw_dim)
        if not dim:
            continue
        if _placeholder_assessment(payload) and allowed is not None and dim not in allowed:
            continue
        assessed[dim] = payload
    return assessed


def _all_dimension_keys(
    default_dimensions: list[str],
    assessed: dict[str, dict],
) -> list[str]:
    all_dims = list(default_dimensions)
    for dim_name in assessed:
        if dim_name not in default_dimensions:
            all_dims.append(dim_name)
    return all_dims


def _subjective_issue_counts_by_dimension(
    issues: dict,
    *,
    is_failure_fn: Callable[[Mapping[str, Any]], bool],
) -> dict[str, int]:
    """Count review-finding issues per normalized dimension in one pass.

    The predicate is the mode's scoring predicate (``is_failure``), so the
    evidence count printed beside a subjective dimension is computed by the
    same rule as every scored failure. Reading the raw status set instead made
    the two channels disagree on evidence-based exemptions (a corroborated
    ``fixed`` review finding, or an ``auto_resolved`` one with a verified
    kind): the score skipped it while the count still reported it failing.

    The previous per-dimension scan was O(dimensions x issues); bucketing is
    O(issues). Counts are keyed by the normalized dimension exactly as the
    per-dimension comparison used, so lookups by dimension name are equivalent.
    """
    counts: dict[str, int] = {}
    for issue in issues.values():
        if not is_review_work_item(issue):
            continue
        if not is_failure_fn(issue):
            continue
        dim = _normalize_dimension_key(_detail_dict(issue).get("dimension"))
        if not dim:
            continue
        counts[dim] = counts.get(dim, 0) + 1
    return counts


def _subjective_dimension_display(
    dim_name: str,
    *,
    lang_name: str | None,
    existing_lower: set[str],
) -> str:
    display = _dimension_display_name(dim_name, lang_name=lang_name)
    if display.lower() in existing_lower:
        return f"{display} (subjective)"
    return display


def _subjective_dimension_entry(
    *,
    dim_name: str,
    lang_name: str | None,
    assessment: dict | None,
    has_assessment: bool,
    issue_count: int,
) -> dict:
    score, pass_rate, assessment_score = _compute_dimension_score(
        assessment,
        has_assessment,
    )
    reset_pending = _placeholder_assessment(assessment)
    components: list[str] = []
    component_scores: dict[str, float] = {}
    if isinstance(assessment, dict):
        components, component_scores = _extract_components(assessment)
    return {
        "score": display_score(float(score)),
        "tier": 4,
        "checks": SUBJECTIVE_CHECKS,
        "failing": issue_count,
        "detectors": {
            "subjective_assessment": {
                "potential": SUBJECTIVE_CHECKS,
                "pass_rate": round(pass_rate, 4),
                "failing": issue_count,
                "weighted_failures": round(SUBJECTIVE_CHECKS * (1 - pass_rate), 4),
                "assessment_score": display_score(assessment_score),
                "placeholder": reset_pending or not has_assessment,
                "dimension_key": dim_name,
                "configured_weight": round(
                    _dimension_weight(dim_name, lang_name=lang_name),
                    6,
                ),
                "components": components,
                **({"component_scores": component_scores} if component_scores else {}),
            }
        },
    }


def append_subjective_dimensions(
    results: dict,
    issues: dict,
    assessments: dict | None,
    is_failure_fn: Callable[[Mapping[str, Any]], bool],
    allowed_dimensions: set[str] | None = None,
) -> None:
    """Append subjective review dimensions to results dict (mutates results).

    The dimension's score is the imported assessment score. A subjective
    dimension is a reviewer's 0-100 verdict, and that verdict is what the
    subjective pool averages; no other input moves it.

    Open review findings for the dimension are counted and reported as
    ``failing`` so the scorecard shows the evidence behind the verdict, but
    they are not scored. The findings and the assessment come from the same
    review, so scoring both would count one judgment twice -- and with
    ``SUBJECTIVE_CHECKS`` synthetic checks, ten open findings would read 0%
    however good the assessment was. Detector-side scoring excludes the
    ``review``/``concerns`` detectors for the same reason: review evidence is
    scored through the assessment channel, not through a failure count. A
    dimension with findings and no assessment is a placeholder, not a measured
    zero.

    ``is_failure_fn`` is the mode's scoring predicate (``is_failure`` bound to
    the mode). The evidence count and the score must never disagree about what
    a failure is, so the caller supplies the one rule rather than a status set.
    """
    allowed = _normalized_allowed_dimensions(allowed_dimensions)
    default_dimensions = _default_dimensions(allowed)
    assessed = _normalized_assessments(assessments, allowed=allowed)
    existing_lower = {k.lower() for k in results}
    lang_name = _primary_lang_from_issues(issues)
    dim_issue_counts = _subjective_issue_counts_by_dimension(
        issues, is_failure_fn=is_failure_fn
    )
    for dim_name in _all_dimension_keys(default_dimensions, assessed):
        is_default = dim_name in default_dimensions
        assessment = assessed.get(dim_name)
        has_assessment = isinstance(assessment, dict)
        if not is_default and not assessment:
            continue
        display = _subjective_dimension_display(
            dim_name,
            lang_name=lang_name,
            existing_lower=existing_lower,
        )
        issue_count = dim_issue_counts.get(dim_name, 0)
        results[display] = _subjective_dimension_entry(
            dim_name=dim_name,
            lang_name=lang_name,
            assessment=assessment,
            has_assessment=has_assessment,
            issue_count=issue_count,
        )


__all__ = [
    "DISPLAY_NAMES",
    "append_subjective_dimensions",
]
