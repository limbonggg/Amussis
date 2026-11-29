"""Dimension projection policy for scorecard rendering."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.rounding import display_score
from amussis.engine.planning.scorecard_policy import (
    DEFAULT_ELEGANCE_COMPONENTS,
    ELEGANCE_COMPONENTS_BY_LANG,
    SCORECARD_MAX_DIMENSIONS,
    SUBJECTIVE_SCORECARD_ORDER_BY_LANG,
    SUBJECTIVE_SCORECARD_ORDER_DEFAULT,
)


def _lang_from_scan_history(state: dict) -> str | None:
    history = state.get("scan_history")
    if not isinstance(history, list):
        return None
    for entry in reversed(history):
        if not isinstance(entry, dict):
            continue
        lang = entry.get("lang")
        if isinstance(lang, str) and lang.strip():
            return lang.strip().lower()
    return None


def _lang_from_capabilities(state: dict) -> str | None:
    capabilities = state.get("lang_capabilities")
    if not isinstance(capabilities, dict) or len(capabilities) != 1:
        return None
    only_lang = next(iter(capabilities.keys()))
    if isinstance(only_lang, str) and only_lang.strip():
        return only_lang.strip().lower()
    return None


def _lang_from_issues(state: dict) -> str | None:
    issues = state.get("work_items")
    if not isinstance(issues, dict):
        return None
    counts: dict[str, int] = {}
    for issue in issues.values():
        if not isinstance(issue, dict):
            continue
        lang = issue.get("lang")
        if not isinstance(lang, str) or not lang.strip():
            continue
        key = lang.strip().lower()
        counts[key] = counts.get(key, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    return None


def resolve_scorecard_lang(state: dict) -> str | None:
    """Best-effort current scan language key for scorecard display policy."""
    return (
        _lang_from_scan_history(state)
        or _lang_from_capabilities(state)
        or _lang_from_issues(state)
    )


def is_unassessed_subjective_placeholder(data: dict) -> bool:
    """Whether *data* is a subjective dimension with no evidence yet.

    A malformed ``detectors`` value reads as absent, so the answer is ``False``:
    "I cannot tell that this is a placeholder" must not be reported as "it is
    one", which would hide a real measurement from the scorecard.
    """
    detectors = coerce_mapping(data.get("detectors"))
    return (
        "subjective_assessment" in detectors
        and data.get("score", 0) == 0
        and data.get("failing", 0) == 0
    )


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
    count = len(elegance_rows)
    components: list[tuple[float, float]] = []
    for _, data in elegance_rows:
        score = coerce_number(data.get("score"))
        strict = coerce_number(data.get("strict", score))
        if score is None or strict is None:
            # Averaging would need a number that is not there, and the old
            # 100.0 default reported the collapsed row as perfect. Leave the
            # components visible instead of inventing an aggregate.
            return active_dims
        components.append((score, strict))
    score_avg = display_score(sum(score for score, _ in components) / count)
    strict_avg = display_score(sum(strict for _, strict in components) / count)
    checks_total = sum(
        int(coerce_number(data.get("checks"), default=0.0)) for _, data in elegance_rows
    )
    issues_total = sum(
        int(coerce_number(data.get("failing"), default=0.0)) for _, data in elegance_rows
    )
    tier = max(
        int(coerce_number(data.get("tier"), default=4.0)) for _, data in elegance_rows
    )
    placeholder_flags = [
        bool(
            coerce_mapping(
                coerce_mapping(data.get("detectors")).get("subjective_assessment")
            ).get("placeholder")
        )
        for _, data in elegance_rows
    ]

    label = "Elegance"
    if any(name.lower() == label.lower() for name, _ in remaining_rows):
        label = "Elegance (combined)"

    pass_rate = round(score_avg / 100.0, 4)
    combined_entry = {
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
    return [*remaining_rows, (label, combined_entry)]


def _extras_sort_key(item: tuple[str, dict]) -> tuple[bool, float, str]:
    """Sort extras worst-first, keeping unreadable rows rather than dropping them.

    The cap drops the healthiest rows. A row whose stored score is unreadable has
    unknown severity, so it sorts ahead of every readable row: hiding it would
    present the scorecard as cleaner than the evidence supports.
    """
    value = coerce_number(item[1].get("strict", item[1].get("score")))
    return (value is not None, 0.0 if value is None else value, item[0])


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
        (name, data)
        for name, data in active_dims
        if "subjective_assessment" not in coerce_mapping(data.get("detectors"))
    ]
    subjective = [
        (name, data)
        for name, data in active_dims
        if "subjective_assessment" in coerce_mapping(data.get("detectors"))
    ]
    if len(mechanical) >= max_rows:
        return mechanical[:max_rows]

    budget = max_rows - len(mechanical)
    preferred_order = SUBJECTIVE_SCORECARD_ORDER_BY_LANG.get(
        lang_key or "",
        SUBJECTIVE_SCORECARD_ORDER_DEFAULT,
    )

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
    Unassessed subjective placeholders (score 0, no issues) are excluded so
    the scorecard only shows dimensions that have real data.
    """
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    if not isinstance(dim_scores, dict):
        return []

    all_dims = [
        (name, data) for name, data in dim_scores.items() if isinstance(data, dict)
    ]

    lang_key = resolve_scorecard_lang(state)
    all_dims = collapse_elegance_dimensions(all_dims, lang_key=lang_key)

    # Show dimensions with real data; skip unassessed subjective placeholders.
    active_dims = [
        (name, data)
        for name, data in all_dims
        if _has_scored_data(data) and not is_unassessed_subjective_placeholder(data)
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
