"""Assessment storage helpers for review imports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import coerce_assessment_score
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.base.coercions import coerce_mapping

from .assessments_helpers import (
    assessment_score_or_raise,
    build_assessment_entry,
    clean_assessment_components,
    clean_assessment_judgment,
    clean_judgment,
    existing_assessment_store,
    pending_assessment_entry,
    store_pending_assessments,
)

if TYPE_CHECKING:
    from amussis.state_io import (
        ContextInsight,
        DimensionContext,
        SubjectiveAssessment,
        SubjectiveAssessmentJudgment,
    )


def _clean_judgment(raw: dict[str, Any]) -> SubjectiveAssessmentJudgment | None:
    """Validate and clean a dimension judgment payload. Returns None if empty."""
    return clean_judgment(raw)


def _assessment_score_or_raise(dimension_name: Any, value: Any) -> float:
    """Coerce an assessment value to a score or reject it with context."""
    return assessment_score_or_raise(dimension_name, value)


def _clean_assessment_components(
    value_obj: dict[str, Any],
) -> tuple[list[str], dict[str, float]]:
    """Clean component labels and bounded numeric component scores."""
    return clean_assessment_components(value_obj)


def _clean_assessment_judgment(
    judgments: dict[str, Any],
    dimension_name: Any,
    dimension_key: str,
) -> SubjectiveAssessmentJudgment | None:
    """Clean the optional judgment narrative for one dimension."""
    return clean_assessment_judgment(judgments, dimension_name, dimension_key)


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
    return build_assessment_entry(
        score=score,
        source=source,
        now=now,
        value_obj=value_obj,
        cleaned_judgment=cleaned_judgment,
        existing=existing,
    )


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
    store = existing_assessment_store(state)
    now = utc_now_fn()
    judgments = dimension_judgment or {}

    pending: list[tuple[str, SubjectiveAssessment]] = []
    for dimension_name, value in assessments.items():
        entry = pending_assessment_entry(
            dimension_name,
            value,
            store=store,
            source=source,
            now=now,
            judgments=judgments,
        )
        if entry is not None:
            pending.append(entry)
    return store_pending_assessments(state, pending)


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


def _weighted_stale_totals(
    assessments: dict,
    weight_map: dict[str, float],
) -> tuple[float, float]:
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
    return total, stale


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
    total, stale = _weighted_stale_totals(assessments, weight_map)
    if total <= 0:
        return None
    return stale / total


def _index_insight_headers(insights: list[ContextInsight]) -> dict[str, int]:
    """Map normalized insight headers to their current list indexes."""
    return {
        str(ins.get("header", "")).strip().lower(): i
        for i, ins in enumerate(insights)
    }


def _remove_context_insights(
    insights: list[ContextInsight],
    headers,
    header_index: dict[str, int],
) -> tuple[bool, dict[str, int]]:
    changed = False
    for header in headers:
        if not isinstance(header, str):
            continue
        key = header.strip().lower()
        if key not in header_index:
            continue
        insights.pop(header_index[key])
        header_index = _index_insight_headers(insights)
        changed = True
    return changed, header_index


def _update_context_insight(
    insights: list[ContextInsight],
    item: dict,
    idx: int,
) -> bool:
    changed = False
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
    return changed


def _add_context_insight(
    insights: list[ContextInsight],
    item: dict,
    *,
    header_index: dict[str, int],
    now: str,
    source: str,
) -> tuple[bool, dict[str, int]]:
    header = str(item.get("header", "")).strip()
    if not header:
        return False, header_index
    key = header.lower()
    if key in header_index:
        changed = _update_context_insight(insights, item, header_index[key])
        return changed, header_index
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
    return True, header_index


def _apply_context_additions(
    insights: list[ContextInsight],
    items,
    *,
    header_index: dict[str, int],
    now: str,
    source: str,
) -> tuple[bool, dict[str, int]]:
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        item_changed, header_index = _add_context_insight(
            insights,
            item,
            header_index=header_index,
            now=now,
            source=source,
        )
        if item_changed:
            changed = True
    return changed, header_index


def _set_context_settled(
    insights: list[ContextInsight],
    headers,
    header_index: dict[str, int],
    *,
    settled: bool,
) -> bool:
    changed = False
    for header in headers:
        if not isinstance(header, str):
            continue
        key = header.strip().lower()
        if key not in header_index:
            continue
        idx = header_index[key]
        if bool(insights[idx].get("settled")) == settled:
            continue
        insights[idx]["settled"] = settled
        changed = True
    return changed


def _apply_context_update_ops(
    insights: list[ContextInsight],
    updates: dict[str, Any],
    *,
    now: str,
    source: str,
) -> bool:
    """Apply remove/add/settle/unsettle operations to insights in place."""
    header_index = _index_insight_headers(insights)
    removed, header_index = _remove_context_insights(
        insights,
        updates.get("remove", []),
        header_index,
    )
    added, header_index = _apply_context_additions(
        insights,
        updates.get("add", []),
        header_index=header_index,
        now=now,
        source=source,
    )
    settled = _set_context_settled(
        insights,
        updates.get("settle", []),
        header_index,
        settled=True,
    )
    unsettled = _set_context_settled(
        insights,
        updates.get("unsettle", []),
        header_index,
        settled=False,
    )
    return removed or added or settled or unsettled


def _store_dimension_context_update(
    all_contexts: dict[str, DimensionContext],
    dim_key: str,
    updates: dict,
    *,
    now: str,
    source: str,
) -> None:
    ctx: DimensionContext = all_contexts.get(dim_key, {})
    is_new = dim_key not in all_contexts
    insights: list[ContextInsight] = list(ctx.get("insights", []))
    changed = _apply_context_update_ops(insights, updates, now=now, source=source)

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
        _store_dimension_context_update(
            all_contexts, dim_key, updates, now=now, source=source
        )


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
