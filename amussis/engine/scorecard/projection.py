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
    placeholder = bool(
        assessment_meta.get("placeholder")
        or (
            score == 0
            and (coerce_number(data.get("failing"), default=0.0) or 0.0) == 0
            and (coerce_number(data.get("checks"), default=0.0) or 0.0) == 0
        )
    )
    dim_key = assessment_meta.get("dimension_key", "") or dimension_cli_key(name)
    stale = bool(data.get("stale")) if include_data_stale else False
    stale = stale or bool(
        dim_key
        and isinstance(assessments.get(dim_key), dict)
        and assessments[dim_key].get("needs_review_refresh")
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
    if dim_scores is None:
        dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not isinstance(dim_scores, dict) or not dim_scores:
        return []

    assessments = coerce_mapping(state.get("subjective_assessments"))
    subjective_display_names = {display.lower() for display in DISPLAY_NAMES.values()}

    entries: list[dict] = []
    for name, data in dim_scores.items():
        if not isinstance(data, dict):
            continue
        detectors = coerce_mapping(data.get("detectors"))
        is_subjective = (
            "subjective_assessment" in detectors
            or str(name).strip().lower() in subjective_display_names
        )
        if not is_subjective:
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
        detectors = coerce_mapping(data.get("detectors"))
        lowered_name = str(name).strip().lower()
        is_subjective = (
            "subjective_assessment" in detectors
            or lowered_name in subjective_display_names
        )
        if not is_subjective:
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
        score = coerce_percent(data.get("score"))
        score = 0.0 if score is None else score
        strict_value = coerce_percent(data["strict"]) if "strict" in data else score
        strict = 0.0 if strict_value is None else strict_value
        subjective = name in subjective_by_name
        tier_default = 4 if subjective else 3
        entry = {
            "name": name,
            "score": score,
            "strict": strict,
            "checks": int(coerce_number(data.get("checks"), default=0.0)),
            "failing": int(coerce_number(data.get("failing"), default=0.0)),
            "tier": int(coerce_number(data.get("tier"), default=float(tier_default)))
            or tier_default,
            "subjective": subjective,
        }
        if subjective:
            sub = subjective_by_name[name]
            entry["placeholder"] = bool(sub.get("placeholder"))
            entry["cli_keys"] = list(sub.get("cli_keys", []))
        if data.get("partial_scope"):
            entry["partial_scope"] = True
            partial_detectors: object = data.get("partial_detectors")
            partial_scopes: object = data.get("partial_scopes")
            entry["partial_detectors"] = [
                str(d)
                for d in (
                    partial_detectors
                    if isinstance(partial_detectors, (list, tuple))
                    else ()
                )
                if isinstance(d, str) and d
            ]
            entry["partial_scopes"] = [
                str(s)
                for s in (
                    partial_scopes
                    if isinstance(partial_scopes, (list, tuple))
                    else ()
                )
                if isinstance(s, str) and s
            ]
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
