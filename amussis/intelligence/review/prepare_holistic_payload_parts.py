"""Payload assembly helpers for holistic review orchestration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from amussis.intelligence.review._prepare.issue_history import (
    ReviewHistoryOptions,
    build_batch_issue_focus,
    build_issue_history_context,
)

from .prepare_batches_collectors import _DIMENSION_FILE_MAPPING
from .prepare_holistic_scope import filter_batches_to_file_scope

if TYPE_CHECKING:
    from amussis.intelligence.review.prepare import HolisticReviewPrepareOptions
    from amussis.state_io import StateModel

_CONCERN_BATCH_DIMENSION = "design_coherence"
# Same bound ``attach_evidence_manifest`` applies to a singleton batch's
# ``evidence_collector_error``; per-dimension errors keep it.
_EVIDENCE_ERROR_MAX_CHARS = 200


def _build_selected_prompts(
    dims: list[str],
    holistic_prompts: dict[str, Any],
    per_file_prompts: dict[str, Any],
) -> dict[str, dict[str, object]]:
    """Build the dimension-to-prompt mapping, preferring holistic prompts."""
    selected: dict[str, dict[str, object]] = {}
    for dim in dims:
        prompt = holistic_prompts.get(dim)
        if prompt is None:
            prompt = per_file_prompts.get(dim)
        if prompt is None:
            continue
        selected[dim] = prompt
    return selected


def _is_non_negative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _candidate_dimension(batch: dict[str, Any]) -> str | None:
    """Return the batch's sole dimension when it may join a family merge.

    Only single-dimension batches for collector-mapped dimensions are
    candidates. A batch carrying explicit scope semantics (``evidence_scope``,
    as the full sweep does) and custom/unmapped dimensions never merge.
    """
    if "evidence_scope" in batch:
        return None
    dimensions = batch.get("dimensions")
    if not isinstance(dimensions, list) or len(dimensions) != 1:
        return None
    dimension = dimensions[0]
    if not isinstance(dimension, str) or dimension not in _DIMENSION_FILE_MAPPING:
        return None
    return dimension


def _focus_item_key(issue: dict[str, Any]) -> str:
    marker = issue.get("id")
    if isinstance(marker, str) and marker:
        return marker
    return repr(issue)


def _dedupe_focus_issues(focuses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    for focus in focuses:
        raw_issues = focus.get("issues")
        if not isinstance(raw_issues, list):
            continue
        for issue in raw_issues:
            if not isinstance(issue, dict):
                continue
            key = _focus_item_key(issue)
            if key in seen:
                continue
            seen.add(key)
            issues.append(issue)
    return issues


def _focus_max_items(
    focuses: list[dict[str, Any]], issues: list[dict[str, Any]]
) -> int:
    limits = [
        focus["max_items"]
        for focus in focuses
        if _is_non_negative_int(focus.get("max_items"))
    ]
    if limits:
        return max(limits)
    return len(issues)


def _merge_issue_focuses(
    focuses: list[dict[str, Any]],
    dimensions: list[str],
) -> dict[str, Any]:
    """Union per-dimension historical focus slices for one family batch."""
    issues = _dedupe_focus_issues(focuses)
    return {
        "dimensions": list(dimensions),
        "max_items": _focus_max_items(focuses, issues),
        "selected_count": len(issues),
        "issues": issues,
    }


def _non_empty_why(batch: dict[str, Any]) -> str | None:
    why = batch.get("why")
    if isinstance(why, str) and str(batch["why"]).strip():
        return str(batch["why"]).strip()
    return None


def _family_why(
    members: list[tuple[str, dict[str, Any]]], family: str
) -> str:
    whys: list[str] = []
    for _dim, batch in members:
        why = _non_empty_why(batch)
        if why:
            whys.append(why)
    if whys:
        return "; ".join(whys)
    return f"{family} review"


def _family_evidence_sections(
    members: list[tuple[str, dict[str, Any]]],
) -> tuple[dict[str, list], dict[str, Any], dict[str, str]]:
    evidence_by_dimension: dict[str, list] = {}
    truncated_by_dimension: dict[str, Any] = {}
    error_by_dimension: dict[str, str] = {}
    for dim, batch in members:
        if "evidence_collector_error" in batch:
            message = str(batch["evidence_collector_error"])
            error_by_dimension[dim] = message[:_EVIDENCE_ERROR_MAX_CHARS]
            continue
        evidence = batch.get("evidence_files")
        if isinstance(evidence, list):
            evidence_by_dimension[dim] = list(evidence)
            if "evidence_files_truncated" in batch:
                truncated_by_dimension[dim] = batch["evidence_files_truncated"]
    return evidence_by_dimension, truncated_by_dimension, error_by_dimension


def _copy_present_key(
    source: dict[str, Any], target: dict[str, Any], key: str
) -> None:
    if key in source:
        target[key] = source[key]


def _copy_concern_owner_fields(
    merged: dict[str, Any], concern_owner: dict[str, Any] | None
) -> None:
    if concern_owner is None:
        return
    if "concern_signals" in concern_owner:
        merged["concern_signals"] = concern_owner["concern_signals"]
        _copy_present_key(concern_owner, merged, "concern_signal_count")
        _copy_present_key(concern_owner, merged, "concern_signals_dropped")
    _copy_present_key(concern_owner, merged, "judgment_finding_counts")
    _copy_present_key(concern_owner, merged, "mechanical_finding_counts")


def _concern_owner(
    members: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any] | None:
    return next(
        (batch for dim, batch in members if dim == _CONCERN_BATCH_DIMENSION),
        None,
    )


def _family_focus(
    members: list[tuple[str, dict[str, Any]]], dimensions: list[str]
) -> dict[str, Any] | None:
    focuses = [
        batch["historical_issue_focus"]
        for _dim, batch in members
        if isinstance(batch.get("historical_issue_focus"), dict)
    ]
    if not focuses:
        return None
    return _merge_issue_focuses(focuses, dimensions)


def _merge_family_batches(
    members: list[tuple[str, dict[str, Any]]],
    family: str,
) -> dict[str, Any]:
    """Combine same-collector single-dimension batches into one family batch.

    Evidence stays attributed per dimension (``evidence_by_dimension`` /
    ``evidence_truncated_by_dimension``) and collector failures stay per
    dimension (``evidence_error_by_dimension``, bounded like the singleton
    error), so a failed dimension is absent without hiding healthy siblings
    behind a batch-level error. Concern payload and finding counts keep
    their upstream owner verbatim: the design_coherence member when
    present. The merged batch carries no top-level
    ``evidence_files``/``evidence_files_truncated``/
    ``evidence_collector_error`` -- those keys mean a single dimension --
    and no ``persona``, which is per-dimension attention shaping.
    """
    dimensions = [dim for dim, _batch in members]
    merged: dict[str, Any] = {
        "name": family,
        "dimensions": dimensions,
        "why": _family_why(members, family),
        "evidence_collector": family,
    }

    evidence_by_dimension, truncated_by_dimension, error_by_dimension = (
        _family_evidence_sections(members)
    )
    if evidence_by_dimension:
        merged["evidence_by_dimension"] = evidence_by_dimension
    if truncated_by_dimension:
        merged["evidence_truncated_by_dimension"] = truncated_by_dimension
    if error_by_dimension:
        merged["evidence_error_by_dimension"] = error_by_dimension

    # Concern payload and finding counts stay with their upstream owner --
    # the design_coherence member, verbatim. Sibling counts are not summed
    # in: a detector relevant to two dimensions would double-count the same
    # open items, and per-dimension attribution cannot be represented on
    # one batch. No persona either: family siblings carry different
    # personas, and inheriting the first member's would mislabel the rest
    # in the scored packet (the blind packet drops the key regardless).
    _copy_concern_owner_fields(merged, _concern_owner(members))

    focus = _family_focus(members, dimensions)
    if focus is not None:
        merged["historical_issue_focus"] = focus
    return merged


def _family_candidates(
    batches: list[dict[str, Any]],
) -> tuple[dict[int, str], dict[str, int]]:
    candidates: dict[int, str] = {}
    dimension_counts: dict[str, int] = {}
    for index, batch in enumerate(batches):
        dimension = _candidate_dimension(batch)
        if dimension is None:
            continue
        candidates[index] = dimension
        dimension_counts[dimension] = dimension_counts.get(dimension, 0) + 1
    return candidates, dimension_counts


def _collect_families(
    batches: list[dict[str, Any]],
    candidates: dict[int, str],
    dimension_counts: dict[str, int],
) -> dict[str, list[tuple[int, str, dict[str, Any]]]]:
    families: dict[str, list[tuple[int, str, dict[str, Any]]]] = {}
    for index, dimension in candidates.items():
        if dimension_counts[dimension] > 1:
            continue
        family = _DIMENSION_FILE_MAPPING[dimension]
        families.setdefault(family, []).append((index, dimension, batches[index]))
    return families


def _mergeable_families(
    families: dict[str, list[tuple[int, str, dict[str, Any]]]],
) -> dict[str, list[tuple[int, str, dict[str, Any]]]]:
    return {
        family: members
        for family, members in families.items()
        if len(members) >= 2
    }


def _merged_batches_by_family(
    mergeable: dict[str, list[tuple[int, str, dict[str, Any]]]],
) -> dict[str, dict[str, Any]]:
    return {
        family: _merge_family_batches(
            [(dim, batch) for _index, dim, batch in members], family
        )
        for family, members in mergeable.items()
    }


def _consumed_batch_indexes(
    mergeable: dict[str, list[tuple[int, str, dict[str, Any]]]],
) -> set[int]:
    return {
        index
        for members in mergeable.values()
        for index, _dim, _batch in members
    }


def _place_consolidated_batches(
    batches: list[dict[str, Any]],
    candidates: dict[int, str],
    consumed: set[int],
    merged_by_family: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    consolidated: list[dict[str, Any]] = []
    placed: set[str] = set()
    for index, batch in enumerate(batches):
        if index not in consumed:
            consolidated.append(batch)
            continue
        family = _DIMENSION_FILE_MAPPING[candidates[index]]
        if family not in placed:
            placed.add(family)
            consolidated.append(merged_by_family[family])
    return consolidated


def _consolidate_batches_by_collector_family(
    batches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge same-collector single-dimension batches into family batches.

    Runs after scope filtering, so every emitted path is already filtered
    while its batch was single-dimension. Families with one member keep
    their singleton batch (and shape) untouched; a dimension arriving as
    multiple chunk batches keeps every chunk separate instead of collapsing
    their evidence into one list. Output order is deterministic: a merged
    batch takes its first member's position.
    """
    candidates, dimension_counts = _family_candidates(batches)
    families = _collect_families(batches, candidates, dimension_counts)
    mergeable = _mergeable_families(families)
    if not mergeable:
        return batches
    merged_by_family = _merged_batches_by_family(mergeable)
    consumed = _consumed_batch_indexes(mergeable)
    return _place_consolidated_batches(
        batches, candidates, consumed, merged_by_family
    )


def _attach_issue_history_context(
    payload: dict[str, Any],
    batches: list[dict[str, Any]],
    state: StateModel,
    options: HolisticReviewPrepareOptions,
    allowed_review_files: set[str],
    *,
    test_zone_files: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Attach issue history to payload and per-batch focus; re-scope batches.

    The scope filter runs while batches are still single-dimension (again
    here, after history focus attaches), so the ``test_strategy`` evidence
    pierce stays exact per dimension. Same-collector dimensions consolidate
    into family batches only after that filter, so merged evidence carries
    already-filtered paths and no dimension's evidence can leak into a
    sibling through the merge.
    """
    if options.include_issue_history:
        history_payload = build_issue_history_context(
            state,
            options=ReviewHistoryOptions(
                max_issues=options.issue_history_max_issues,
            ),
        )
        payload["historical_review_issues"] = history_payload
        for batch in batches:
            batch_dims = batch.get("dimensions", [])
            batch["historical_issue_focus"] = build_batch_issue_focus(
                history_payload,
                dimensions=batch_dims,
                max_items=options.issue_history_max_batch_items,
            )
    scoped = filter_batches_to_file_scope(
        batches,
        allowed_files=allowed_review_files,
        test_zone_files=test_zone_files,
    )
    return _consolidate_batches_by_collector_family(scoped)


__all__ = ["_attach_issue_history_context", "_build_selected_prompts"]
