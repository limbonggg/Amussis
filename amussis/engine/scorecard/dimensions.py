"""Dimension projection policy for scorecard rendering."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.base.rounding import display_score
from amussis.engine.contracts.review_dimensions.metadata import dimension_weight
from .policy import (
    DEFAULT_ELEGANCE_COMPONENTS,
    ELEGANCE_COMPONENTS_BY_LANG,
    SCORECARD_MAX_DIMENSIONS,
    subjective_scorecard_order,
)


from amussis.engine.state_lang import resolve_state_lang


def resolve_scorecard_lang(state: dict) -> str | None:
    """Best-effort current scan language key for scorecard display policy.

    One precedence for every state-language question lives in
    :func:`amussis.engine.state_lang.resolve_state_lang`
    (``scan_history`` > lone ``lang_capabilities`` key > ``work_items``
    majority); this entry point delegates so the scorecard can never drift
    from the scoring side again.
    """
    return resolve_state_lang(state)


def is_unassessed_subjective_placeholder(data: dict) -> bool:
    """Whether *data* is a subjective dimension with no evidence yet.

    Persisted placeholder metadata is authoritative: a flagged row is
    unassessed even when its score is non-zero or it is a collapsed aggregate.
    An explicit ``placeholder: False`` marks a measured zero as real. Without
    the flag, only a zero score with no failures and no checks (absent or
    numeric zero) is a placeholder; a measured zero with checks stays visible.

    A malformed ``detectors`` or ``subjective_assessment`` value reads as
    absent, so the answer is ``False``: "I cannot tell that this is a
    placeholder" must not be reported as "it is one", which would hide a real
    measurement from the scorecard.
    """
    detectors = data.get("detectors")
    if not isinstance(detectors, dict) or "subjective_assessment" not in detectors:
        return False
    meta = detectors.get("subjective_assessment")
    if not isinstance(meta, dict):
        return False
    if "placeholder" in meta:
        return meta.get("placeholder") is True
    score = coerce_number(data.get("score", 0))
    if score != 0:
        return False
    failing = coerce_number(data.get("failing", 0))
    if failing != 0:
        return False
    if "checks" not in data:
        return True
    return coerce_number(data["checks"]) == 0


def _is_partial_aggregate_placeholder(
    data: dict, source_dims: dict[str, dict]
) -> bool:
    """Whether a collapsed aggregate carries an unassessed component.

    The aggregate copies the any-component placeholder flag and component
    names but has no single-dimension key. Display keeps it visible only when
    at least one component is measured; the suffix reports the gap.
    """
    meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    components = coerce_sequence(meta.get("components"))
    return (
        meta.get("placeholder") is True
        and "dimension_key" not in meta
        and any(
            isinstance(component, str)
            and component in source_dims
            and not is_unassessed_subjective_placeholder(source_dims[component])
            for component in components
        )
    )


def _elegance_score_components(
    elegance_rows: list[tuple[str, dict]],
) -> list[tuple[float, float]] | None:
    components: list[tuple[float, float]] = []
    for _, data in elegance_rows:
        score = coerce_number(data.get("score"))
        strict = coerce_number(data.get("strict", score))
        if score is None or strict is None:
            return None
        components.append((score, strict))
    return components


def _elegance_row_weight(data: dict) -> float:
    # Weight resolution mirrors ``_subjective_dimension_weight`` exactly:
    # the persisted ``configured_weight`` wins when present — 0.0 for
    # placeholder rows, which is how the pool excludes unassessed
    # dimensions — then the canonical key lookup, then the 1.0 default.
    detector_payload = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    configured = detector_payload.get("configured_weight")
    if isinstance(configured, (int, float)) and not isinstance(configured, bool):
        return max(0.0, float(configured))
    key = detector_payload.get("dimension_key")
    return dimension_weight(key) if isinstance(key, str) and key else 1.0


def _weighted_display_average(
    components: list[tuple[float, float]], weights: list[float]
) -> tuple[float, float]:
    total_weight = sum(weights)
    score_avg = display_score(
        sum(score * w for (score, _), w in zip(components, weights)) / total_weight
    )
    strict_avg = display_score(
        sum(strict * w for (_, strict), w in zip(components, weights)) / total_weight
    )
    return score_avg, strict_avg


def _unweighted_display_average(
    components: list[tuple[float, float]], count: int
) -> tuple[float, float]:
    score_avg = display_score(sum(score for score, _ in components) / count)
    strict_avg = display_score(sum(strict for _, strict in components) / count)
    return score_avg, strict_avg


def _elegance_totals(
    elegance_rows: list[tuple[str, dict]],
) -> tuple[int, int, int]:
    checks_total = sum(
        int(coerce_number(data.get("checks"), default=0.0)) for _, data in elegance_rows
    )
    issues_total = sum(
        int(coerce_number(data.get("failing"), default=0.0)) for _, data in elegance_rows
    )
    tier = max(
        int(coerce_number(data.get("tier"), default=4.0)) for _, data in elegance_rows
    )
    return checks_total, issues_total, tier


def _elegance_label(remaining_rows: list[tuple[str, dict]]) -> str:
    if any(name.lower() == "elegance" for name, _ in remaining_rows):
        return "Elegance (combined)"
    return "Elegance"


def _combined_elegance_entry(
    elegance_rows: list[tuple[str, dict]],
    *,
    components: list[tuple[float, float]],
    weights: list[float],
    label: str,
) -> tuple[str, dict[str, Any]]:
    # Weight the collapse the same way the scoring math weights the pool:
    # an unweighted mean would display a different aggregate than the
    # weighted pool computes.
    if sum(weights) > 0:
        score_avg, strict_avg = _weighted_display_average(components, weights)
    else:
        score_avg, strict_avg = _unweighted_display_average(
            components, len(elegance_rows)
        )
    checks_total, issues_total, tier = _elegance_totals(elegance_rows)
    placeholder_flags = [
        is_unassessed_subjective_placeholder(data) for _, data in elegance_rows
    ]
    pass_rate = round(score_avg / 100.0, 4)
    combined_entry: dict[str, Any] = {
        "score": score_avg,
        "strict": strict_avg,
        "checks": checks_total,
        "failing": issues_total,
        "tier": tier,
        "detectors": {
            "subjective_assessment": {
                "potential": checks_total,
                "pass_rate": pass_rate,
                "failing": issues_total,
                "weighted_failures": round(checks_total * (1 - pass_rate), 4),
                "components": [name for name, _ in elegance_rows],
            }
        },
    }
    combined_entry["detectors"]["subjective_assessment"]["placeholder"] = any(
        placeholder_flags
    )
    combined_entry["detectors"]["subjective_assessment"]["components"] = [
        name for name, _ in elegance_rows
    ]
    return label, combined_entry


def collapse_elegance_dimensions(
    active_dims: list[tuple[str, dict]],
    *,
    lang_key: str | None,
) -> list[tuple[str, dict]]:
    """Collapse High/Mid/Low elegance rows into one aggregate display row."""
    component_names = set(
        ELEGANCE_COMPONENTS_BY_LANG.get(lang_key or "", DEFAULT_ELEGANCE_COMPONENTS)
    )
    elegance_rows = [
        (name, data) for name, data in active_dims if name in component_names
    ]
    if not elegance_rows:
        return active_dims

    remaining_rows = [
        (name, data) for name, data in active_dims if name not in component_names
    ]
    components = _elegance_score_components(elegance_rows)
    if components is None:
        return active_dims
    weights = [_elegance_row_weight(data) for _, data in elegance_rows]
    combined = _combined_elegance_entry(
        elegance_rows,
        components=components,
        weights=weights,
        label=_elegance_label(remaining_rows),
    )
    return [*remaining_rows, combined]


def _extras_sort_key(item: tuple[str, dict]) -> tuple[bool, float, str]:
    """Sort extras worst-first, keeping unreadable rows rather than dropping them.

    The cap drops the healthiest rows. A row whose stored score is unreadable has
    unknown severity, so it sorts ahead of every readable row: hiding it would
    present the scorecard as cleaner than the evidence supports.
    """
    value = coerce_number(item[1].get("strict", item[1].get("score")))
    return (value is not None, 0.0 if value is None else value, item[0])


def _is_subjective_row(data: dict) -> bool:
    return "subjective_assessment" in coerce_mapping(data.get("detectors"))


def _select_subjective_rows(
    subjective: list[tuple[str, dict]],
    preferred_order: Sequence[str],
    budget: int,
) -> list[tuple[str, dict]]:
    remaining = {name: (name, data) for name, data in subjective}
    selected: list[tuple[str, dict]] = []
    for name in preferred_order:
        row = remaining.pop(name, None)
        if row is None:
            continue
        selected.append(row)
        if len(selected) >= budget:
            break

    if len(selected) < budget and remaining:
        extras = sorted(
            remaining.values(),
            key=_extras_sort_key,
        )
        selected.extend(extras[: budget - len(selected)])
    return selected


def limit_scorecard_dimensions(
    active_dims: list[tuple[str, dict]],
    *,
    lang_key: str | None,
    max_rows: int = SCORECARD_MAX_DIMENSIONS,
) -> list[tuple[str, dict]]:
    """Limit scorecard rows with language-specific subjective priority."""
    if len(active_dims) <= max_rows:
        return active_dims

    mechanical = [
        (name, data) for name, data in active_dims if not _is_subjective_row(data)
    ]
    subjective = [
        (name, data) for name, data in active_dims if _is_subjective_row(data)
    ]
    if len(mechanical) >= max_rows:
        return mechanical[:max_rows]

    budget = max_rows - len(mechanical)
    preferred_order = subjective_scorecard_order(lang_key)
    selected = _select_subjective_rows(subjective, preferred_order, budget)
    return [*mechanical, *selected]


def _has_scored_data(data: dict) -> bool:
    """Whether a dimension carries scored evidence.

    Absent checks means no evidence (the historical filter). A present but
    unreadable count is *not* evidence of absence, so the row stays visible
    instead of disappearing from the scorecard as if it were unassessed.
    """
    if "checks" not in data:
        return False
    checks = coerce_number(data["checks"])
    return checks is None or checks > 0


def prepare_scorecard_dimensions(state: dict) -> list[tuple[str, dict]]:
    """Prepare scorecard rows (active, elegance-collapsed, capped).

    Dimensions are derived dynamically from what the scoring engine produced
    in ``dimension_scores`` — no per-language hard-coded dimension list.
    Unassessed subjective placeholders are excluded so the scorecard only
    shows dimensions with real data; a collapsed aggregate with an unassessed
    component stays visible because its measured components are real data.
    """
    dim_scores = coerce_mapping(state.get("dimension_scores"))

    all_dims = [
        (name, data) for name, data in dim_scores.items() if isinstance(data, dict)
    ]
    source_dims = dict(all_dims)

    lang_key = resolve_scorecard_lang(state)
    all_dims = collapse_elegance_dimensions(all_dims, lang_key=lang_key)

    active_dims = [
        (name, data)
        for name, data in all_dims
        if _has_scored_data(data)
        and (
            not is_unassessed_subjective_placeholder(data)
            or _is_partial_aggregate_placeholder(data, source_dims)
        )
    ]
    active_dims = limit_scorecard_dimensions(active_dims, lang_key=lang_key)
    active_dims.sort(key=lambda x: (0 if x[0] == "File health" else 1, x[0]))
    return active_dims


__all__ = [
    "SCORECARD_MAX_DIMENSIONS",
    "collapse_elegance_dimensions",
    "prepare_scorecard_dimensions",
    "limit_scorecard_dimensions",
    "resolve_scorecard_lang",
]
