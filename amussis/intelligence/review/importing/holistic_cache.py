"""Cache and coverage maintenance helpers for holistic review imports."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.enums import Status
from amussis.base.output.terminal import format_name_list
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import coerce_assessment_score
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang
from amussis.intelligence.review.importing.cache import refresh_review_file_cache
from amussis.intelligence.review.selection import hash_file

if TYPE_CHECKING:
    from amussis.state_io import ScanDiff

logger = logging.getLogger(__name__)


def update_reviewed_file_cache(
    state: StateModel,
    reviewed_files: list[str],
    *,
    project_root: Path | str | None = None,
    utc_now_fn=utc_now,
) -> None:
    """Refresh per-file review cache entries from holistic payload metadata."""
    refresh_review_file_cache(
        state,
        reviewed_files=reviewed_files,
        issues_by_file=None,
        project_root=project_root,
        hash_file_fn=hash_file,
        utc_now_fn=utc_now_fn,
    )


def _resolve_total_files(state: StateModel, lang_name: str | None) -> int:
    """Best-effort total file count from codebase_metrics or review cache."""
    review_cache = coerce_mapping(state.get("review_cache"))
    fallback = len(coerce_mapping(review_cache.get("files")))

    codebase_metrics: object = coerce_mapping(state.get("codebase_metrics"))
    if not isinstance(codebase_metrics, dict):
        return fallback

    sources = []
    if lang_name:
        lang_metrics = codebase_metrics.get(lang_name)
        if isinstance(lang_metrics, dict):
            sources.append(lang_metrics)
    sources.append(codebase_metrics)

    for source in sources:
        metric_total = source.get("total_files")
        if isinstance(metric_total, int) and metric_total > 0:
            return metric_total

    return fallback


def _valid_holistic_dimensions(holistic_prompts: dict[str, Any]) -> set[str]:
    return {
        normalize_dimension_name(dimension)
        for dimension in holistic_prompts
        if isinstance(dimension, str) and dimension.strip()
    }


def _usable_dimension_key(
    raw_dimension: object,
    value: object,
    valid_dimensions: set[str],
) -> str | None:
    if not isinstance(raw_dimension, str) or not raw_dimension.strip():
        return None
    dimension = normalize_dimension_name(raw_dimension)
    if dimension not in valid_dimensions:
        return None
    if coerce_assessment_score(value) is None:
        return None
    return dimension


def _usable_assessment_dimensions(
    assessments: object,
    holistic_prompts: dict[str, Any],
) -> set[str]:
    """Return holistic dimensions carrying a usable score in this import."""
    if not isinstance(assessments, dict):
        return set()
    valid_dimensions = _valid_holistic_dimensions(holistic_prompts)
    dimensions: set[str] = set()
    for raw_dimension, value in assessments.items():
        dimension = _usable_dimension_key(raw_dimension, value, valid_dimensions)
        if dimension is not None:
            dimensions.add(dimension)
    return dimensions


def _warn_no_usable_dimensions(imported_assessments: dict[str, Any] | None) -> None:
    imported_names = format_name_list(
        sorted(
            str(dimension).strip()
            for dimension in (imported_assessments or {})
            if str(dimension).strip()
        )
    )
    logger.warning(
        "holistic review import carried no usable dimension score; "
        "leaving review_cache untouched (imported assessments: %s)",
        imported_names or "<none>",
    )


def _valid_holistic_issues(
    issues_data: Sequence[Mapping[str, Any]],
    holistic_prompts: dict[str, Any],
) -> list[Mapping[str, Any]]:
    return [
        issue
        for issue in issues_data
        if all(key in issue for key in ("dimension", "identifier", "summary", "confidence"))
        and issue["dimension"] in holistic_prompts
    ]


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _resolved_total_files(
    state: StateModel,
    lang_name: str | None,
    review_scope: Mapping[str, Any] | None,
) -> int:
    total_override = (
        review_scope.get("total_files")
        if isinstance(review_scope, Mapping)
        else None
    )
    resolved = _positive_int(total_override)
    if resolved is not None:
        return resolved
    return _resolve_total_files(state, lang_name)


def _apply_review_scope_fields(
    entry: dict[str, Any],
    review_scope: Mapping[str, Any] | None,
) -> None:
    if not isinstance(review_scope, Mapping):
        return
    reviewed_files_count = review_scope.get("reviewed_files_count")
    if (
        isinstance(reviewed_files_count, int)
        and not isinstance(reviewed_files_count, bool)
        and reviewed_files_count >= 0
    ):
        entry["reviewed_files_count"] = reviewed_files_count
    full_sweep_included = review_scope.get("full_sweep_included")
    if isinstance(full_sweep_included, bool):
        entry["full_sweep_included"] = full_sweep_included


def update_holistic_review_cache(
    state: StateModel,
    issues_data: Sequence[Mapping[str, Any]],
    *,
    imported_assessments: dict[str, Any] | None = None,
    lang_name: str | None = None,
    review_scope: Mapping[str, Any] | None = None,
    utc_now_fn=utc_now,
) -> bool:
    """Store holistic review metadata in review_cache.

    Only a review that actually imported a usable dimension score may stamp the
    cache. Otherwise a zero-result or malformed import would mark the codebase
    as reviewed, and the next run would skip the dimensions it never scored.
    Returns True when the cache was written.
    """
    _, holistic_prompts, _ = load_dimensions_for_lang(lang_name or "")
    reviewed_dimensions = _usable_assessment_dimensions(
        imported_assessments,
        holistic_prompts,
    )
    if not reviewed_dimensions:
        _warn_no_usable_dimensions(imported_assessments)
        return False

    raw_cache: object = state.get("review_cache")
    if not isinstance(raw_cache, dict):
        state["review_cache"] = {}
    review_cache = state.setdefault("review_cache", {})
    now = utc_now_fn()
    valid = _valid_holistic_issues(issues_data, holistic_prompts)
    resolved_total_files = _resolved_total_files(state, lang_name, review_scope)

    holistic_entry: dict[str, Any] = {
        "reviewed_at": now,
        "file_count_at_review": resolved_total_files,
        "issue_count": len(valid),
    }
    _apply_review_scope_fields(holistic_entry, review_scope)
    review_cache["holistic"] = holistic_entry
    return True


def _assessed_dimension_keys(state: StateModel) -> set[str]:
    """Return dimension keys that have real (non-placeholder) assessments.

    Mirrors ``placeholder_assessment`` in
    ``amussis.engine._scoring.subjective.core``: a payload whose ``score``
    cannot be read as a 0-100 number carries no verdict, so it must not
    count as covering its dimension here — the score weights it zero as a
    placeholder, and resolving its coverage issues would close review work
    nobody scored. ``coerce_percent`` (the scoring domain rule) is spelled
    directly because ``intelligence`` must not import ``engine._scoring``
    (layer rule) — deliberately not ``coerce_assessment_score``, the import
    store's rule used by ``_usable_assessment_dimensions`` above: that rule
    clamps out-of-domain numbers into range, so a persisted ``150`` would
    still count as covering here while the score weights it zero.
    """
    assessments = coerce_mapping(state.get("subjective_assessments"))
    keys: set[str] = set()
    for dim_key, payload in assessments.items():
        if not isinstance(payload, dict):
            continue
        if payload.get("placeholder") is True:
            continue
        if payload.get("source") == "scan_reset_subjective":
            continue
        if payload.get("reset_by") == "scan_reset_subjective":
            continue
        # A provisional manual-override score expires at the
        # next-but-one scan; resolving its coverage issue now would leave
        # the issue permanently "fixed" after the assessment evaporates
        # to placeholder. Provisional verdicts do not cover dimensions.
        if payload.get("provisional_override") is True:
            continue
        if coerce_percent(payload.get("score")) is None:
            continue
        keys.add(str(dim_key))
    return keys


def resolve_holistic_coverage_issues(
    state: StateModel,
    diff: ScanDiff,
    *,
    utc_now_fn=utc_now,
) -> None:
    """Mark dimension-level subjective_review issues fixed when import covers them."""
    assessed = _assessed_dimension_keys(state)
    if not assessed:
        return
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    state["work_items"] = work_items
    state["issues"] = work_items
    now = utc_now_fn()
    for issue in work_items.values():
        if issue.get("status") != "open":
            continue
        if issue.get("detector") != "subjective_review":
            continue
        dim_key = (coerce_mapping(issue.get("detail"))).get("dimension", "")
        if dim_key not in assessed:
            continue
        issue["status"] = Status.FIXED
        issue["resolved_at"] = now
        issue["note"] = "completed by review import"
        issue["resolution_attestation"] = {
            "kind": "agent_import",
            "text": "Dimension assessment imported; coverage marker superseded",
            "attested_at": now,
            "scan_verified": False,
        }
        diff["auto_resolved"] += 1


def resolve_reviewed_file_coverage_issues(
    state: StateModel,
    diff: ScanDiff,
    reviewed_files: list[str],
    *,
    utc_now_fn=utc_now,
) -> None:
    """No-op — per-file coverage issues no longer exist.

    Kept for backward compatibility with callers that still invoke this.
    """


__all__ = [
    "resolve_holistic_coverage_issues",
    "resolve_reviewed_file_coverage_issues",
    "update_holistic_review_cache",
    "update_reviewed_file_cache",
]
