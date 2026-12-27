"""Assessment storage helpers for review imports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from amussis.base.text_utils import is_numeric
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import coerce_assessment_score
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.base.coercions import coerce_mapping

if TYPE_CHECKING:
    from amussis.state_io import (
        ContextInsight,
        DimensionContext,
        SubjectiveAssessment,
        SubjectiveAssessmentJudgment,
    )


def _clean_judgment(raw: dict[str, Any]) -> SubjectiveAssessmentJudgment | None:
    """Validate and clean a dimension judgment payload. Returns None if empty."""
    strengths_raw = raw.get("strengths")
    strengths: list[str] = []
    if isinstance(strengths_raw, str):
        # A bare prose string is a common single-entry shape (reviewers
        # write one paragraph); accept it rather than dropping it silently.
        if strengths_raw.strip():
            strengths = [strengths_raw.strip()]
    elif isinstance(strengths_raw, list):
        strengths = [
            str(s).strip()
            for s in strengths_raw[:5]
            if isinstance(s, str) and str(s).strip()
        ]

    dimension_character = ""
    dc = raw.get("dimension_character")
    if isinstance(dc, str) and dc.strip():
        dimension_character = dc.strip()

    score_rationale = ""
    sr = raw.get("score_rationale")
    if isinstance(sr, str) and sr.strip():
        score_rationale = sr.strip()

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


def _assessment_score_or_raise(dimension_name: Any, value: Any) -> float:
    """Coerce an assessment value to a score or reject it with context."""
    score = coerce_assessment_score(value)
    if score is None:
        raise ValueError(
            f"assessment for dimension {dimension_name!r} has no usable numeric "
            f"score: {value!r}; expected a number between 0 and 100 or an object "
            "with a numeric 'score' (numeric strings are not accepted)"
        )
    return score


def _clean_assessment_components(
    value_obj: dict[str, Any],
) -> tuple[list[str], dict[str, float]]:
    """Clean component labels and bounded numeric component scores."""
    cleaned_components: list[str] = []
    components = value_obj.get("components")
    if isinstance(components, list):
        cleaned_components = [
            str(item).strip()
            for item in components
            if isinstance(item, str) and item.strip()
        ]

    component_scores = value_obj.get("component_scores")
    cleaned_scores: dict[str, float] = {}
    if isinstance(component_scores, dict):
        for key, raw in component_scores.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if not is_numeric(raw):
                continue
            cleaned_scores[key.strip()] = round(
                max(0.0, min(100.0, float(raw))), 1
            )
    return cleaned_components, cleaned_scores


def _clean_assessment_judgment(
    judgments: dict[str, Any],
    dimension_name: Any,
    dimension_key: str,
) -> SubjectiveAssessmentJudgment | None:
    """Clean the optional judgment narrative for one dimension."""
    judgment_raw = judgments.get(dimension_name) or judgments.get(dimension_key)
    if isinstance(judgment_raw, dict):
        return _clean_judgment(judgment_raw)
    return None


def _build_assessment_entry(
    *,
    score: float,
    source: str,
    now: str,
    value_obj: dict[str, Any],
    cleaned_judgment: SubjectiveAssessmentJudgment | None,
    existing: object,
) -> SubjectiveAssessment:
    """Build one stored assessment, carrying prior-verdict delta metadata."""
    cleaned_components, cleaned_scores = _clean_assessment_components(value_obj)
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
    # Carry the replaced verdict forward as prev_* before
    # overwrite. Read from the pre-write store (``existing`` above);
    # a placeholder/reset prior carries no verdict, so prev_score
    # stays absent and no delta is fabricated. A same-score re-store
    # writes no prev_* keys: nothing changed, and re-stamping a
    # zero delta on every identical import is pure churn.
    if isinstance(existing, dict) and existing.get("placeholder") is not True:
        prior_score = coerce_assessment_score(existing)
        if prior_score is not None and prior_score != score:
            entry["prev_score"] = prior_score
            entry["delta"] = round(score - prior_score, 1)
            prior_at = existing.get("assessed_at")
            if isinstance(prior_at, str) and prior_at:
                entry["prev_assessed_at"] = prior_at
    return entry


def store_assessments(
    state: StateModel,
    assessments: dict[str, Any],
    source: str,
    *,
    utc_now_fn=utc_now,
    dimension_judgment: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Store dimension assessments in state.

    Returns the per-dimension delta map: for every dimension
    that replaced a prior *measured* assessment, ``{prev_score, score,
    delta, prev_assessed_at}``. The store persists ``prev_score`` /
    ``delta`` / ``prev_assessed_at`` on the entry itself (before
    overwrite) so the import outcome can diff without reconstructing
    history from scan snapshots — imports between scans are invisible
    to ``scan_history``. A placeholder prior carries no verdict, so its
    ``prev_score`` reads ``None`` and no delta is fabricated.

    *assessments*: ``{dim_name: score}`` or ``{dim_name: {score, ...}}``.
    *source*: ``"per_file"`` or ``"holistic"``.
    *dimension_judgment*: optional ``{dim_name: {strengths, dimension_character, score_rationale}}``.

    Score policy: a score must be a JSON number, or an object carrying a
    numeric ``score``. Numeric strings are **rejected** — ``{"naming": "85"}``
    and ``{"naming": {"score": "85"}}`` raise ``ValueError`` instead of being
    coerced to 0. This matches ``coerce_assessment_score``, the single
    coercion helper shared with state resolution; the store does not widen it.

    An entry without a usable score raises ``ValueError`` naming the dimension
    and the offending value. All entries are validated before any is written,
    so a rejected payload leaves ``state["subjective_assessments"]`` untouched.

    Holistic assessments overwrite per-file for the same dimension.
    Per-file assessments don't overwrite holistic.
    """
    existing_store = state.get("subjective_assessments")
    store = existing_store if isinstance(existing_store, dict) else {}
    now = utc_now_fn()
    judgments = dimension_judgment or {}

    pending: list[tuple[str, SubjectiveAssessment]] = []
    for dimension_name, value in assessments.items():
        score = _assessment_score_or_raise(dimension_name, value)
        dimension_key = normalize_dimension_name(str(dimension_name))
        if not dimension_key:
            continue

        existing = store.get(dimension_key)
        if (
            isinstance(existing, dict)
            and existing.get("source") == "holistic"
            and source == "per_file"
        ):
            continue

        value_obj = value if isinstance(value, dict) else {}
        cleaned_judgment = _clean_assessment_judgment(
            judgments, dimension_name, dimension_key
        )
        entry = _build_assessment_entry(
            score=score,
            source=source,
            now=now,
            value_obj=value_obj,
            cleaned_judgment=cleaned_judgment,
            existing=existing,
        )
        pending.append((dimension_key, entry))

    deltas: dict[str, dict[str, Any]] = {}
    if pending:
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


def _resolve_weight_map(weights: object, *, lang_name: str | None) -> dict[str, float]:
    """Normalize configured weights, falling back to language metadata."""
    weight_map: dict[str, float] = {}
    if isinstance(weights, dict):
        for key, value in weights.items():
            if (
                isinstance(key, str)
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                weight_map[key.strip()] = float(value)
    if not weight_map:
        from amussis.engine.contracts.review_dimensions.metadata import (
            dimension_weight,
            load_subjective_dimension_metadata_for_lang,
        )

        weight_map = {
            dim: dimension_weight(dim, lang_name=lang_name)
            for dim in load_subjective_dimension_metadata_for_lang(lang_name)
        }
    return weight_map


def _is_measured_assessment(payload: dict[str, Any]) -> bool:
    """Return True when an assessment carries a current, usable verdict."""
    if payload.get("placeholder") is True:
        return False
    if payload.get("source") == "scan_reset_subjective":
        return False
    if payload.get("reset_by") == "scan_reset_subjective":
        return False
    return coerce_assessment_score(payload) is not None


def _is_stale_assessment(payload: dict[str, Any]) -> bool:
    """Return True when an assessment is marked refresh-due."""
    return payload.get("needs_review_refresh") is True or bool(
        payload.get("stale_since")
    )


def stale_weighted_share(
    assessments: object,
    weights: object,
    *,
    lang_name: str | None = None,
) -> float | None:
    """Configured-weight share carried by stale (refresh-due) assessments.

    A plain scan resets nothing, so assessments survive across
    scans; the score output must say how much of the subjective pool is
    stale instead of presenting cycle-1 verdicts as current. An
    assessment is stale when it carries ``needs_review_refresh`` (set by
    the stale-holistic marking) or ``stale_since``. The share is weighted
    by configured dimension weight over *measured* (non-placeholder)
    assessments only. ``None`` when nothing is measured — absence is not
    a fabricated 0%.
    """
    if not isinstance(assessments, dict):
        return None
    weight_map = _resolve_weight_map(weights, lang_name=lang_name)
    total = 0.0
    stale = 0.0
    for dim, payload in assessments.items():
        if not isinstance(dim, str) or not isinstance(payload, dict):
            continue
        if not _is_measured_assessment(payload):
            continue
        weight = weight_map.get(dim.strip(), 0.0)
        if weight <= 0:
            continue
        total += weight
        if _is_stale_assessment(payload):
            stale += weight
    if total <= 0:
        return None
    return stale / total


def _index_insight_headers(insights: list[ContextInsight]) -> dict[str, int]:
    """Map normalized insight headers to their current list indexes."""
    return {
        str(ins.get("header", "")).strip().lower(): i
        for i, ins in enumerate(insights)
    }


def _apply_context_update_ops(
    insights: list[ContextInsight],
    updates: dict[str, Any],
    *,
    now: str,
    source: str,
) -> bool:
    """Apply remove/add/settle/unsettle operations to insights in place."""
    changed = False
    header_index = _index_insight_headers(insights)

    for header in updates.get("remove", []):
        if not isinstance(header, str):
            continue
        key = header.strip().lower()
        if key in header_index:
            idx = header_index[key]
            insights.pop(idx)
            header_index = _index_insight_headers(insights)
            changed = True

    for item in updates.get("add", []):
        if not isinstance(item, dict):
            continue
        header = str(item.get("header", "")).strip()
        if not header:
            continue
        key = header.lower()
        if key in header_index:
            idx = header_index[key]
            desc = str(item.get("description", "")).strip()
            if desc and desc != str(insights[idx].get("description", "")).strip():
                insights[idx]["description"] = desc
                changed = True
            if item.get("settled") is not None:
                insights[idx]["settled"] = bool(item["settled"])
                changed = True
            if item.get("positive") is not None:
                insights[idx]["positive"] = bool(item["positive"])
                changed = True
            continue
        new_insight: ContextInsight = {
            "header": header,
            "description": str(item.get("description", "")).strip(),
            "settled": bool(item.get("settled", False)),
            "positive": bool(item.get("positive", False)),
            "added_at": now,
            "source": source,
        }
        insights.append(new_insight)
        header_index[key] = len(insights) - 1
        changed = True

    for header in updates.get("settle", []):
        if not isinstance(header, str):
            continue
        key = header.strip().lower()
        if key in header_index:
            idx = header_index[key]
            if not insights[idx].get("settled"):
                insights[idx]["settled"] = True
                changed = True

    for header in updates.get("unsettle", []):
        if not isinstance(header, str):
            continue
        key = header.strip().lower()
        if key in header_index:
            idx = header_index[key]
            if insights[idx].get("settled"):
                insights[idx]["settled"] = False
                changed = True

    return changed


def store_context_updates(
    state: StateModel,
    context_updates: Mapping[str, object] | None,
    *,
    valid_dimensions: set[str] | None = None,
    utc_now_fn=utc_now,
    source: str = "holistic",
) -> None:
    """Apply per-dimension context updates (add/remove/settle/unsettle) to state."""
    if not context_updates:
        return

    all_contexts: dict[str, DimensionContext] = state.setdefault("dimension_contexts", {})
    now = utc_now_fn()

    for dim_name, updates in context_updates.items():
        if not isinstance(updates, dict):
            continue
        dim_key = normalize_dimension_name(str(dim_name))
        if not dim_key:
            continue
        if valid_dimensions is not None and dim_key not in valid_dimensions:
            continue

        ctx: DimensionContext = all_contexts.get(dim_key, {})
        is_new = dim_key not in all_contexts
        insights: list[ContextInsight] = list(ctx.get("insights", []))
        changed = _apply_context_update_ops(
            insights, updates, now=now, source=source
        )

        ctx["insights"] = insights
        if changed:
            ctx["stable_rounds"] = 0
            ctx["updated_at"] = now
        else:
            ctx["stable_rounds"] = ctx.get("stable_rounds", 0) + 1

        if is_new:
            ctx["created_at"] = now
            if "updated_at" not in ctx:
                ctx["updated_at"] = now

        all_contexts[dim_key] = ctx


def backfill_judgment_strengths(
    state: StateModel,
    context_updates: dict[str, dict[str, Any]],
) -> None:
    """Derive judgment.strengths from positive context insights."""
    assessments_store = coerce_mapping(state.get("subjective_assessments"))
    contexts_store = coerce_mapping(state.get("dimension_contexts"))
    for dim_name in context_updates:
        dim_key = normalize_dimension_name(str(dim_name))
        if not dim_key:
            continue
        assessment = assessments_store.get(dim_key)
        if not isinstance(assessment, dict):
            continue
        ctx = contexts_store.get(dim_key, {})
        positive_headers = [
            str(ins.get("header", "")).strip()
            for ins in ctx.get("insights", [])
            if isinstance(ins, dict) and ins.get("positive")
        ]
        judgment = assessment.get("judgment")
        if not isinstance(judgment, dict):
            judgment = {}
            assessment["judgment"] = judgment
        if positive_headers:
            judgment["strengths"] = positive_headers[:5]
