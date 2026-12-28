"""State read port (contracts layer).

The small read-only surface every consumer cluster shares across the
`_state` package boundary: reaching the work-item mapping, asking where
the inventory came from, and preserving the subjective integrity
target across a rescore. Definitions live here, beside the document
shapes in :mod:`amussis.engine.contracts.state_types`, so queue,
scoring, plan, and review consumers depend on the L1 contract leaf
instead of the persistence-internal schema module. The schema
implementation re-exports these names for its own internal callers;
this module imports nothing from `_state`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_number
from amussis.engine.contracts.issues import WorkItem
from amussis.engine.contracts.state_types import (
    SCAN_METADATA_RESERVED_KEYS,
    ScanMetadataModel,
    StateModel,
)


def work_items_of(state: Mapping[str, Any]) -> dict[str, WorkItem]:
    """Return the canonical work-item mapping. Never returns a copy.

    This is the only sanctioned way to reach work items. ``state["issues"]`` is
    a legacy *on-disk* name handled exclusively by the schema migration.
    """
    items = state.get("work_items")
    return cast(dict[str, WorkItem], items) if isinstance(items, dict) else {}


def _scan_metadata_source(
    state: Mapping[str, Any],
    metadata: Mapping[str, Any] | None,
) -> Mapping[str, Any]:
    if isinstance(metadata, Mapping):
        return metadata
    fallback = state.get("scan_metadata")
    return fallback if isinstance(fallback, Mapping) else {}


def _entry_has_scan_evidence(entry: object) -> bool:
    if not isinstance(entry, Mapping):
        return False
    return bool(entry.get("last_scan") or entry.get("last_deferred_scan"))


def _metadata_has_scan_marker(metadata_dict: Mapping[str, Any]) -> bool:
    if (
        metadata_dict.get("last_deferred_scan")
        or metadata_dict.get("last_measurement_scan")
    ):
        return True
    for key, entry in metadata_dict.items():
        if key in SCAN_METADATA_RESERVED_KEYS:
            continue
        if _entry_has_scan_evidence(entry):
            return True
    return False


def _coerced_source(metadata_dict: Mapping[str, Any]) -> str:
    raw_source = metadata_dict.get("source")
    return raw_source if isinstance(raw_source, str) else ""


def _coerce_scan_source(
    state: Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> str:
    metadata_dict = _scan_metadata_source(state, metadata)
    source = _coerced_source(metadata_dict)
    # A deferred (mid-queue) scan freezes its language's ``last_scan`` at the
    # previous boundary scan; on a first-ever deferred scan there is no
    # boundary timestamp at all, and only its own marker proves a scan ran.
    # Without it the state reads as empty and plan reconstruction discards it.
    # The top-level ``last_scan``/``last_deferred_scan`` reads are the legacy
    # v4 spellings, seen only on documents no loader has normalized yet.
    if state.get("last_scan") or _metadata_has_scan_marker(metadata_dict):
        return "scan"
    if source == "plan_reconstruction":
        return source
    return "empty"


def carry_measurement_metadata(
    normalized: ScanMetadataModel,
    metadata: Mapping[str, Any],
) -> None:
    """Carry fold-counter scan_metadata keys into ``normalized``.

    The schema rebuilds scan_metadata from scratch on every load; without
    this carry the freshness markers and the lifecycle fold counters are
    dropped on the first round-trip. Carries only the legacy measurement
    family written by the retired lane: the deferred family lives in the
    per-language entries since v5 and is normalized there. Malformed
    values drop to absent.
    """
    last_measurement = metadata.get("last_measurement_scan")
    if isinstance(last_measurement, str) and last_measurement:
        normalized["last_measurement_scan"] = last_measurement
    measure_count = metadata.get("measure_only_scans_since_baseline")
    if isinstance(measure_count, int) and not isinstance(measure_count, bool) and measure_count > 0:
        normalized["measure_only_scans_since_baseline"] = measure_count


def scan_metadata_by_lang(state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the per-language scan-metadata entries (schema v5).

    Every mapping value under ``scan_metadata`` whose key is not a reserved
    project-level key (:data:`SCAN_METADATA_RESERVED_KEYS`) is one language's
    entry. Entries are the live persisted dicts, never copies.
    """
    raw = state.get("scan_metadata")
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(key): cast(dict[str, Any], entry)
        for key, entry in raw.items()
        if key not in SCAN_METADATA_RESERVED_KEYS and isinstance(entry, Mapping)
    }


def _lang_key(lang: str | None) -> str:
    return lang.strip().lower() if isinstance(lang, str) else ""


def lang_scan_metadata(state: Mapping[str, Any], lang: str | None) -> dict[str, Any]:
    """Return one language's scan-metadata entry, or ``{}`` when unscanned.

    The entry is the live persisted dict; absent fields read as missing,
    never as a guessed value. The language key is normalized
    (``strip().lower()``) like every writer; ``None``/blank misses.
    """
    key = _lang_key(lang)
    return scan_metadata_by_lang(state).get(key, {}) if key else {}


def _string_scan_path(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _latest_scan_entry(
    entries: Mapping[str, Mapping[str, Any]],
) -> tuple[str, Mapping[str, Any]]:
    return max(
        entries.items(),
        key=lambda item: str(item[1].get("last_scan") or ""),
    )


def scan_path_of(
    state: Mapping[str, Any], lang: str | None = None
) -> str | None:
    """Read the persisted scan scope: *lang*'s entry, else the project's.

    The scope is persisted input, so it can be any JSON value. Since v5
    the scope lives in ``scan_metadata[lang]``: *lang*'s entry wins; with
    no language the legacy top-level spelling, then the single entry,
    then the most recently scanned entry. A value that is not a string
    reads as ``None``.
    """
    entries = scan_metadata_by_lang(state)
    key = _lang_key(lang)
    if key and key in entries:
        return _string_scan_path(entries[key].get("scan_path"))
    raw = state.get("scan_path")
    if isinstance(raw, str):
        return raw
    if not entries:
        return None
    if len(entries) == 1:
        return _string_scan_path(next(iter(entries.values())).get("scan_path"))
    latest = _latest_scan_entry(entries)
    return _string_scan_path(latest[1].get("scan_path"))


def _nonnegative_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    return None


def _scan_count_value(value: object) -> int | None:
    nonnegative = _nonnegative_int(value)
    if nonnegative is not None:
        return nonnegative
    number = coerce_number(value)
    if number is None:
        return None
    return max(0, int(number))


def _legacy_scan_count_total(state: Mapping[str, Any]) -> int | None:
    version = state.get("version")
    if isinstance(version, int) and not isinstance(version, bool):
        if version >= 5:
            return None
    return _scan_count_value(state.get("scan_count"))


def scan_count_total(state: Mapping[str, Any]) -> int | None:
    """Whole-document scan count: the sum of the per-language entries.

    Schema v5 has no top-level scalar: the project total is the sum. An
    unreadable entry count makes the total unknown — ``None``, never a
    fabricated ``0``; a pre-v5 document's scalar remains its total.
    """
    entries = scan_metadata_by_lang(state)
    if not entries:
        return _legacy_scan_count_total(state)
    total = 0
    for entry in entries.values():
        count = _scan_count_value(entry.get("scan_count"))
        if count is None:
            return None
        total += count
    return total


def _entry_count(entry: Mapping[str, Any]) -> int:
    value = entry.get("scan_count")
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    number = coerce_number(value)
    return max(0, int(number)) if number is not None else 0


def scan_count_for_lang(state: Mapping[str, Any], lang: str | None = None) -> int:
    """Resolve a scan count: *lang*'s entry, else the legacy top-level scalar.

    The top-level read serves documents no loader has normalized yet (the
    v4 spelling). With several entries and no language, the maximum count
    is the project reading — the most-scanned language's ledger.
    """
    entries = scan_metadata_by_lang(state)
    lang = _lang_key(lang) or None
    if lang and lang in entries:
        return _entry_count(entries[lang])
    raw_top = state.get("scan_count")
    if isinstance(raw_top, int) and not isinstance(raw_top, bool):
        return max(0, raw_top)
    top = coerce_number(raw_top)
    if top is not None:
        return max(0, int(top))
    if len(entries) == 1:
        return _entry_count(next(iter(entries.values())))
    return max((_entry_count(entry) for entry in entries.values()), default=0)


def _nonempty_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _latest_last_scan(entries: Mapping[str, Mapping[str, Any]]) -> str:
    stamps: list[str] = []
    for entry in entries.values():
        value = entry.get("last_scan")
        if isinstance(value, str) and value:
            stamps.append(value)
    return max(stamps, default="")


def last_scan_for_lang(state: Mapping[str, Any], lang: str | None = None) -> str:
    """Resolve a boundary-scan timestamp: *lang*'s entry, else project latest.

    Falls back to the legacy top-level ``last_scan`` for documents no
    loader has normalized yet, then to the newest entry timestamp.
    """
    entries = scan_metadata_by_lang(state)
    key = _lang_key(lang)
    if key and key in entries:
        value = _nonempty_str(entries[key].get("last_scan"))
        if value is not None:
            return value
    top = _nonempty_str(state.get("last_scan"))
    if top is not None:
        return top
    return _latest_last_scan(entries)


_SCAN_PROFILES = frozenset({"objective", "full", "ci"})


def _entry_scan_profile(entry: Mapping[str, Any]) -> str | None:
    for key in ("scan_profile", "profile"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip().lower() in _SCAN_PROFILES:
            return value.strip().lower()
    return None


def _latest_scan_metadata_entry(
    entries: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    latest_stamp = max(
        str(entry.get("last_scan") or "") for entry in entries.values()
    )
    if not latest_stamp:
        return None
    latest = [
        entry
        for entry in entries.values()
        if str(entry.get("last_scan") or "") == latest_stamp
    ]
    if len(latest) != 1:
        return None
    return latest[0]


def scan_profile_of(state: Mapping[str, Any], lang: str | None = None) -> str | None:
    """Resolve the effective scan profile recorded in scan metadata.

    The candidate entry is chosen from ``scan_metadata`` itself: an
    explicit language entry wins, then the singleton entry, then the
    entry with the latest ``last_scan``. A tie for latest, or an
    absent/unreadable profile, reads as ``None`` — callers treat that
    as the legacy full presentation. No language signal outside
    ``scan_metadata`` is consulted.
    """
    entries = scan_metadata_by_lang(state)
    if not entries:
        return None
    key = _lang_key(lang)
    if key and key in entries:
        return _entry_scan_profile(entries[key])
    if len(entries) == 1:
        return _entry_scan_profile(next(iter(entries.values())))
    latest = _latest_scan_metadata_entry(entries)
    if latest is None:
        return None
    return _entry_scan_profile(latest)


def subjective_synthesis_suppressed(
    state: Mapping[str, Any], lang: str | None = None
) -> bool:
    """Whether subjective-review synthesis is suppressed for this state."""
    return scan_profile_of(state, lang) in {"objective", "ci"}


def scan_source(state: Mapping[str, Any]) -> str:
    """Return the normalized source that backs the current runtime state."""
    metadata = state.get("scan_metadata")
    return _coerce_scan_source(state, metadata if isinstance(metadata, Mapping) else None)


def scan_metadata(state: Mapping[str, Any]) -> ScanMetadataModel:
    """Return normalized scan metadata for capability-aware command logic."""
    raw = state.get("scan_metadata")
    if isinstance(raw, Mapping):
        return cast(ScanMetadataModel, raw)
    if state.get("last_scan"):
        return {"source": "scan"}
    return {"source": "empty"}


def scan_inventory_available(state: Mapping[str, Any]) -> bool:
    """Whether command consumers can rely on the current issue inventory."""
    return scan_source(state) in {"scan", "plan_reconstruction"}


def scan_metrics_available(state: Mapping[str, Any]) -> bool:
    """Whether scan-derived metrics/timestamps are present."""
    return scan_source(state) == "scan"


def scan_reconstructed_issue_count(state: Mapping[str, Any]) -> int:
    """Return the number of issues reconstructed from a saved plan, if any."""
    if scan_source(state) != "plan_reconstruction":
        return 0
    metadata = scan_metadata(state)
    value = metadata.get("reconstructed_issue_count", 0)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    return 0


def preserve_integrity_target(state: StateModel) -> float | None:
    """Extract the current subjective integrity target so recompute doesn't erase it."""
    raw_integrity = cast(object, state.get("subjective_integrity"))
    if not isinstance(raw_integrity, dict):
        return None
    integrity = raw_integrity
    raw = integrity.get("target_score")
    if raw is None:
        return None
    try:
        return max(0.0, min(100.0, float(raw)))
    except (TypeError, ValueError):
        return None


__all__ = [
    "lang_scan_metadata",
    "last_scan_for_lang",
    "preserve_integrity_target",
    "scan_count_for_lang",
    "scan_inventory_available",
    "scan_metadata_by_lang",
    "scan_metadata",
    "scan_metrics_available",
    "scan_profile_of",
    "scan_reconstructed_issue_count",
    "scan_source",
    "subjective_synthesis_suppressed",
    "work_items_of",
]
