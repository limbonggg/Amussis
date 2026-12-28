"""Scope and queue helpers for show command selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from amussis import state as state_mod
from amussis.base import registry as registry_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.base.exception_sets import EXIT_USAGE, CommandError
from amussis.state_scoring import DIMENSIONS
from amussis.state_scoring import DISPLAY_NAMES
from amussis.state_io import StateModel, work_items_of
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_issue_items,
    build_work_queue,
    scope_matches,
)


@dataclass(frozen=True)
class ResolvedEntity:
    """Classifies what the user's show pattern refers to."""

    kind: str
    pattern: str
    display_name: str
    detectors: tuple[str, ...] = ()
    is_subjective: bool = False


def _resolve_special_view(pattern: str, lowered: str) -> ResolvedEntity | None:
    if lowered not in ("concerns", "subjective", "subjective_review"):
        return None
    return ResolvedEntity(
        kind="special_view",
        pattern=pattern,
        display_name=pattern,
    )


def _resolve_mechanical_dimension(pattern: str, lowered: str) -> ResolvedEntity | None:
    lookup = _build_dimension_lookup()
    detectors = lookup.get(lowered) or lookup.get(pattern.lower())
    if not detectors:
        return None
    dim_display = pattern
    for dim in DIMENSIONS:
        dim_lowered = dim.name.lower().replace(" ", "_")
        if dim.name.lower() == lowered or dim_lowered == lowered:
            dim_display = dim.name
            break
    return ResolvedEntity(
        kind="dimension",
        pattern=pattern,
        display_name=dim_display,
        detectors=tuple(detectors),
        is_subjective=False,
    )


def _resolve_subjective_dimension(
    pattern: str,
    lowered: str,
    state: StateModel,
) -> ResolvedEntity | None:
    display_name = DISPLAY_NAMES.get(lowered)
    if not display_name:
        for key in coerce_mapping(state.get("dimension_scores")):
            if key.lower().replace(" ", "_") == lowered:
                display_name = key
                break
    if not display_name:
        return None
    dim_data, display_name = _lookup_dimension_score(state, display_name)
    is_subj = "subjective_assessment" in coerce_mapping(
        coerce_mapping(dim_data).get("detectors")
    )
    return ResolvedEntity(
        kind="dimension",
        pattern=pattern,
        display_name=display_name,
        detectors=(),
        is_subjective=is_subj,
    )


def resolve_entity(pattern: str, state: StateModel) -> ResolvedEntity:
    """Classify a user pattern as a dimension, special view, or passthrough.

    Resolution priority:
    1. Special views: "concerns", "subjective", "subjective_review"
    2. Mechanical dimension name (from DIMENSIONS)
    3. Subjective dimension name (from DISPLAY_NAMES / dimension_scores)
    4. Everything else: file_or_pattern passthrough
    """
    lowered = pattern.strip().lower().replace(" ", "_")

    special_view = _resolve_special_view(pattern, lowered)
    if special_view is not None:
        return special_view

    mechanical = _resolve_mechanical_dimension(pattern, lowered)
    if mechanical is not None:
        return mechanical

    subjective = _resolve_subjective_dimension(pattern, lowered, state)
    if subjective is not None:
        return subjective

    return ResolvedEntity(
        kind="file_or_pattern",
        pattern=pattern,
        display_name=pattern,
    )


def _dimension_detectors(dim: Any) -> list[str]:
    return list(dim.detectors) if hasattr(dim, "detectors") else []


def _register_dimension_entry(lookup: dict[str, list[str]], dim: Any) -> None:
    detectors = _dimension_detectors(dim)
    lowered = dim.name.lower()
    lookup[lowered] = detectors
    key = lowered.replace(" ", "_")
    if key not in lookup:
        lookup[key] = detectors


def _display_name_matches(
    dim: Any, normalized_key: str, normalized_display: str
) -> bool:
    dim_lower = dim.name.lower()
    return normalized_display == dim_lower or normalized_key == dim_lower.replace(" ", "_")


def _register_display_aliases(
    lookup: dict[str, list[str]], key: str, display: str
) -> None:
    normalized_key = key.lower().replace(" ", "_")
    normalized_display = display.lower()
    for dim in DIMENSIONS:
        if not _display_name_matches(dim, normalized_key, normalized_display):
            continue
        detectors = _dimension_detectors(dim)
        if normalized_key not in lookup:
            lookup[normalized_key] = detectors
        if normalized_display not in lookup:
            lookup[normalized_display] = detectors


def _build_dimension_lookup() -> dict[str, list[str]]:
    """Build a map from dimension name/key (lowered) to detector names."""
    lookup: dict[str, list[str]] = {}
    for dim in DIMENSIONS:
        _register_dimension_entry(lookup, dim)
    for key, display in DISPLAY_NAMES.items():
        _register_display_aliases(lookup, key, display)
    return lookup


def _lookup_dimension_score(
    state: StateModel, display_name: str,
) -> tuple[dict[str, Any], str]:
    """Find dimension_scores entry with case-insensitive fallback.

    Returns (dim_data_dict, resolved_display_name).
    """
    lowered = display_name.lower().replace(" ", "_")
    dim_data = (coerce_mapping(state.get("dimension_scores"))).get(display_name, {})
    if not dim_data:
        for ds_key, ds_val in (coerce_mapping(state.get("dimension_scores"))).items():
            if ds_key.lower().replace(" ", "_") == lowered:
                dim_data = ds_val
                display_name = ds_key
                break
    return dim_data, display_name


def _detector_names_hint() -> str:
    """Return a compact list of detector names for the help message."""
    names = tuple(getattr(registry_mod, "_DISPLAY_ORDER", ()))
    if names:
        return ", ".join(names[:10]) + (", ..." if len(names) > 10 else "")
    return "smells, structural, security, review, ..."


def resolve_show_scope(args: object) -> tuple[str, str, str | None]:
    """Resolve pattern/status/scope for a show invocation.

    A missing pattern is a usage error unless ``--chronic`` was given, in
    which case the scope stays ``None`` — chronic selects reopeners by
    ``reopen_count``, not by pattern. The old code echoed a literal
    ``"<chronic>"`` placeholder here and the no-match renderer printed
    "No open issues matching: <chronic>", a dead token presented as a
    pattern the user typed.
    """
    chronic = getattr(args, "chronic", False)
    pattern = args.pattern
    status_filter = "open" if chronic else getattr(args, "status", "open")
    if chronic:
        return pattern or "", status_filter, pattern
    if not pattern:
        raise CommandError(
            "Pattern required (or use --chronic). Try: amussis show --help",
            exit_code=EXIT_USAGE,
        )
    return pattern, status_filter, pattern


def load_matches(
    state: StateModel,
    *,
    scope: str | None,
    status_filter: str,
    chronic: bool,
) -> list[dict[str, Any]]:
    """Load matching issues for an exploratory show query.

    Unlike execution queues, show should surface persisted matching issues even
    when a detector has a higher standalone confidence threshold.
    """
    issue_map = work_items_of(state) or coerce_mapping(state.get("issues"))
    if not isinstance(issue_map, dict) or not issue_map:
        queue = build_work_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                scope=scope,
                status=status_filter,
                include_subjective=False,
                chronic=chronic,
            ),
        )
        return [item for item in queue.get("items", []) if item.get("kind") == "issue"]
    return build_issue_items(
        state,
        scan_path=scan_path_of(state),
        status_filter=status_filter,
        scope=scope,
        chronic=chronic,
        forced_ids=_matching_issue_ids_for_scope(state, scope),
    )


def _issue_scope_candidate(
    issue_id: object, issue: object
) -> dict[str, Any] | None:
    if not isinstance(issue_id, str) or not isinstance(issue, dict):
        return None
    item = dict(issue)
    item["id"] = issue_id
    item.setdefault("kind", "issue")
    return item


def _matching_issue_ids_for_scope(
    state: StateModel,
    scope: str | None,
) -> set[str]:
    """Return persisted IDs matching a show scope, bypassing queue thresholds."""
    issue_map: object = work_items_of(state) or coerce_mapping(state.get("issues"))
    if not isinstance(issue_map, dict):
        return set()
    if not scope:
        return {issue_id for issue_id in issue_map if isinstance(issue_id, str)}

    matched: set[str] = set()
    for issue_id, issue in issue_map.items():
        item = _issue_scope_candidate(issue_id, issue)
        if item is not None and scope_matches(item, scope):
            matched.add(issue_id)
    return matched


def resolve_noise(
    config: ConfigView,
    matches: list[dict[str, Any]],
    *,
    no_budget: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int], int, int, str | None]:
    """Apply detector/global noise budget to show matches.

    When *no_budget* is True, all matches are surfaced (nothing hidden).
    """
    if no_budget:
        return (
            matches,
            {},
            0,
            0,
            None,
        )
    noise_budget, global_noise_budget, budget_warning = (
        state_mod.resolve_issue_noise_settings(config)
    )
    surfaced_matches, hidden_by_detector = state_mod.apply_issue_noise_budget(
        matches,
        budget=noise_budget,
        global_budget=global_noise_budget,
    )
    return (
        surfaced_matches,
        hidden_by_detector,
        noise_budget,
        global_noise_budget,
        budget_warning,
    )


__all__ = [
    "ResolvedEntity",
    "_detector_names_hint",
    "_lookup_dimension_score",
    "load_matches",
    "resolve_entity",
    "resolve_noise",
    "resolve_show_scope",
]
