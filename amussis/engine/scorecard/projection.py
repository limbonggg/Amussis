"""Canonical scorecard projection helpers shared across app/engine code."""

from __future__ import annotations

import re

from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_number,
    coerce_percent,
    coerce_sequence,
)
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from .dimensions import is_unassessed_subjective_placeholder
from .rows import (
    scorecard_dimension_rows,
)

_COMPONENT_TO_DIMENSION: dict[str, str] = {
    "abstraction leverage": "abstraction_fitness",
    "indirection cost": "abstraction_fitness",
    "interface honesty": "abstraction_fitness",
    "delegation density": "abstraction_fitness",
    "definition directness": "abstraction_fitness",
    "type discipline": "abstraction_fitness",
}


def dimension_cli_key(dimension_name: str) -> str:
    """Map a display name to a review --dimensions CLI key."""
    cleaned = dimension_name.replace(" (subjective)", "").strip()
    lowered = cleaned.lower()
    if lowered in _COMPONENT_TO_DIMENSION:
        return _COMPONENT_TO_DIMENSION[lowered]
    for key, display in DISPLAY_NAMES.items():
        if display.lower() == lowered:
            return key
    return re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")


def _subjective_meta(data: dict) -> dict:
    """Read a dimension's subjective-assessment metadata, however malformed."""
    return coerce_mapping(coerce_mapping(data.get("detectors")).get("subjective_assessment"))


def scorecard_dimension_cli_keys(name: str, data: dict) -> list[str]:
    """Map scorecard subjective display names to review --dimensions keys."""
    if name in ("Elegance", "Elegance (combined)"):
        components = coerce_sequence(_subjective_meta(data).get("components"))
        if components:
            keys = [dimension_cli_key(component) for component in components]
        else:
            keys = [
                "high_level_elegance",
                "mid_level_elegance",
                "low_level_elegance",
            ]
    elif name in ("Abstraction fit", "Abstraction fit (combined)"):
        components = coerce_sequence(_subjective_meta(data).get("components"))
        if components:
            keys = [dimension_cli_key(component) for component in components]
        else:
            keys = ["abstraction_fitness"]
    else:
        keys = [dimension_cli_key(name)]

    seen: set[str] = set()
    ordered: list[str] = []
    for key in keys:
        if not key or key in seen:
            continue
        ordered.append(key)
        seen.add(key)
    return ordered


def _is_partial_aggregate_placeholder(assessment_meta: dict) -> bool:
    """Whether collapsed-aggregate metadata carries an unassessed component.

    ``collapse_elegance_dimensions`` copies the any-component placeholder flag
    and component names onto the aggregate, but gives it no single-dimension
    key. A raw row keeps its ``dimension_key`` (and may carry component labels
    of its own), so a stale flag there cannot hide a real nonzero measurement.
    """
    return (
        assessment_meta.get("placeholder") is True
        and "dimension_key" not in assessment_meta
        and bool(coerce_sequence(assessment_meta.get("components")))
    )


def _subjective_entry_stale(
    data: dict,
    *,
    include_data_stale: bool,
    dim_key: str,
    assessments: dict,
) -> bool:
    if include_data_stale and data.get("stale"):
        return True
    assessment = assessments.get(dim_key) if dim_key else None
    return isinstance(assessment, dict) and bool(
        assessment.get("needs_review_refresh")
    )


def _is_subjective_data(
    name: object, data: dict, display_names: set[str]
) -> bool:
    detectors = coerce_mapping(data.get("detectors"))
    return (
        "subjective_assessment" in detectors
        or str(name).strip().lower() in display_names
    )


def _resolve_dim_scores(
    state: dict, dim_scores: dict | None
) -> dict | None:
    if dim_scores is None:
        dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not isinstance(dim_scores, dict) or not dim_scores:
        return None
    return dim_scores


def _subjective_entry(
    name: str,
    data: dict,
    *,
    assessments: dict,
    include_data_stale: bool,
) -> dict:
    """Build one subjective entry with the shared score/placeholder rules.

    ``include_data_stale`` carries the one intentional difference between the
    enumeration and the scorecard display pipelines: only enumeration honors a
    row-level ``stale`` flag.
    """
    score_value = coerce_percent(data.get("score"))
    score = 0.0 if score_value is None else score_value
    strict = coerce_percent(data["strict"]) if "strict" in data else score
    assessment_meta = _subjective_meta(data)
    placeholder = is_unassessed_subjective_placeholder(
        data
    ) or _is_partial_aggregate_placeholder(assessment_meta)
    dim_key = assessment_meta.get("dimension_key", "") or dimension_cli_key(name)
    stale = _subjective_entry_stale(
        data,
        include_data_stale=include_data_stale,
        dim_key=dim_key,
        assessments=assessments,
    )
    return {
        "name": name,
        "score": score,
        "strict": strict,
        "checks": int(coerce_number(data.get("checks"), default=0.0) or 0),
        "failing": coerce_count(data.get("failing")),
        "tier": int(coerce_number(data.get("tier"), default=4.0) or 4),
        "placeholder": placeholder,
        "stale": stale,
        "dimension_key": dim_key,
        "cli_keys": scorecard_dimension_cli_keys(name, data),
        "components": list(coerce_sequence(assessment_meta.get("components"))),
    }


def all_subjective_entries(
    state: dict,
    *,
    dim_scores: dict | None = None,
) -> list[dict]:
    """Return ALL subjective dimension entries, bypassing the display pipeline.

    Unlike ``scorecard_subjective_entries`` this reads ``dimension_scores``
    directly — no elegance collapsing, no row-count limit, no placeholder
    hiding.  Use this for *enumeration* (work-queue construction, stale/
    under-target detection) where every individual dimension must be visible.
    """
    scores = _resolve_dim_scores(state, dim_scores)
    if scores is None:
        return []

    assessments = coerce_mapping(state.get("subjective_assessments"))
    subjective_display_names = {display.lower() for display in DISPLAY_NAMES.values()}

    entries: list[dict] = []
    for name, data in scores.items():
        if not isinstance(data, dict):
            continue
        if not _is_subjective_data(name, data, subjective_display_names):
            continue
        entries.append(
            _subjective_entry(
                name,
                data,
                assessments=assessments,
                include_data_stale=True,
            )
        )
    return entries


def scorecard_subjective_entries(
    state: dict,
    *,
    dim_scores: dict | None = None,
) -> list[dict]:
    """Return scorecard-subjective entries with score/strict/placeholder metadata.

    WARNING: This function routes through the scorecard *display* pipeline
    (elegance collapsing, 20-row cap, placeholder hiding).  For enumeration
    of all individual dimensions (work-queue, stale/under-target detection),
    use ``all_subjective_entries`` instead.
    """
    rows = scorecard_dimension_rows(state, dim_scores=dim_scores)
    assessments = coerce_mapping(state.get("subjective_assessments"))
    subjective_display_names = {display.lower() for display in DISPLAY_NAMES.values()}
    subjective_display_names.update({"elegance", "elegance (combined)"})

    entries: list[dict] = []
    for name, data in rows:
        if not _is_subjective_data(name, data, subjective_display_names):
            continue
        entries.append(
            _subjective_entry(
                name,
                data,
                assessments=assessments,
                include_data_stale=False,
            )
        )
    return entries


def _row_score_and_strict(data: dict) -> tuple[float, float]:
    score_value = coerce_percent(data.get("score"))
    score = 0.0 if score_value is None else score_value
    strict_value = coerce_percent(data["strict"]) if "strict" in data else score
    strict = 0.0 if strict_value is None else strict_value
    return score, strict


def _row_tier(data: dict, tier_default: int) -> int:
    return (
        int(coerce_number(data.get("tier"), default=float(tier_default)))
        or tier_default
    )


def _base_dimension_entry(
    name: str, data: dict, subjective: bool
) -> dict[str, object]:
    score, strict = _row_score_and_strict(data)
    tier_default = 4 if subjective else 3
    return {
        "name": name,
        "score": score,
        "strict": strict,
        "checks": int(coerce_number(data.get("checks"), default=0.0)),
        "failing": int(coerce_number(data.get("failing"), default=0.0)),
        "tier": _row_tier(data, tier_default),
        "subjective": subjective,
    }


def _string_list(value: object) -> list[str]:
    items = value if isinstance(value, (list, tuple)) else ()
    return [str(item) for item in items if isinstance(item, str) and item]


def _partial_scope_fields(data: dict) -> dict[str, object]:
    return {
        "partial_detectors": _string_list(data.get("partial_detectors")),
        "partial_scopes": _string_list(data.get("partial_scopes")),
    }


def _add_subjective_fields(entry: dict, sub: dict) -> None:
    entry["placeholder"] = bool(sub.get("placeholder"))
    entry["cli_keys"] = list(sub.get("cli_keys", []))


def scorecard_dimensions_payload(
    state: dict,
    *,
    dim_scores: dict | None = None,
) -> list[dict]:
    """Serialize scorecard rows for JSON/query outputs."""
    subjective_by_name = {
        entry["name"]: entry
        for entry in scorecard_subjective_entries(state, dim_scores=dim_scores)
    }
    payload: list[dict] = []
    for name, data in scorecard_dimension_rows(state, dim_scores=dim_scores):
        subjective = name in subjective_by_name
        entry = _base_dimension_entry(name, data, subjective)
        if subjective:
            _add_subjective_fields(entry, subjective_by_name[name])
        if data.get("partial_scope"):
            entry["partial_scope"] = True
            entry.update(_partial_scope_fields(data))
        payload.append(entry)
    return payload


__all__ = [
    "all_subjective_entries",
    "dimension_cli_key",
    "scorecard_dimension_cli_keys",
    "scorecard_dimension_rows",
    "scorecard_dimensions_payload",
    "scorecard_subjective_entries",
]
