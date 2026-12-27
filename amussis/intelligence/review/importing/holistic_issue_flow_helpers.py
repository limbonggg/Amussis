"""Private helpers for holistic review issue import flows.

Extracted from ``holistic_issue_flow`` so its validation, stale-resolution
and merge-group restoration paths stay small.  Callers pass the original
module's patchable collaborators (confidence/tier helpers, dimension
normalizer and clock) at the call site, so monkeypatching those names on
``holistic_issue_flow`` keeps affecting every path exactly as before the
split.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, TypeGuard

from amussis.base.coercions import coerce_mapping
from amussis.engine.state_api import StateModel, work_items_of
from amussis.intelligence.review.importing.contracts_types import (
    ReviewIssuePayload,
)


def _allowed_dimension_names(holistic_prompts: dict[str, Any]) -> set[str]:
    return {
        dim for dim in holistic_prompts if isinstance(dim, str) and dim.strip()
    }


def _record_identifier_dimension(
    raw_issue: object,
    identifier_dimensions: dict[str, set[str]],
    normalize_dimension: Callable[[str], str],
) -> None:
    if not isinstance(raw_issue, dict):
        return
    identifier_key = str(raw_issue.get("identifier", "")).strip()
    dimension_key = normalize_dimension(str(raw_issue.get("dimension", "")))
    if identifier_key and dimension_key:
        identifier_dimensions.setdefault(identifier_key, set()).add(dimension_key)


def _skipped_validation_entry(
    idx: int,
    errors: list[str],
    raw_issue: object,
) -> dict[str, Any]:
    identifier = (
        raw_issue.get("identifier", "<none>")
        if isinstance(raw_issue, dict)
        else "<none>"
    )
    return {"index": idx, "missing": errors, "identifier": identifier}


def _record_dismissed_concern(
    issue: ReviewIssuePayload,
    dismissed_concerns: list[dict[str, Any]],
) -> None:
    fingerprint = issue.get("concern_fingerprint", "")
    if not fingerprint:
        return
    dismissed_concerns.append(
        {
            "fingerprint": fingerprint,
            "concern_type": issue.get("concern_type", ""),
            "concern_file": issue.get("concern_file", ""),
            "reasoning": issue.get("reasoning", ""),
        }
    )


def _skipped_positive_entry(
    idx: int,
    issue: ReviewIssuePayload,
) -> dict[str, Any]:
    return {
        "index": idx,
        "missing": ["positive observation (not a defect)"],
        "identifier": issue.get("identifier", "<none>"),
    }


def _build_holistic_detail(
    *,
    content_hash: str,
    dimension: str,
    related_files: list[str],
    evidence: list[str],
    suggestion: str,
    reasoning: str,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "holistic": True,
        "dimension": dimension,
        "related_files": related_files,
        "evidence": evidence,
        "suggestion": suggestion,
        "reasoning": reasoning,
    }
    detail["summary_hash"] = content_hash
    return detail


def _build_imported_holistic_issue(
    issue: ReviewIssuePayload,
    *,
    summary_text: str,
    lang_name: str,
    make_issue_fn: Callable[..., Any],
    normalize_confidence: Callable[[object], str],
    tier_for: Callable[..., int],
) -> dict[str, Any]:
    dimension = issue["dimension"]

    is_confirmed_concern = issue.get("concern_verdict") == "confirmed"
    content_hash = hashlib.sha256(summary_text.encode()).hexdigest()[:8]
    detail = _build_holistic_detail(
        content_hash=content_hash,
        dimension=dimension,
        related_files=issue["related_files"],
        evidence=issue["evidence"],
        suggestion=issue.get("suggestion", ""),
        reasoning=issue.get("reasoning", ""),
    )
    if is_confirmed_concern:
        detail["concern_type"] = issue.get("concern_type", "")
        detail["concern_verdict"] = "confirmed"
        detector, prefix = "concerns", "concern"
        issue_file = issue.get("concern_file", "")
    else:
        detector, prefix = "review", "holistic"
        issue_file = ""
    confidence = normalize_confidence(issue.get("confidence", "low"))
    imported: dict[str, Any] = dict(
        make_issue_fn(
            detector=detector,
            file=issue_file,
            name=f"{prefix}::{dimension}::{issue['identifier']}",
            tier=tier_for(confidence, holistic=True),
            confidence=confidence,
            summary=summary_text,
            detail=detail,
        )
    )
    imported["lang"] = lang_name
    return imported


def _duplicate_identifier_warnings(
    identifier_dimensions: dict[str, set[str]],
) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    for identifier_key, dimensions_seen in sorted(identifier_dimensions.items()):
        if len(dimensions_seen) <= 1:
            continue
        # Warnings ride in ``skipped``'s list only where the caller
        # already renders them; the import outcome additionally
        # surfaces them via diff["warnings"] (see holistic.py). They
        # must NOT count as skipped issues or they would refuse the
        # import under ``_raise_on_partial_skip``.
        warnings.append(
            {
                "warning": (
                    f"duplicate identifier {identifier_key!r} filed under "
                    f"multiple dimensions ({', '.join(sorted(dimensions_seen))}); "
                    "the same defect may be charged more than once — confirm "
                    "one primary dimension"
                ),
                "identifier": identifier_key,
            }
        )
    return warnings


def _normalized_dimension_keys(
    raw_dimensions: Iterable[object],
    valid_dimensions: set[str],
    normalize_dimension: Callable[[str], str],
) -> set[str]:
    found: set[str] = set()
    for raw_dim in raw_dimensions:
        normalized = normalize_dimension(str(raw_dim))
        if normalized in valid_dimensions:
            found.add(normalized)
    return found


def _payload_issue_dimensions(
    issues_list: list[ReviewIssuePayload],
) -> Iterator[object]:
    for payload_issue in issues_list:
        yield payload_issue.get("dimension", "")


def _review_issue_dimensions(
    review_issues: list[dict[str, Any]],
) -> Iterator[object]:
    for issue in review_issues:
        detail = issue.get("detail")
        if isinstance(detail, dict):
            yield detail.get("dimension", "")


def _restore_work_items(state: StateModel) -> dict[str, Any] | None:
    work_items: object = state.get("work_items")
    if not isinstance(work_items, dict):
        work_items = state.get("issues")
    if not isinstance(work_items, dict):
        return None
    return work_items


def _row_merged_from(row: Mapping[str, Any]) -> list[Any] | None:
    detail = row.get("detail")
    if not isinstance(detail, dict):
        return None
    merged_from = detail.get("merged_from")
    return merged_from if isinstance(merged_from, list) else None


def _first_legacy_claim(
    primary_by_duplicate: dict[str, str],
    primary_id: object,
    duplicate_id: object,
) -> None:
    if (
        isinstance(duplicate_id, str)
        and duplicate_id
        and duplicate_id not in primary_by_duplicate
    ):
        primary_by_duplicate[duplicate_id] = str(primary_id)


def _legacy_primary_rows(
    work_items: Mapping[str, Any],
) -> Iterator[tuple[object, list[Any]]]:
    for primary_id, primary in work_items.items():
        if not isinstance(primary, dict):
            continue
        merged_from = _row_merged_from(primary)
        if merged_from is not None:
            yield primary_id, merged_from


def _legacy_primary_by_duplicate(
    work_items: Mapping[str, Any],
) -> dict[str, str]:
    primary_by_duplicate: dict[str, str] = {}
    for primary_id, merged_from in _legacy_primary_rows(work_items):
        for duplicate_id in merged_from:
            _first_legacy_claim(
                primary_by_duplicate, primary_id, duplicate_id
            )
    return primary_by_duplicate


def _snapshot_work_items(work_items: Mapping[str, Any]) -> dict[str, Any]:
    return {
        issue_id: dict(row) if isinstance(row, dict) else row
        for issue_id, row in work_items.items()
    }


def _has_merge_attestation(candidate: dict[str, Any]) -> bool:
    attestation = candidate.get("resolution_attestation")
    return isinstance(attestation, dict) and attestation.get("kind") == "issue_merge"


def _is_reopenable_merged_duplicate(
    candidate: object,
) -> TypeGuard[dict[str, Any]]:
    if not isinstance(candidate, dict):
        return False
    if candidate.get("status") != "auto_resolved" or candidate.get("suppressed"):
        return False
    return _has_merge_attestation(candidate)


def _reopen_merged_duplicate(
    duplicate: dict[str, Any],
    snapshot_duplicate: object,
    diff: dict[str, Any],
    *,
    now: Callable[[], str],
) -> None:
    duplicate["reopen_count"] = duplicate.get("reopen_count", 0) + 1
    duplicate["last_reopened_at"] = now()
    duplicate.pop("resolution_attestation", None)
    duplicate.update(
        status="open",
        resolved_at=None,
        resolution_kind=None,
        note=(
            f"Reopened (×{duplicate['reopen_count']}) "
            "— reappeared in import (was auto_resolved)"
        ),
    )
    if isinstance(snapshot_duplicate, dict):
        snapshot_duplicate["status"] = "open"
    diff.setdefault("reopened", 0)
    diff["reopened"] += 1


def _preserved_issue_ids(preserve_open_issue_ids: set[str] | None) -> set[str]:
    return {
        issue_id.strip()
        for issue_id in (preserve_open_issue_ids or set())
        if isinstance(issue_id, str) and issue_id.strip()
    }


def _normalized_scope_dimensions(
    imported_dimensions: set[str] | None,
    normalize_dimension: Callable[[str], str],
) -> set[str]:
    return {
        normalize_dimension(dim)
        for dim in (imported_dimensions or set())
        if isinstance(dim, str) and dim.strip()
    }


def _names_reported_member(
    merged_from: list[Any],
    new_ids: set[str],
) -> bool:
    return any(isinstance(m, str) and m in new_ids for m in merged_from)


def _add_reverse_merged_members(
    reported: set[str],
    row_key: str,
    merged_from: list[Any] | None,
    new_ids: set[str],
) -> None:
    if row_key not in new_ids or merged_from is None:
        return
    reported.update(member for member in merged_from if isinstance(member, str))


def _attested_merged_into(row: Mapping[str, Any]) -> str | None:
    attestation = row.get("resolution_attestation")
    if not isinstance(attestation, dict) or attestation.get("kind") != "issue_merge":
        return None
    merged_into = attestation.get("merged_into")
    return merged_into if isinstance(merged_into, str) else None


def _add_attested_primary(
    reported: set[str],
    row_key: str,
    row: Mapping[str, Any],
    new_ids: set[str],
) -> None:
    merged_into = _attested_merged_into(row)
    if merged_into is not None and row_key in new_ids:
        reported.add(str(merged_into))


def _group_work_items(state: StateModel) -> Mapping[str, Any]:
    work_items = work_items_of(state)
    if work_items:
        return work_items
    return dict(coerce_mapping(state.get("issues")))


def _record_reported_group_primary(
    reported: set[str],
    row_key: str,
    row: Mapping[str, Any],
    new_ids: set[str],
) -> None:
    merged_from = _row_merged_from(row)
    if merged_from is not None and _names_reported_member(merged_from, new_ids):
        reported.add(row_key)
    # Reverse direction: a former stand-in (reopen severed its own
    # link) omitted while its primary returns fixes via the
    # primary's merged_from claim naming it.
    _add_reverse_merged_members(reported, row_key, merged_from, new_ids)
    _add_attested_primary(reported, row_key, row, new_ids)


def _reported_primary_ids(state: StateModel, new_ids: set[str]) -> set[str]:
    reported: set[str] = set()
    for row_id, row in _group_work_items(state).items():
        if not isinstance(row, dict):
            continue
        _record_reported_group_primary(
            reported, str(row_id), row, new_ids
        )
    return reported
