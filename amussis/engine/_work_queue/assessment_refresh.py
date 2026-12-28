"""Trusted assessment coverage for the current review/triage cycle."""

from __future__ import annotations
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.base.coercions import coerce_sequence
from amussis.engine.contracts.state_reads import last_scan_for_lang


def _trusted_assessment_audits(
    state: dict,
) -> tuple[list[dict], list[dict]]:
    all_audits = [
        entry
        for entry in state.get("assessment_import_audit", []) or []
        if isinstance(entry, dict)
        and isinstance(entry.get("timestamp"), str)
        and entry["timestamp"].strip()
    ]
    audits = [
        entry
        for entry in all_audits
        if entry.get("mode") in TRUSTED_ASSESSMENT_MODES
        and entry.get("trusted") is not False
    ]
    return all_audits, audits


def _max_postflight_scan_timestamp(log: list) -> str:
    return max(
        (
            entry["timestamp"]
            for entry in log
            if isinstance(entry, dict)
            and entry.get("action") == "complete_postflight_scan"
            and isinstance(entry.get("timestamp"), str)
        ),
        default="",
    )


def _initial_import_scans(all_audits: list[dict]) -> set[str]:
    return {
        entry.get("scan_timestamp") or entry["timestamp"]
        for entry in all_audits
        if isinstance(entry.get("scan_timestamp", ""), str)
    }


def _review_import_scan_timestamp(entry: object) -> str | None:
    if not isinstance(entry, dict) or entry.get("action") != "review_import_sync":
        return None
    detail = entry.get("detail")
    timestamp = detail.get("scan_timestamp") if isinstance(detail, dict) else None
    if not timestamp:
        timestamp = entry.get("timestamp")
    return timestamp if isinstance(timestamp, str) else None


def _add_import_scan_timestamps(import_scans: set[str], log: list) -> None:
    for entry in log:
        timestamp = _review_import_scan_timestamp(entry)
        if timestamp is not None:
            import_scans.add(timestamp)


def _apply_scan_history_boundary(
    state: dict, import_scans: set[str], boundary: str
) -> str:
    for entry in state.get("scan_history", []) or []:
        if not isinstance(entry, dict):
            continue
        timestamp = entry.get("timestamp")
        if isinstance(timestamp, str) and timestamp not in import_scans:
            boundary = max(boundary, timestamp)
    return boundary


def _apply_last_scan_boundary(
    state: dict,
    boundary: str,
    latest_audit_timestamp: str,
    review_completed_this_scan: bool,
) -> str:
    last_scan = last_scan_for_lang(state) or None
    if not isinstance(last_scan, str):
        return boundary
    if last_scan <= latest_audit_timestamp or review_completed_this_scan:
        return boundary
    return max(boundary, last_scan)


def _cover_revision_timestamps(
    revisions: dict, boundary: str, covered: dict[str, set[str]]
) -> None:
    for dimension, assessed_at in revisions.items():
        if (
            isinstance(dimension, str)
            and isinstance(assessed_at, str)
            and assessed_at.strip() > boundary
        ):
            covered.setdefault(dimension, set()).add(assessed_at.strip())


def _collect_legacy_coverage(
    audits: list[dict],
    boundary: str,
    covered: dict[str, set[str]],
    legacy_timestamps: set[str],
) -> None:
    for entry in audits:
        timestamp = entry["timestamp"].strip()
        if timestamp <= boundary:
            continue
        revisions = entry.get("assessment_timestamps")
        if not isinstance(revisions, dict):
            legacy_timestamps.add(timestamp)
            continue
        _cover_revision_timestamps(revisions, boundary, covered)


def _legacy_log_dimension(item_id: object) -> str | None:
    if not isinstance(item_id, str):
        return None
    # Legacy logs name retired `subjective::<dimension>` rows;
    # canonical requests key on the bare dimension.
    dimension = item_id.removeprefix("subjective::")
    dimension = dimension.removeprefix("subjective_review::.::")
    if dimension and dimension != item_id:
        return dimension
    return None


def _covered_legacy_dimension_names(details: object) -> list[str]:
    if not isinstance(details, dict):
        return []
    dimensions = details.get("covered_subjective")
    if not isinstance(dimensions, list):
        return []
    names: list[str] = []
    for item_id in dimensions:
        name = _legacy_log_dimension(item_id)
        if name is not None:
            names.append(name)
    return names


def _apply_legacy_review_import_coverage(
    log: list,
    legacy_timestamps: set[str],
    covered: dict[str, set[str]],
) -> None:
    for entry in log:
        if not isinstance(entry, dict) or entry.get("action") != "review_import_sync":
            continue
        timestamp = entry.get("timestamp")
        if not isinstance(timestamp, str) or timestamp not in legacy_timestamps:
            continue
        details = entry.get("detail")
        for dimension in _covered_legacy_dimension_names(details):
            covered.setdefault(dimension, set()).add(timestamp)


def same_cycle_assessment_coverage(
    state: dict,
    plan: dict | None,
    *,
    review_completed_this_scan: bool,
) -> tuple[dict[str, set[str]], str]:
    """Return covered dimension revisions and a conservative legacy fallback.

    Each partial import covers its own assessment timestamps. A later import
    for another dimension must not expire that coverage. A completed postflight
    scan does expire it, so resolving review findings cannot hide the next review.

    Older audits lack dimension metadata. Their matching review-import log
    entries supply coverage; without a matching log, retain only the existing
    newest-audit fallback rather than trusting the whole historical audit list.
    """
    all_audits, audits = _trusted_assessment_audits(state)
    if not audits:
        return {}, ""
    log = coerce_sequence((plan or {}).get("execution_log")) or []
    boundary = _max_postflight_scan_timestamp(log)
    import_scans = _initial_import_scans(all_audits)
    _add_import_scan_timestamps(import_scans, log)
    boundary = _apply_scan_history_boundary(state, import_scans, boundary)
    latest_audit = max(audits, key=lambda entry: entry["timestamp"])
    boundary = _apply_last_scan_boundary(
        state,
        boundary,
        latest_audit["timestamp"],
        review_completed_this_scan,
    )

    covered: dict[str, set[str]] = {}
    legacy_timestamps: set[str] = set()
    _collect_legacy_coverage(audits, boundary, covered, legacy_timestamps)
    _apply_legacy_review_import_coverage(log, legacy_timestamps, covered)

    latest_timestamp = latest_audit["timestamp"].strip()
    legacy_latest = latest_timestamp if latest_timestamp in legacy_timestamps else ""
    return covered, legacy_latest
