"""Subjective-dimension scoring helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from amussis.base.coercions import coerce_percent, coerce_sequence
from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine.contracts.review_dimensions.metadata import (
    default_dimension_keys,
    dimension_display_name,
    dimension_weight,
)
from amussis.base.text_utils import is_numeric
from amussis.engine._scoring.policy.core import SUBJECTIVE_CHECKS
from amussis.base.rounding import display_score
from amussis.engine.contracts.issues import (
    _detail_dict,
    is_review_work_item,
)
from amussis.engine.state_lang import lang_from_issue_majority


def _display_fallback(dim_name: str) -> str:
    words = dim_name.replace("_", " ")
    return words[0].upper() + words[1:] if words else words


def _primary_lang_from_issues(issues: dict) -> str | None:
    """Majority language among findings; the shared last-resort evidence."""
    return lang_from_issue_majority(issues)


def _dimension_display_name(dim_name: str, *, lang_name: str | None) -> str:
    return str(dimension_display_name(dim_name, lang_name=lang_name))


def _dimension_weight(dim_name: str, *, lang_name: str | None) -> float:
    return float(dimension_weight(dim_name, lang_name=lang_name))


def _compute_dimension_score(
    assessment: dict | None, has_assessment: bool,
) -> tuple[float, float, float]:
    """Compute (score, pass_rate, assessment_score) for a dimension.

    Four inputs decide the result, and only the first is scored:

    * a live assessment with a readable 0-100 score: its own score is the
      dimension score and ``score / 100`` is its pass rate, which the caller
      multiplies by ``SUBJECTIVE_CHECKS`` to state the shortfall in check
      units.
    * an assessment marked ``placeholder`` or ``scan_reset_subjective``
      (``reset_pending``): 0.0 for both, *even when a score is present*. The
      verdict was withdrawn, so the recorded number is stale by definition.
    * an assessment whose score cannot be read as a 0-100 number at all —
      missing, a string, ``None``, a bool, NaN/inf, out of domain: no verdict
      was recorded, so this is "unmeasured", not a measured zero. The entry
      is flagged ``placeholder`` (see ``_is_unreadable_assessment``) and
      ``state_integration`` zeroes its weight, exactly like the
      no-assessment row below. Scoring it 0.0 instead charged one corrupt
      file up to the full subjective fraction of the headline (75 points)
      for a verdict nobody gave.
    * no assessment at all: 0.0 for both, and the entry is flagged
      ``placeholder`` so a reader can tell "unmeasured" from "measured zero".

    Open review findings are deliberately not an input: they are the evidence
    the reviewer weighed when writing that score, so charging them here would
    count one judgment twice (see ``append_subjective_dimensions``).
    """
    assessment_value = (
        coerce_percent(assessment.get("score")) if isinstance(assessment, dict) else None
    )
    assessment_score = 0.0 if assessment_value is None else assessment_value
    if _assessment_reset_pending(assessment) or _is_unreadable_assessment(
        assessment, has_assessment
    ):
        score = 0.0
        pass_rate = 0.0
    elif has_assessment:
        score = assessment_score
        pass_rate = score / 100.0
    else:
        score = 0.0
        pass_rate = 0.0
    return score, pass_rate, assessment_score


def _assessment_reset_pending(assessment: dict | None) -> bool:
    if not isinstance(assessment, dict):
        return False
    return (
        assessment.get("reset_by") == "scan_reset_subjective"
        or assessment.get("source") == "scan_reset_subjective"
        or assessment.get("placeholder") is True
    )


def _is_unreadable_assessment(assessment: dict | None, has_assessment: bool) -> bool:
    """Whether an assessment exists but carries no readable 0-100 verdict.

    ``coerce_percent`` is the one domain rule: inside 0-100 is a score,
    anything else is not. A measured ``0`` is readable and stays a measured
    zero; a missing key, a string, ``None``, a bool, NaN/inf or an
    out-of-domain number is a corrupt payload, and a corrupt payload is an
    unmeasured dimension — never evidence the reviewer scored it zero.
    """
    if not has_assessment or not isinstance(assessment, dict):
        return False
    return coerce_percent(assessment.get("score")) is None


def _extract_component_names(raw_components: object) -> list[str]:
    return [
        item.strip()
        for item in coerce_sequence(raw_components)
        if isinstance(item, str) and item.strip()
    ]


def _clamped_component_score(value: Any) -> float | None:
    if not is_numeric(value):
        return None
    return display_score(max(0.0, min(100.0, float(value))))


def _extract_component_scores(raw_component_scores: object) -> dict[str, float]:
    if not isinstance(raw_component_scores, dict):
        return {}
    component_scores: dict[str, float] = {}
    for key, value in raw_component_scores.items():
        if not isinstance(key, str) or not key.strip():
            continue
        score = _clamped_component_score(value)
        if score is None:
            continue
        component_scores[key.strip()] = score
    return component_scores


def _extract_components(assessment: dict) -> tuple[list[str], dict[str, float]]:
    """Extract component names and scores from an assessment dict."""
    return (
        _extract_component_names(assessment.get("components")),
        _extract_component_scores(assessment.get("component_scores")),
    )


def _normalized_allowed_dimensions(
    allowed_dimensions: set[str] | None,
) -> set[str] | None:
    if allowed_dimensions is None:
        return None
    return {normalize_dimension_name(name) for name in allowed_dimensions}


def _default_dimensions(allowed: set[str] | None) -> list[str]:
    default_dimensions: list[str] = []
    for raw_dim in default_dimension_keys():
        dim = normalize_dimension_name(raw_dim)
        if not dim:
            continue
        if allowed is not None and dim not in allowed:
            continue
        default_dimensions.append(dim)
    return default_dimensions


def placeholder_assessment(payload: object) -> bool:
    """Whether a raw assessment payload carries no live verdict.

    Three spellings withdraw a verdict: the explicit ``placeholder`` flag
    and the two ``scan_reset_subjective`` provenance tokens. A fourth is a
    payload whose ``score`` cannot be read as a 0-100 number at all
    (``_is_unreadable_assessment``): no verdict was recorded, so the payload
    is unmeasured exactly like a withdrawn one. Every reader of the raw
    payload — the entry builder's ``placeholder`` flag, the nothing-measured
    republish/drop gate in ``state_integration`` — must agree on this, or a
    corrupt payload that the builder scores as a zero-weight placeholder
    still republishes its prior measured row at full weight.
    """
    return isinstance(payload, dict) and (
        payload.get("placeholder") is True
        or payload.get("source") == "scan_reset_subjective"
        or payload.get("reset_by") == "scan_reset_subjective"
        or _is_unreadable_assessment(payload, has_assessment=True)
    )


def _normalized_assessments(
    assessments: dict | None,
    *,
    allowed: set[str] | None,
) -> dict[str, dict]:
    assessed: dict[str, dict] = {}
    for raw_dim, payload in (assessments or {}).items():
        dim = normalize_dimension_name(raw_dim)
        if not dim:
            continue
        if placeholder_assessment(payload) and allowed is not None and dim not in allowed:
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
        dim = normalize_dimension_name(_detail_dict(issue).get("dimension"))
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
    reset_pending = placeholder_assessment(assessment)
    unreadable = _is_unreadable_assessment(assessment, has_assessment)
    placeholder = reset_pending or unreadable or not has_assessment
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
                "placeholder": placeholder,
                "dimension_key": dim_name,
                # A placeholder is unmeasured: it carries zero weight here so
                # every consumer of this row (the bundle aggregates, the
                # materialized state) agrees it contributes nothing. Zeroing
                # only in materialization left the bundle's headline capped
                # at the mechanical fraction and mutated the bundle in place.
                # The configured weight still governs coverage:
                # ``subjective.pool_fraction`` reads the *assessed* rows'
                # weights against the configured total, never placeholders.
                "configured_weight": (
                    0.0
                    if placeholder
                    else round(
                        _dimension_weight(dim_name, lang_name=lang_name),
                        6,
                    )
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
    "placeholder_assessment",
]
