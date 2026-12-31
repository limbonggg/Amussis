"""Explicit-language scoping for the status dashboard.

A persisted state document can hold evidence for several scanned languages.
An explicit ``status --lang X`` must narrow the published score and queue
view to X instead of accepting the flag and printing the whole-document
headline.  This module builds a deep-copied view with only X's records,
history, per-language evidence, and scan metadata, then recomputes the
health scores from that view with the same scoring path a whole-document
status uses.

The ordinary whole-document view never runs through this module.  A state
with no attributable language evidence (a legacy document, or only the
``unknown`` metadata bucket) is also left whole: there is no language split
to narrow, and refusing would break legacy states that predate language
stamping.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, cast

from amussis.app.commands.helpers.by_language_helpers import (
    _derived_scan_evidence,
    _lang_key,
    _lang_metadata_entry,
    _looks_like_potential_record,
    _mapping_languages,
    _matching_key,
    _metadata_with_derived_timestamp,
    _potential_languages,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import UsageError
from amussis.engine.contracts.state_reads import (
    scan_metadata_by_lang,
    work_items_of,
)
from amussis.engine.contracts.state_types import (
    SCAN_METADATA_RESERVED_KEYS,
    StateModel,
)
from amussis.state_scoring import recompute_stats

_AGGREGATE_SCORE_KEYS = (
    "overall_score",
    "objective_score",
    "strict_score",
    "verified_strict_score",
)
_LEGACY_SCAN_STATE_KEYS = (
    "last_scan",
    "scan_count",
    "scan_path",
    "last_deferred_scan",
)
_PER_LANGUAGE_CONTAINERS = (
    "potentials",
    "codebase_metrics",
    "scan_completeness",
    "scan_coverage",
    "lang_capabilities",
)
_SCAN_EVIDENCE_MARKERS = frozenset(
    {"last_deferred_scan", "last_measurement_scan"}
)


def _attributable_lang(value: object) -> str:
    key = _lang_key(value)
    return "" if key in {"", "unknown"} else key


def _state_items(state: Mapping[str, Any]) -> Mapping[str, Any]:
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def known_languages(state: Mapping[str, Any]) -> set[str]:
    """Return every language the persisted state can attribute evidence to."""
    languages: set[str] = set()

    def _add(value: object) -> None:
        key = _attributable_lang(value)
        if key:
            languages.add(key)

    for key in scan_metadata_by_lang(state):
        _add(key)

    for record in _state_items(state).values():
        if isinstance(record, Mapping):
            _add(record.get("lang"))

    history = state.get("scan_history")
    if isinstance(history, list):
        for row in history:
            if isinstance(row, Mapping):
                _add(row.get("lang"))

    _add(state.get("lang"))

    for key in _potential_languages(state):
        _add(key)

    for container_name in (
        "codebase_metrics",
        "scan_coverage",
        "lang_capabilities",
    ):
        container = state.get(container_name)
        if isinstance(container, Mapping):
            for key in _mapping_languages(container):
                _add(key)

    completeness = state.get("scan_completeness")
    if isinstance(completeness, Mapping):
        for key, status in completeness.items():
            if isinstance(status, str):
                _add(key)

    return languages


def _scope_inventory(scoped: dict[str, Any], lang_name: str) -> None:
    records = {
        str(issue_id): record
        for issue_id, record in _state_items(scoped).items()
        if isinstance(record, Mapping)
        and _lang_key(record.get("lang")) == lang_name
    }
    scoped["work_items"] = records
    if "issues" in scoped:
        scoped["issues"] = records


def _scope_scan_history(scoped: dict[str, Any], lang_name: str) -> None:
    history = scoped.get("scan_history")
    if not isinstance(history, list):
        scoped["scan_history"] = []
        return
    scoped["scan_history"] = [
        row
        for row in history
        if isinstance(row, Mapping) and _lang_key(row.get("lang")) == lang_name
    ]


def _scope_per_language_maps(scoped: dict[str, Any], lang_name: str) -> None:
    for container_name in _PER_LANGUAGE_CONTAINERS:
        raw = scoped.get(container_name)
        if not isinstance(raw, Mapping):
            if container_name in scoped:
                scoped[container_name] = {}
            continue
        key = _matching_key(raw, lang_name)
        if key is None:
            scoped[container_name] = {}
            continue
        entry = raw[key]
        if container_name == "potentials":
            keep = isinstance(entry, Mapping) and not _looks_like_potential_record(
                entry
            )
        elif container_name == "scan_completeness":
            keep = True
        else:
            keep = isinstance(entry, Mapping)
        scoped[container_name] = {key: entry} if keep else {}




def _selected_scan_evidence(
    state: Mapping[str, Any],
    lang_name: str,
) -> tuple[dict[str, Any], bool, bool]:
    """Return selected-language scan evidence and whether a scan is proved.

    The tuple is ``(entry, scanned, persisted)``.  A persisted
    ``scan_metadata[lang]`` entry is authoritative.  Otherwise a real scan is
    still proved by that language's ``scan_history`` rows and by the ``scan``
    timestamp a scan stamps on its potential records.  History is capped, so
    its row count never supplies ``scan_count``; the count stays unknown
    instead of being fabricated.
    """
    entry = _lang_metadata_entry(state, lang_name)
    if entry is not None:
        return _metadata_with_derived_timestamp(state, lang_name, entry), True, True
    evidence, scanned = _derived_scan_evidence(state, lang_name)
    if scanned:
        return evidence, True, False
    return {}, False, False


def _scoped_scan_metadata(
    state: Mapping[str, Any],
    lang_name: str,
    *,
    evidence: Mapping[str, Any],
    scanned: bool,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    raw = state.get("scan_metadata")
    raw_source = raw.get("source") if isinstance(raw, Mapping) else None
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            if key not in SCAN_METADATA_RESERVED_KEYS:
                continue
            if not scanned and key in _SCAN_EVIDENCE_MARKERS:
                continue
            metadata[str(key)] = copy.deepcopy(value)
    if scanned:
        metadata[lang_name] = copy.deepcopy(dict(evidence))
        metadata["source"] = "scan"
    elif raw_source != "plan_reconstruction":
        metadata["source"] = "empty"
    return metadata


def _restore_scoped_scan_metadata(
    scoped: dict[str, Any],
    lang_name: str,
    *,
    evidence: Mapping[str, Any],
    persisted: bool,
) -> None:
    """Restore persisted count presence after normalization may fabricate one."""
    metadata = scoped.get("scan_metadata")
    if not isinstance(metadata, dict):
        return
    if not persisted:
        metadata[lang_name] = copy.deepcopy(dict(evidence))
        metadata["source"] = "scan"
        return
    entry = metadata.get(lang_name)
    if not isinstance(entry, dict):
        return
    if "scan_count" not in evidence:
        entry.pop("scan_count", None)
    else:
        entry["scan_count"] = evidence["scan_count"]


def _scoped_state(state: Mapping[str, Any], lang_name: str) -> StateModel:
    scoped = copy.deepcopy(dict(state))
    _scope_inventory(scoped, lang_name)
    _scope_scan_history(scoped, lang_name)
    _scope_per_language_maps(scoped, lang_name)
    evidence, scanned, persisted = _selected_scan_evidence(state, lang_name)
    scoped["scan_metadata"] = _scoped_scan_metadata(
        state, lang_name, evidence=evidence, scanned=scanned
    )

    # Whole-document scan scalars are pre-v5 evidence.  Left in place they
    # would be folded into the selected language's metadata by
    # ``ensure_state_defaults`` and overwrite its real scan count/timestamp.
    for key in _LEGACY_SCAN_STATE_KEYS:
        scoped.pop(key, None)

    # Whole-document aggregates, dimensions, and subjective assessments carry
    # no language attribution.  Clear them so recomputation derives the view
    # from the selected language's evidence only, and use None (not 0) so a
    # slice with no measurement cannot publish a fabricated zero.
    for key in _AGGREGATE_SCORE_KEYS:
        scoped[key] = None
    scoped["dimension_scores"] = {}
    scoped["subjective_assessments"] = {}
    scoped["score_evidence"] = {}
    scoped["score_confidence"] = {}
    scoped["lang"] = lang_name

    recompute_stats(cast(StateModel, scoped))
    if scanned:
        _restore_scoped_scan_metadata(
            scoped, lang_name, evidence=evidence, persisted=persisted
        )
    else:
        for key in _AGGREGATE_SCORE_KEYS:
            scoped[key] = None
        scoped["dimension_scores"] = {}
    return cast(StateModel, scoped)


def scope_status_state(state: StateModel, explicit_lang: str) -> StateModel:
    """Return the status view state for an explicit ``--lang`` request.

    * A document without attributable language evidence keeps the whole
      view: legacy states have no split to narrow.
    * A single-language document matching the request also keeps the whole
      view, preserving unstamped legacy records and persisted measurements
      that belong to that one language.
    * A multi-language document narrows to the requested language; a
      requested language absent from a language-attributed document is a
      usage error rather than a silent fallback to another language's
      headline.
    """
    lang_name = _lang_key(explicit_lang)
    languages = known_languages(state)
    if not languages:
        return state
    if lang_name not in languages:
        available = ", ".join(sorted(languages))
        raise UsageError(
            f"--lang {explicit_lang!r} has no persisted evidence in this state "
            f"(recorded languages: {available}). Run `amussis scan --lang "
            f"{explicit_lang}` first, or omit --lang for the whole-project "
            "status."
        )
    if len(languages) == 1:
        return state
    return _scoped_state(state, lang_name)


__all__ = ["known_languages", "scope_status_state"]
