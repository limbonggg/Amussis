"""Holistic review issue import workflow."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import format_name_list
from amussis.engine.concerns import (
    cleanup_stale_dismissals,
    generate_concerns,
)
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import (
    HOLISTIC_POTENTIAL,
    MergeScanOptions,
    merge_scan,
    potential_value,
)
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang
from amussis.intelligence.review.importing.assessments import (
    backfill_judgment_strengths,
    store_assessments,
    store_context_updates,
)
from amussis.intelligence.review.importing.cache import resolve_import_project_root
from amussis.intelligence.review.importing.cross_dimension_duplicates import (
    annotate_cross_dimension_duplicates,
)
from amussis.intelligence.review.importing.contracts_types import (
    ReviewImportPayload,
    ReviewIssuePayload,
)
from amussis.intelligence.review.importing.holistic_cache import (
    resolve_holistic_coverage_issues,
    resolve_reviewed_file_coverage_issues,
    update_holistic_review_cache,
    update_reviewed_file_cache,
)
from amussis.intelligence.review.importing.holistic_issue_flow import (
    auto_resolve_stale_holistic as _auto_resolve_stale_holistic,
)
from amussis.intelligence.review.importing.holistic_issue_flow import (
    collect_imported_dimensions as _collect_imported_dimensions,
)
from amussis.intelligence.review.importing.holistic_issue_flow import (
    validate_and_build_issues as _validate_and_build_issues,
)
from amussis.intelligence.review.importing.payload import (
    ReviewImportEnvelope,
    parse_review_import_payload,
)
from amussis.intelligence.review.importing.state_helpers import (
    ensure_lang_potentials,
)

if TYPE_CHECKING:
    from amussis.state_io import ScanDiff

logger = logging.getLogger(__name__)


def _resolve_holistic_review_scope(
    issues_data: ReviewImportPayload,
) -> tuple[dict[str, Any], bool | None]:
    """Extract review scope metadata and the optional full-sweep flag."""
    raw_review_scope = issues_data.get("review_scope", {})
    review_scope: dict[str, Any] = (
        dict(raw_review_scope) if isinstance(raw_review_scope, dict) else {}
    )
    scope_full_sweep = review_scope.get("full_sweep_included")
    if not isinstance(scope_full_sweep, bool):
        scope_full_sweep = None
    return review_scope, scope_full_sweep


def _load_holistic_prompts(lang_name: str) -> tuple[dict[str, Any], set[str]]:
    """Load language prompts and the normalized dimension allowlist."""
    _, holistic_prompts, _ = load_dimensions_for_lang(lang_name)
    valid_dimensions = {
        normalize_dimension_name(dim)
        for dim in holistic_prompts
        if isinstance(dim, str)
    }
    return holistic_prompts, valid_dimensions


def _store_concern_dismissals(
    state: StateModel,
    dismissed_concerns: list[dict[str, Any]],
    utc_now_fn,
) -> list[dict[str, Any]]:
    """Persist validated concern dismissals and return rejected entries."""
    rejected_dismissals: list[dict[str, Any]] = []
    if not dismissed_concerns:
        return rejected_dismissals

    store = state.setdefault("concern_dismissals", {})
    now = utc_now_fn()
    current_concerns = generate_concerns(state)
    concern_sources = {
        concern.fingerprint: list(concern.source_issues)
        for concern in current_concerns
    }
    for dismissal in dismissed_concerns:
        fingerprint = dismissal["fingerprint"]
        if fingerprint not in concern_sources:
            rejected_dismissals.append(
                {
                    "fingerprint": fingerprint,
                    "reason": "fingerprint_not_issued",
                    "concern_type": dismissal.get("concern_type", ""),
                    "concern_file": dismissal.get("concern_file", ""),
                }
            )
            continue
        store[fingerprint] = {
            "dismissed_at": now,
            "reasoning": dismissal.get("reasoning", ""),
            "concern_type": dismissal.get("concern_type", ""),
            "concern_file": dismissal.get("concern_file", ""),
            "source_issue_ids": concern_sources.get(fingerprint, []),
        }
    if rejected_dismissals:
        logger.warning(
            "Rejected %d concern dismissal(s) naming a fingerprint this "
            "engine never issued: %s",
            len(rejected_dismissals),
            format_name_list(
                [entry["fingerprint"] for entry in rejected_dismissals]
            ),
        )
    return rejected_dismissals


def _apply_import_potentials(
    state: StateModel,
    lang_name: str,
    review_issues: list[dict[str, Any]],
) -> dict[str, int]:
    """Raise language review/concern potentials and return merge potentials."""
    potentials = ensure_lang_potentials(state, lang_name)
    # Persisted indexes may be v6 records; every comparison/max here reads
    # the headline through ``potential_value`` (never the raw mapping).
    existing_review = potential_value(potentials.get("review"))
    potentials["review"] = max(existing_review, HOLISTIC_POTENTIAL)

    concern_count = sum(
        1 for issue in review_issues if issue.get("detector") == "concerns"
    )
    if concern_count:
        potentials["concerns"] = max(
            potential_value(potentials.get("concerns")), concern_count
        )

    merge_potentials_dict: dict[str, int] = {
        "review": potential_value(potentials.get("review"))
    }
    concerns_value = potential_value(potentials.get("concerns"))
    if concerns_value > 0:
        merge_potentials_dict["concerns"] = concerns_value
    return merge_potentials_dict


def _reopen_quarantined_issues(
    state: StateModel,
    review_issues: list[dict[str, Any]],
) -> int:
    """Reopen quarantined findings that this import reports again.

    The merge engine reopens fixed/auto-resolved rows but not quarantined
    ones (held, never resolved), so flip re-reported quarantined rows to
    open here — inside import ownership — and count them as reopened.
    """
    reopen_count = 0
    work_items = (
        state.get("work_items") if isinstance(state.get("work_items"), dict) else {}
    )
    for issue in review_issues:
        row = work_items.get(str(issue.get("id", "")))
        if isinstance(row, dict) and row.get("status") == "quarantined":
            row["status"] = "open"
            row.pop("resolution_attestation", None)
            row.pop("resolution_kind", None)
            reopen_count += 1
    return reopen_count


def _apply_import_diagnostics(
    diff: ScanDiff,
    *,
    skipped: list[dict[str, Any]],
    cross_dimension_warnings: list[str],
    assessment_deltas: dict[str, Any],
    rejected_dismissals: list[dict[str, Any]],
) -> None:
    """Attach warnings, skipped details, deltas and rejections to the diff."""
    # Warnings (duplicate identifier across dimensions) never
    # count as skipped issues: they warn on stderr and ride in
    # diff["warnings"] for the outcome/query document.
    real_skipped = [e for e in skipped if "missing" in e]
    import_warnings = [
        str(e["warning"]) for e in skipped if "warning" in e
    ] + cross_dimension_warnings
    for warning in import_warnings:
        logger.warning(warning)
    if import_warnings:
        diff["warnings"] = import_warnings
    if real_skipped:
        diff["skipped"] = len(real_skipped)
        diff["skipped_details"] = real_skipped

    if assessment_deltas:
        diff["assessment_deltas"] = assessment_deltas

    if rejected_dismissals:
        cast(dict[str, Any], diff)["rejected_dismissals"] = rejected_dismissals


def _finalize_holistic_import(
    state: StateModel,
    diff: ScanDiff,
    *,
    reviewed_files: list[str],
    issues_list: list[ReviewIssuePayload],
    assessments: dict[str, Any] | None,
    lang_name: str,
    review_scope: dict[str, Any],
    project_root: Path | str | None,
    utc_now_fn,
) -> None:
    """Update review caches, resolve coverage issues, and prune dismissals."""
    update_reviewed_file_cache(
        state,
        reviewed_files,
        project_root=project_root,
        utc_now_fn=utc_now_fn,
    )
    resolve_reviewed_file_coverage_issues(
        state,
        diff,
        reviewed_files,
        utc_now_fn=utc_now_fn,
    )
    update_holistic_review_cache(
        state,
        issues_list,
        imported_assessments=assessments,
        lang_name=lang_name,
        review_scope=review_scope,
        utc_now_fn=utc_now_fn,
    )
    resolve_holistic_coverage_issues(state, diff, utc_now_fn=utc_now_fn)

    cleanup_stale_dismissals(state)


def parse_holistic_import_payload(
    data: ReviewImportPayload | dict[str, Any],
) -> tuple[list[ReviewIssuePayload], dict[str, Any] | None, list[str]]:
    """Parse strict holistic import payload object."""
    payload = parse_review_import_payload(data, mode_name="Holistic")
    return payload.issues, payload.assessments, payload.reviewed_files


def _apply_holistic_context_updates(
    state: StateModel,
    assessments: dict[str, Any] | None,
    dimension_judgment: dict[str, Any] | None,
    context_updates: dict[str, Any] | None,
    *,
    valid_dimensions: set[str],
    utc_now_fn,
) -> dict[str, Any]:
    assessment_deltas: dict[str, Any] = {}
    if assessments:
        assessment_deltas = store_assessments(
            state,
            assessments,
            source="holistic",
            utc_now_fn=utc_now_fn,
            dimension_judgment=dimension_judgment,
        )
    if isinstance(context_updates, dict):
        store_context_updates(
            state,
            context_updates,
            valid_dimensions=valid_dimensions,
            utc_now_fn=utc_now_fn,
        )
        backfill_judgment_strengths(state, context_updates)
    return assessment_deltas


def _prepare_holistic_review_issues(
    issues_list: list[ReviewIssuePayload],
    assessments: dict[str, Any] | None,
    holistic_prompts: dict[str, Any],
    valid_dimensions: set[str],
    lang_name: str,
    *,
    review_scope: dict[str, Any],
    project_root: Path | str | None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
    set[str],
]:
    review_issues, skipped, dismissed_concerns = _validate_and_build_issues(
        issues_list,
        holistic_prompts,
        lang_name,
        project_root=resolve_import_project_root(project_root),
    )
    # Warn-only cross-dimension duplicate visibility: annotate likely
    # duplicates in detail metadata; disposition stays with
    # merge_decision's dimension gate (which never merges across
    # dimensions). Warnings ride diff["warnings"] below.
    cross_dimension_warnings = annotate_cross_dimension_duplicates(review_issues)
    imported_dimensions = _collect_imported_dimensions(
        issues_list=issues_list,
        review_issues=review_issues,
        assessments=assessments if isinstance(assessments, dict) else None,
        review_scope=review_scope,
        valid_dimensions=valid_dimensions,
    )
    return (
        review_issues,
        skipped,
        dismissed_concerns,
        cross_dimension_warnings,
        imported_dimensions,
    )


def _merge_holistic_review_issues(
    state: StateModel,
    review_issues: list[dict[str, Any]],
    *,
    lang_name: str,
    merge_potentials: dict[str, int],
    ignore: list[str] | None,
    ignore_metadata: dict[str, Any] | None,
    reopen_count: int,
) -> ScanDiff:
    diff = merge_scan(
        state,
        review_issues,
        options=MergeScanOptions(
            lang=lang_name,
            scan_path=scan_path_of(state, lang_name),
            project_root=str(get_project_root()),
            import_merge=True,
            ignore=ignore,
            ignore_metadata=ignore_metadata,
            potentials=merge_potentials,
            merge_potentials=True,
            record_scan=False,
        ),
    )
    if reopen_count:
        diff["reopened"] = int(diff.get("reopened", 0) or 0) + reopen_count
    return diff


def _resolve_stale_holistic_import(
    state: StateModel,
    review_issues: list[dict[str, Any]],
    diff: ScanDiff,
    *,
    issues_data: ReviewImportPayload,
    utc_now_fn,
    imported_dimensions: set[str],
    scope_full_sweep: bool | None,
    preserve_open_issue_ids: set[str] | None,
    resolve_missing: bool,
    expected_evidence: dict[str, tuple[list[str], int]] | None,
) -> None:
    new_ids = {issue["id"] for issue in review_issues}
    dimension_coverage = issues_data.get("dimension_coverage")
    _auto_resolve_stale_holistic(
        state,
        new_ids,
        diff,
        utc_now_fn,
        imported_dimensions=imported_dimensions,
        full_sweep_included=scope_full_sweep,
        preserve_open_issue_ids=preserve_open_issue_ids,
        resolve_missing=resolve_missing,
        dimension_coverage=dimension_coverage
        if isinstance(dimension_coverage, dict)
        else None,
        expected_evidence=expected_evidence,
    )


def import_holistic_issues(
    issues_data: ReviewImportPayload,
    state: StateModel,
    lang_name: str,
    *,
    project_root: Path | str | None = None,
    preserve_open_issue_ids: set[str] | None = None,
    ignore: list[str] | None = None,
    ignore_metadata: dict[str, Any] | None = None,
    utc_now_fn=utc_now,
    resolve_missing: bool = False,
    expected_evidence: dict[str, tuple[list[str], int]] | None = None,
) -> ScanDiff:
    """Import holistic (codebase-wide) issues into state.

    ``resolve_missing`` is the opt-in: unreported findings in
    covered dimensions are stamped fixed instead of quarantined.
    ``expected_evidence`` is the packet-joined expectation the coverage
    gate reads (full-sweep + ratio); the app import door binds it before
    the mutation and threads it here so the gate sees the same join the
    persisted coverage entries were written from.
    """
    payload: ReviewImportEnvelope = parse_review_import_payload(issues_data, mode_name="Holistic")
    issues_list = payload.issues
    assessments = payload.assessments
    reviewed_files = payload.reviewed_files
    dimension_judgment = payload.dimension_judgment
    context_updates = payload.context_updates
    review_scope, scope_full_sweep = _resolve_holistic_review_scope(issues_data)
    holistic_prompts, valid_dimensions = _load_holistic_prompts(lang_name)

    assessment_deltas = _apply_holistic_context_updates(
        state, assessments, dimension_judgment, context_updates,
        valid_dimensions=valid_dimensions, utc_now_fn=utc_now_fn,
    )
    (
        review_issues, skipped, dismissed_concerns,
        cross_dimension_warnings, imported_dimensions,
    ) = _prepare_holistic_review_issues(
        issues_list, assessments, holistic_prompts, valid_dimensions,
        lang_name, review_scope=review_scope, project_root=project_root,
    )
    rejected_dismissals = _store_concern_dismissals(state, dismissed_concerns, utc_now_fn)
    merge_potentials_dict = _apply_import_potentials(state, lang_name, review_issues)
    reopen_count = _reopen_quarantined_issues(state, review_issues)
    diff = _merge_holistic_review_issues(
        state, review_issues, lang_name=lang_name,
        merge_potentials=merge_potentials_dict, ignore=ignore,
        ignore_metadata=ignore_metadata, reopen_count=reopen_count,
    )
    _resolve_stale_holistic_import(
        state, review_issues, diff, issues_data=issues_data,
        utc_now_fn=utc_now_fn, imported_dimensions=imported_dimensions,
        scope_full_sweep=scope_full_sweep,
        preserve_open_issue_ids=preserve_open_issue_ids,
        resolve_missing=resolve_missing, expected_evidence=expected_evidence,
    )
    _apply_import_diagnostics(
        diff, skipped=skipped, cross_dimension_warnings=cross_dimension_warnings,
        assessment_deltas=assessment_deltas, rejected_dismissals=rejected_dismissals,
    )
    _finalize_holistic_import(
        state, diff, reviewed_files=reviewed_files,
        issues_list=issues_list, assessments=assessments, lang_name=lang_name,
        review_scope=review_scope, project_root=project_root,
        utc_now_fn=utc_now_fn,
    )

    return diff


__all__ = [
    "import_holistic_issues",
    "parse_holistic_import_payload",
    "resolve_holistic_coverage_issues",
    "resolve_reviewed_file_coverage_issues",
    "update_holistic_review_cache",
    "update_reviewed_file_cache",
]
