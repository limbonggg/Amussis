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


def _merge_issue_focuses(
    focuses: list[dict[str, Any]],
    dimensions: list[str],
) -> dict[str, Any]:
    """Union per-dimension historical focus slices for one family batch."""
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    for focus in focuses:
        raw_issues = focus.get("issues")
        if not isinstance(raw_issues, list):
            continue
        for issue in raw_issues:
            if not isinstance(issue, dict):
                continue
            marker = issue.get("id")
            key = marker if isinstance(marker, str) and marker else repr(issue)
            if key in seen:
                continue
            seen.add(key)
            issues.append(issue)
    limits = [
        focus["max_items"]
        for focus in focuses
        if _is_non_negative_int(focus.get("max_items"))
    ]
    return {
        "dimensions": list(dimensions),
        "max_items": max(limits) if limits else len(issues),
        "selected_count": len(issues),
        "issues": issues,
    }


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
    whys = [
        str(batch["why"]).strip()
        for _dim, batch in members
        if isinstance(batch.get("why"), str) and str(batch["why"]).strip()
    ]
    merged: dict[str, Any] = {
        "name": family,
        "dimensions": dimensions,
        "why": "; ".join(whys) if whys else f"{family} review",
        "evidence_collector": family,
    }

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
    concern_owner = next(
        (batch for dim, batch in members if dim == _CONCERN_BATCH_DIMENSION),
        None,
    )
    if concern_owner is not None:
        if "concern_signals" in concern_owner:
            merged["concern_signals"] = concern_owner["concern_signals"]
            if "concern_signal_count" in concern_owner:
                merged["concern_signal_count"] = concern_owner["concern_signal_count"]
            if "concern_signals_dropped" in concern_owner:
                merged["concern_signals_dropped"] = concern_owner[
                    "concern_signals_dropped"
                ]
        for key in ("judgment_finding_counts", "mechanical_finding_counts"):
            if key in concern_owner:
                merged[key] = concern_owner[key]

    focuses = [
        batch["historical_issue_focus"]
        for _dim, batch in members
        if isinstance(batch.get("historical_issue_focus"), dict)
    ]
    if focuses:
        merged["historical_issue_focus"] = _merge_issue_focuses(focuses, dimensions)
    return merged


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
    candidates: dict[int, str] = {}
    dimension_counts: dict[str, int] = {}
    for index, batch in enumerate(batches):
        dimension = _candidate_dimension(batch)
        if dimension is None:
            continue
        candidates[index] = dimension
        dimension_counts[dimension] = dimension_counts.get(dimension, 0) + 1

    families: dict[str, list[tuple[int, str, dict[str, Any]]]] = {}
    for index, dimension in candidates.items():
        if dimension_counts[dimension] > 1:
            continue
        family = _DIMENSION_FILE_MAPPING[dimension]
        families.setdefault(family, []).append((index, dimension, batches[index]))
    mergeable = {
        family: members for family, members in families.items() if len(members) >= 2
    }
    if not mergeable:
        return batches

    merged_by_family = {
        family: _merge_family_batches(
            [(dim, batch) for _index, dim, batch in members], family
        )
        for family, members in mergeable.items()
    }
    consumed = {
        index for members in mergeable.values() for index, _dim, _batch in members
    }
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
