"""Pure derivation helpers for per-language status views."""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_optional_mapping,
)
from amussis.base.enums import Status
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.state_io import StateModel, work_items_of
from amussis.state_scoring import (
    ScoreSnapshot,
    measured_score_snapshot,
    recompute_stats,
)


def _state_items(state: Mapping[str, Any]) -> Mapping[str, Any]:
    """The document's record inventory: canonical work items, legacy issues aside."""
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def _record_languages(state: Mapping[str, Any]) -> set[str]:
    return {
        str(record["lang"])
        for record in _state_items(state).values()
        if isinstance(record, Mapping) and record.get("lang")
    }


def _metadata_languages(state: Mapping[str, Any]) -> set[str]:
    return {
        str(name)
        for name, entry in coerce_mapping(state.get("scan_metadata")).items()
        if isinstance(entry, Mapping)
    }


def _history_languages(state: Mapping[str, Any]) -> set[str]:
    history = state.get("scan_history")
    if not isinstance(history, list):
        return set()
    return {
        str(row["lang"])
        for row in history
        if isinstance(row, Mapping) and row.get("lang")
    }


def _history_scan_evidence(
    state: Mapping[str, Any], lang_name: str
) -> tuple[dict[str, Any], bool] | None:
    history = [
        row
        for row in (state.get("scan_history") or [])
        if isinstance(row, Mapping) and row.get("lang") == lang_name
    ]
    if not history:
        return None
    # History is capped and scan evidence only: its row count is a lower
    # bound, never the language's scan count, so the count stays unknown.
    stamps = [str(row.get("timestamp")) for row in history if row.get("timestamp")]
    return {"last_scan": max(stamps) if stamps else None}, True


def _legacy_scalar_scan_evidence(
    state: Mapping[str, Any], all_langs: list[str]
) -> tuple[dict[str, Any], bool]:
    version = state.get("version")
    if len(all_langs) != 1 or (isinstance(version, int) and version >= 5):
        return {}, False
    scanned = bool(state.get("last_scan")) or bool(
        coerce_count(state.get("scan_count"))
    )
    return {
        "scan_count": state.get("scan_count"),
        "last_scan": state.get("last_scan"),
    }, scanned


def _language_subset(
    state: StateModel,
    lang_name: str,
    records: dict[str, Any],
    potentials: Mapping[str, Any],
) -> dict[str, Any]:
    subset: dict[str, Any] = copy.deepcopy(state)
    subset["work_items"] = records
    if "issues" in subset:
        subset["issues"] = records
    subset["scan_history"] = [
        row
        for row in (subset.get("scan_history") or [])
        if isinstance(row, Mapping) and row.get("lang") == lang_name
    ]
    subset["potentials"] = (
        {lang_name: copy.deepcopy(potentials[lang_name])}
        if lang_name in potentials
        else {}
    )
    subset["dimension_scores"] = {}
    # Assessments carry no language stamp, so no subset can own them:
    # copying the whole-document pool into every language would charge the
    # same subjective shortfall against each row.
    subset["subjective_assessments"] = {}
    return subset


def _recompute_language_subset(
    subset: dict[str, Any], lang_name: str, logger: logging.Logger
) -> ScoreSnapshot | None:
    try:
        recompute_stats(cast(StateModel, subset))
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        log_best_effort_failure(
            logger, f"derive per-language score for '{lang_name}'", exc
        )
        return None
    # The measured snapshot, not the raw stored tuple: a language slice
    # measured only by incomplete potentials recomputes to no dimension
    # rows and the copied whole-document aggregates, and reading those
    # back would publish the whole-document (or seeded) numbers as this
    # language's row. The measured snapshot abstains there instead.
    return measured_score_snapshot(subset)


def _score_fields(scores: ScoreSnapshot | None) -> dict[str, object]:
    return {
        "overall_score": scores.overall if scores else None,
        "objective_score": scores.objective if scores else None,
        "strict_score": scores.strict if scores else None,
        "verified_strict_score": scores.verified if scores else None,
    }


def _row_scan_coverage(
    state: Mapping[str, Any], lang_name: str
) -> dict[str, object]:
    coverage = coerce_optional_mapping(state.get("scan_coverage")) or {}
    lang_coverage = coverage.get(lang_name)
    return {lang_name: lang_coverage} if lang_coverage else {}


def _open_record_count(records: dict[str, Any]) -> int:
    return sum(
        1 for record in records.values() if record.get("status") == Status.OPEN
    )
