"""Private stages extracted from ``amussis.engine._state.merge_history``.

``merge_history`` keeps the scan-history entry points and their direct-import
symbols; these cohesive helpers own boundary-scan stamping and the timestamp
candidate scan that scopes a history refresh.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _stamp_boundary_scan(
    entry: dict[str, Any],
    metadata: dict[str, Any],
    *,
    resolved_lang: str,
    now: str,
    scan_profile: str | None,
    declared_detectors: frozenset[str] | None,
) -> None:
    entry["last_scan"] = now
    entry["deferred_scans_since_boundary"] = 0
    entry["last_deferred_scan"] = None
    # The effective profile is lifecycle presentation state: only a
    # boundary scan stamps it, so a deferred scan leaves the profile
    # governing the current cycle untouched.
    if isinstance(scan_profile, str) and scan_profile.strip().lower() in {
        "objective",
        "full",
        "ci",
    }:
        entry["scan_profile"] = scan_profile.strip().lower()
        entry.pop("profile", None)
    # The declared phase set is boundary-scan evidence too: only a
    # boundary scan restamps it, so a deferred scan cannot shrink the
    # coverage denominator mid-cycle. ``None`` (direct callers) keeps
    # whatever a previous boundary scan recorded.
    if declared_detectors is not None:
        entry["declared_detectors"] = sorted(
            {
                item.strip()
                for item in declared_detectors
                if isinstance(item, str) and item.strip()
            }
        )
    metadata.pop("last_measurement_scan", None)
    metadata.pop("measure_only_scans_since_baseline", None)
    # The "unknown" bucket holds only pre-migration deferred history;
    # no scan will ever stamp that language again, so this boundary
    # absorbs it. Other languages' live counters count since their
    # own last boundary and stay untouched.
    unknown_entry = metadata.get("unknown")
    if resolved_lang != "unknown" and isinstance(unknown_entry, dict):
        unknown_entry["deferred_scans_since_boundary"] = 0


def _timestamp_candidates(values: tuple[object, object]) -> set[str]:
    return {ts for ts in values if isinstance(ts, str) and ts}


def _history_timestamp_candidates(
    latest: object,
    metadata: Mapping[str, Any],
) -> set[str]:
    # Scope by the latest row's own language: another language's entry may
    # carry the same timestamp string (second-resolution clocks collide),
    # and its reconciliation must never rewrite this row's snapshot.
    row_lang = latest.get("lang") if isinstance(latest, dict) else None
    row_key = row_lang.strip().lower() if isinstance(row_lang, str) else ""
    candidates = _timestamp_candidates(
        (
            metadata.get("last_measurement_scan"),
            metadata.get("last_deferred_scan"),
        )
    )
    entry = metadata.get(row_key) if row_key else None
    if isinstance(entry, dict):
        candidates.update(
            _timestamp_candidates(
                (entry.get("last_scan"), entry.get("last_deferred_scan"))
            )
        )
    return candidates
