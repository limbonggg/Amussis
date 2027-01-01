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
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.state_io import StateModel, work_items_of
from amussis.state_scoring import (
    ScoreSnapshot,
    measured_score_snapshot,
    recompute_stats,
)

_POTENTIAL_RECORD_KEYS = frozenset(
    {"value", "complete", "scoped", "unit", "scope", "scan"}
)


def _lang_key(value: object) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _scan_history_rows(state: Mapping[str, Any]) -> list[Any]:
    history = state.get("scan_history")
    return history if isinstance(history, list) else []


def _matching_key(mapping: Mapping[str, Any], lang_name: str) -> str | None:
    key = _lang_key(lang_name)
    if not key:
        return None
    for raw_key in mapping:
        if _lang_key(raw_key) == key:
            return str(raw_key)
    return None


def _mapping_languages(value: object) -> set[str]:
    languages: set[str] = set()
    for raw_key in coerce_mapping(value):
        key = _lang_key(raw_key)
        if key:
            languages.add(key)
    return languages


def _looks_like_potential_record(value: Mapping[str, Any]) -> bool:
    """Distinguish a flat legacy potential record from a language's map.

    Canonical per-language potentials map ``language -> {detector: value}``.
    A flat legacy map can instead hold one potential record per detector;
    those records carry the slot keys below and must not be mistaken for
    language names such as ``smells``.
    """
    return any(key in value for key in _POTENTIAL_RECORD_KEYS)


def _record_scan_stamp(value: Mapping[str, Any]) -> str | None:
    """Return the timestamp a real scan stamped on one potential record."""
    scan = value.get("scan")
    if isinstance(scan, str) and scan:
        return scan
    scoped = value.get("scoped")
    if isinstance(scoped, Mapping):
        scoped_scan = scoped.get("scan")
        if isinstance(scoped_scan, str) and scoped_scan:
            return scoped_scan
    return None


def _state_items(state: Mapping[str, Any]) -> Mapping[str, Any]:
    """The document's record inventory: canonical work items, legacy issues aside."""
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def _record_languages(state: Mapping[str, Any]) -> set[str]:
    languages: set[str] = set()
    for record in _state_items(state).values():
        if not isinstance(record, Mapping):
            continue
        key = _lang_key(record.get("lang"))
        if key:
            languages.add(key)
    return languages


def _metadata_languages(state: Mapping[str, Any]) -> set[str]:
    return {
        key
        for name in scan_metadata_by_lang(state)
        if (key := _lang_key(name))
    }


def _potential_languages(state: Mapping[str, Any]) -> set[str]:
    languages: set[str] = set()
    for raw_key, entry in coerce_mapping(state.get("potentials")).items():
        if not isinstance(entry, Mapping) or _looks_like_potential_record(entry):
            continue
        key = _lang_key(raw_key)
        if key:
            languages.add(key)
    return languages


def _history_languages(state: Mapping[str, Any]) -> set[str]:
    languages: set[str] = set()
    for row in _scan_history_rows(state):
        if not isinstance(row, Mapping):
            continue
        key = _lang_key(row.get("lang"))
        if key:
            languages.add(key)
    return languages


def _history_scan_evidence(
    state: Mapping[str, Any], lang_name: str
) -> tuple[dict[str, Any], bool] | None:
    key = _lang_key(lang_name)
    if not key:
        return None
    history = [
        row
        for row in _scan_history_rows(state)
        if isinstance(row, Mapping) and _lang_key(row.get("lang")) == key
    ]
    if not history:
        return None
    # History is capped and scan evidence only: its row count is a lower
    # bound, never the language's scan count, so the count stays unknown.
    stamps = [
        row["timestamp"]
        for row in history
        if isinstance(row.get("timestamp"), str) and row["timestamp"]
    ]
    return {"last_scan": max(stamps) if stamps else None}, True


def _language_potentials(
    state: Mapping[str, Any], lang_name: str
) -> Mapping[str, Any] | None:
    potentials = coerce_mapping(state.get("potentials"))
    key = _matching_key(potentials, lang_name)
    if key is None:
        return None
    entry = potentials.get(key)
    if not isinstance(entry, Mapping) or _looks_like_potential_record(entry):
        return None
    return entry


def _potential_scan_stamps(
    state: Mapping[str, Any], lang_name: str
) -> list[str]:
    """Collect real scan timestamps from one language's potential records."""
    entry = _language_potentials(state, lang_name)
    if entry is None:
        return []
    stamps: list[str] = []
    for record in entry.values():
        if not isinstance(record, Mapping) or "value" not in record:
            continue
        stamp = _record_scan_stamp(record)
        if stamp is not None:
            stamps.append(stamp)
    return stamps


def _derived_scan_evidence(
    state: Mapping[str, Any], lang_name: str
) -> tuple[dict[str, Any], bool]:
    """Scan evidence derived from history rows and potential records."""
    history_evidence = _history_scan_evidence(state, lang_name)
    stamps = _potential_scan_stamps(state, lang_name)
    if history_evidence is None and not stamps:
        return {}, False
    if history_evidence is not None:
        history_stamp = history_evidence[0].get("last_scan")
        if isinstance(history_stamp, str) and history_stamp:
            stamps.append(history_stamp)
    return {"last_scan": max(stamps) if stamps else None}, True


def _metadata_with_derived_timestamp(
    state: Mapping[str, Any],
    lang_name: str,
    entry: Mapping[str, Any],
) -> dict[str, Any]:
    """Copy metadata, preserving a readable count and filling a missing stamp."""
    metadata = dict(entry)
    scan_count = coerce_count(metadata.get("scan_count"))
    if scan_count is None:
        metadata.pop("scan_count", None)
    else:
        metadata["scan_count"] = scan_count
    persisted_stamp = metadata.get("last_scan")
    if isinstance(persisted_stamp, str) and persisted_stamp:
        return metadata
    derived_entry, derived = _derived_scan_evidence(state, lang_name)
    derived_stamp = derived_entry.get("last_scan")
    if derived and isinstance(derived_stamp, str) and derived_stamp:
        metadata["last_scan"] = derived_stamp
    return metadata


def _lang_metadata_entry(
    state: Mapping[str, Any], lang_name: str
) -> dict[str, Any] | None:
    entries = scan_metadata_by_lang(state)
    key = _matching_key(entries, lang_name)
    return entries.get(key) if key is not None else None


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
        for row in _scan_history_rows(subset)
        if isinstance(row, Mapping)
        and _lang_key(row.get("lang")) == _lang_key(lang_name)
    ]
    potentials_key = _matching_key(potentials, lang_name)
    potentials_entry = (
        potentials.get(potentials_key)
        if potentials_key is not None
        else None
    )
    subset["potentials"] = (
        {lang_name: copy.deepcopy(potentials_entry)}
        if isinstance(potentials_entry, Mapping)
        and not _looks_like_potential_record(potentials_entry)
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
    key = _matching_key(coverage, lang_name)
    lang_coverage = coverage.get(key) if key is not None else None
    return {lang_name: lang_coverage} if lang_coverage else {}


def _open_record_count(records: dict[str, Any]) -> int:
    return sum(
        1 for record in records.values() if record.get("status") == Status.OPEN
    )
