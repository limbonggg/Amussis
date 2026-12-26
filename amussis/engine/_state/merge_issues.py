"""Issue upsert/verification helpers for scan merge."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from amussis.base.coercions import coerce_text
from amussis.base.enums import Status
from amussis.engine._state.filtering import (
    IgnoreSet,
    _reconcile_occurrences,
    issue_suppression_fingerprint,
)
from amussis.engine.contracts.issues import is_import_only_work_item
from amussis.engine.contracts.zones import should_skip_issue
from amussis.engine._state.merge_disappear import (
    _ExclusionSet,
    _attest_stranded_scan_exclusions,
    _backfill_resolution_kinds,
    _mark_out_of_scope_absence,
    _mark_scan_verified,
    _stamp_excluded_resolution,
    _stamp_file_deleted,
    _stamp_scan_absent,
    _stamp_zone_policy,
)
from amussis.engine._state.merge_upsert import (
    _apply_issue_outcome,
    _insert_new_issue,
    _normalise_current_issue,
    _reopen_deferred_merges,
    _snapshot_legacy_primary_claims,
    _update_existing_issue,
)


def find_suspect_detectors(
    existing: dict,
    current_by_detector: dict[str, int],
    force_resolve: bool,
    ran_detectors: set[str] | None = None,
) -> set[str]:
    """Detectors without evidence of running in the current merge."""
    if force_resolve:
        return set()

    previous_open_by_detector: dict[str, int] = {}
    for issue in existing.values():
        if issue["status"] != Status.OPEN:
            continue
        detector = coerce_text(issue.get("detector")) or "unknown"
        previous_open_by_detector[detector] = (
            previous_open_by_detector.get(detector, 0) + 1
        )

    suspect: set[str] = {
        coerce_text(issue.get("detector")) or "unknown"
        for issue in existing.values()
        if isinstance(issue, dict) and is_import_only_work_item(issue)
    }

    if ran_detectors is not None:
        existing_detectors = {coerce_text(issue.get("detector")) or "unknown" for issue in existing.values()}
        reported_detectors = {
            detector for detector, count in current_by_detector.items() if count > 0
        }
        suspect.update(existing_detectors - ran_detectors - reported_detectors)
        return suspect

    for detector, previous_count in previous_open_by_detector.items():
        if detector in suspect:
            continue
        if current_by_detector.get(detector, 0) > 0:
            continue
        if previous_count >= 3:
            suspect.add(detector)

    return suspect


def apply_semantic_corrections(
    existing: dict,
    current_ids: set[str],
    corrections: Mapping[str, Mapping[str, str]] | None,
    now: str,
    *,
    lang: str | None,
    scan_path: str | None,
    confirmed_detectors: set[str],
    suspect_detectors: set[str],
) -> set[str]:
    """Apply detector-proven false-positive corrections from a full scan.

    Corrections are scanner-owned evidence, not a generic replacement for a
    user disposition: the item must still be open, absent from the current
    detector output, and produced by a confirmed non-suspect detector.
    """

    # ``None``/``""``/``"."`` all mean full scope, matching
    # ``verify_disappeared`` and ``scope.issue_in_scan_scope``.
    if scan_path not in (None, "", ".") or not corrections:
        return set()

    corrected_issue_ids: set[str] = set()
    for issue_id, correction in corrections.items():
        previous = existing.get(issue_id)
        if not isinstance(previous, dict) or issue_id in current_ids:
            continue
        if previous.get("status") != Status.OPEN or previous.get("suppressed"):
            continue
        detector = str(correction.get("detector", ""))
        correction_kind = str(correction.get("kind", "")).strip()
        correction_file = str(correction.get("file", "")).strip()
        correction_key = str(correction.get("key", "")).strip()
        correction_line = str(correction.get("line", "")).strip()
        detail = previous.get("detail")
        if (
            not detector
            or not correction_kind
            or not correction_file
            or not correction_key
            or not correction_line
            or previous.get("detector") != detector
            or previous.get("file") != correction_file
            or detector not in confirmed_detectors
            or detector in suspect_detectors
            or not isinstance(detail, dict)
            or detail.get("kind") != correction_kind
            or str(detail.get("key", "")) != correction_key
            or str(detail.get("line", "")) != correction_line
        ):
            continue
        # Same total lang predicate as ``verify_disappeared``:
        # a lang-scoped scan never touches another language's — or a
        # lang-less legacy — record, corrections included.
        if lang and previous.get("lang") != lang:
            continue
        rule = str(correction.get("rule", "")).strip()
        evidence = str(correction.get("evidence", "")).strip()
        if not rule or not evidence:
            continue

        previous.update(
            status=Status.FALSE_POSITIVE,
            resolved_at=now,
            note=f"Detector semantic correction ({rule}): {evidence}",
            resolution_kind=None,
            resolution_attestation={
                "kind": "detector_semantic_correction",
                "rule": rule,
                "scan_verified": True,
                "scan_verified_at": now,
                "scan_verification_text": evidence,
            },
        )
        corrected_issue_ids.add(issue_id)

    return corrected_issue_ids


def _suspect_wall_blocks(
    previous: dict,
    detector_key: str,
    suspect_detectors: set[str],
    *,
    import_merge: bool,
    confirmed_detectors: set[str] | None,
) -> bool:
    if detector_key not in suspect_detectors:
        return False
    return not (
        not import_merge
        and not is_import_only_work_item(previous)
        and confirmed_detectors is not None
        and detector_key in confirmed_detectors
    )


def _outside_narrowed_scope(previous_file: str, scan_path: str | None) -> bool:
    """True when a narrowed scan path excludes the issue's file."""
    if not scan_path or scan_path == ".":
        return False
    return (
        previous_file != "."
        and previous_file != scan_path
        and not previous_file.startswith(scan_path.rstrip("/") + "/")
    )


def _zone_policy_skips(
    zone_map: Any,
    previous: dict,
    previous_file: str,
    detector_text: str,
) -> bool:
    """True when zone policy now skips this detector for the file."""
    return bool(
        zone_map
        and previous_file
        and not previous.get("suppressed")
        and should_skip_issue(zone_map, previous_file, detector_text)
    )


def _detector_confirmed(
    detector_key: str,
    confirmed_detectors: set[str] | None,
) -> bool:
    """True when the confirmed-detector set names this detector."""
    return confirmed_detectors is not None and detector_key in confirmed_detectors


def _confirmed_scan_absence(
    previous: dict,
    detector_text: str,
    confirmed_detectors: set[str] | None,
) -> bool:
    """True when a confirmed detector's empty output may resolve the row."""
    return bool(
        detector_text
        and not previous.get("suppressed")
        and _detector_confirmed(detector_text, confirmed_detectors)
    )


def _resolves_by_deletion(
    previous: dict,
    previous_file: str,
    project_root: str | None,
    file_still_exists: Callable[[str], bool],
    *,
    import_merge: bool,
) -> bool:
    """True when tree evidence proves the issue's source file is gone."""
    if not project_root or (import_merge and is_import_only_work_item(previous)):
        return False
    return bool(
        previous_file
        and previous_file != "."
        and not file_still_exists(previous_file)
    )


def _resolve_stranded_scan_excluded(
    previous: dict,
    now: str,
    *,
    previous_file: str,
    detector_text: str,
    detector_key: str,
    exclusions: _ExclusionSet,
    project_root: str | None,
    scan_path: str | None,
    suspect_detectors: set[str],
    import_merge: bool,
    confirmed_detectors: set[str] | None,
    zone_map: Any,
    file_still_exists: Callable[[str], bool],
) -> tuple[int, bool]:
    """Return (resolved_delta, detector_added) for a stranded scan_excluded row."""
    # Import-only or still-excluded rows stay stranded; deletion is tree
    # evidence and outranks scope/wall; the zone flip stays uncounted.
    if is_import_only_work_item(previous) or exclusions.matches(previous_file):
        return 0, False
    if _resolves_by_deletion(
        previous,
        previous_file,
        project_root,
        file_still_exists,
        import_merge=import_merge,
    ):
        _stamp_file_deleted(previous, now)
        return 1, True
    if _outside_narrowed_scope(previous_file, scan_path):
        return 0, False
    if _suspect_wall_blocks(
        previous,
        detector_key,
        suspect_detectors,
        import_merge=import_merge,
        confirmed_detectors=confirmed_detectors,
    ):
        return 0, False
    if _zone_policy_skips(zone_map, previous, previous_file, detector_text):
        _stamp_zone_policy(previous, detector_text, now, close=False)
        return 0, False
    if not import_merge and _confirmed_scan_absence(
        previous, detector_text, confirmed_detectors
    ):
        _stamp_scan_absent(previous, now)
        return 1, True
    return 0, False


def _resolve_open_exclusion(
    previous: dict,
    previous_file: str,
    *,
    import_only: bool,
    exclusions: _ExclusionSet,
    attested_exclusions: _ExclusionSet,
    now: str,
) -> tuple[int, bool] | None:
    """Stamp an exclusion resolution before tree evidence for an OPEN row."""
    if import_only or not exclusions.matches(previous_file):
        return None
    attested = attested_exclusions.matches(previous_file)
    _stamp_excluded_resolution(previous, attested=attested, now=now)
    return 1, True


def _resolve_open_by_inference(
    previous: dict,
    now: str,
    *,
    previous_file: str,
    detector_text: str,
    confirmed_detectors: set[str] | None,
    zone_map: Any,
) -> tuple[int, bool] | None:
    """Apply zone-policy then confirmed-absence inference to an OPEN row."""
    if _zone_policy_skips(zone_map, previous, previous_file, detector_text):
        _stamp_zone_policy(previous, detector_text, now, close=True)
        return 1, True
    if _confirmed_scan_absence(previous, detector_text, confirmed_detectors):
        _stamp_scan_absent(previous, now)
        return 1, True
    return None


def _resolve_open_disappeared(
    previous: dict,
    now: str,
    *,
    previous_file: str,
    detector_text: str,
    detector_key: str,
    exclusions: _ExclusionSet,
    attested_exclusions: _ExclusionSet,
    project_root: str | None,
    scan_path: str | None,
    suspect_detectors: set[str],
    import_merge: bool,
    confirmed_detectors: set[str] | None,
    zone_map: Any,
    file_still_exists: Callable[[str], bool],
) -> tuple[int, bool]:
    """Return (resolved_delta, detector_added) for an OPEN absent row."""
    # Operator disposition outranks tree evidence: exclusion stamps first,
    # then deletion, then the suspect wall and narrowed scope.
    import_only = is_import_only_work_item(previous)
    exclusion = _resolve_open_exclusion(
        previous,
        previous_file,
        import_only=import_only,
        exclusions=exclusions,
        attested_exclusions=attested_exclusions,
        now=now,
    )
    if exclusion is not None:
        return exclusion
    if _resolves_by_deletion(
        previous,
        previous_file,
        project_root,
        file_still_exists,
        import_merge=import_merge,
    ):
        _stamp_file_deleted(previous, now)
        return 1, True
    if _suspect_wall_blocks(
        previous,
        detector_key,
        suspect_detectors,
        import_merge=import_merge,
        confirmed_detectors=confirmed_detectors,
    ):
        return 0, False
    if _outside_narrowed_scope(previous_file, scan_path):
        return 0, False
    # Import-origin OPEN rows stay open at the second exclusion guard.
    if import_only and exclusions.matches(previous_file):
        return 0, False
    inferred = _resolve_open_by_inference(
        previous,
        now,
        previous_file=previous_file,
        detector_text=detector_text,
        confirmed_detectors=confirmed_detectors,
        zone_map=zone_map,
    )
    if inferred is not None:
        return inferred
    return 0, False


def _mark_narrowed_out_of_scope(
    previous: dict,
    previous_status: object,
    now: str,
    *,
    scan_path: str | None,
) -> bool:
    """Record out-of-scope absence for a narrowed scan on a non-open row."""
    if previous_status == Status.OPEN or scan_path is None:
        return False
    scope_note = f"Still absent in current scan scope ({scan_path})"
    return _mark_out_of_scope_absence(
        previous,
        now,
        note=scope_note,
        scan_path=scan_path,
    )


def _resolve_non_open_disappeared(
    previous: dict,
    previous_status: object,
    now: str,
    *,
    previous_file: str,
    detector_key: str,
    exclusions: _ExclusionSet,
    scan_path: str | None,
    suspect_detectors: set[str],
    import_merge: bool,
    confirmed_detectors: set[str] | None,
) -> tuple[int, int, bool]:
    """Return (resolved_delta, out_of_scope_delta, detector_added)."""
    # Narrowed scope records out-of-scope before the second exclusion guard;
    # excluded files never collect scan-verified evidence.
    if _suspect_wall_blocks(
        previous,
        detector_key,
        suspect_detectors,
        import_merge=import_merge,
        confirmed_detectors=confirmed_detectors,
    ):
        return 0, 0, False
    if not _detector_confirmed(detector_key, confirmed_detectors):
        return 0, 0, False
    if _outside_narrowed_scope(previous_file, scan_path):
        if _mark_narrowed_out_of_scope(
            previous, previous_status, now, scan_path=scan_path
        ):
            return 0, 1, True
        return 0, 0, False
    if exclusions.matches(previous_file):
        return 0, 0, False
    verification_note = (
        "Still absent from scan after manual wontfix"
        if previous_status == Status.WONTFIX
        else "Still absent from scan after manual resolution"
    )
    if _mark_scan_verified(
        previous,
        now,
        note=verification_note,
        attestation_text="Absent from detector output in latest scan",
    ):
        return 1, 0, True
    return 0, 0, False


def verify_disappeared(
    existing: dict,
    current_ids: set[str],
    suspect_detectors: set[str],
    now: str,
    *,
    lang: str | None,
    scan_path: str | None,
    exclude: tuple[str, ...] = (),
    attested_excludes: tuple[str, ...] = (),
    project_root: str | None = None,
    zone_map=None,
    confirmed_detectors: set[str] | None = None,
    semantic_correction_ids: set[str] | None = None,
    import_merge: bool = False, scoped_files: frozenset[str] | None = None,
) -> tuple[int, int, int, set[str]]:
    """Update scan corroboration for issues absent from scan.

    Returns (resolved_count, skipped_other_lang, resolved_out_of_scope, changed_detectors).
    Also promotes stranded ``scan_excluded`` records whose file the attested
    exclusion now covers (see ``_attest_stranded_scan_exclusions``); those do
    not count toward ``resolved_count``. Stranded ``scan_excluded`` records
    the scan no longer excludes recover through the OPEN gates in order --
    deletion probe, narrowed-scope guard, suspect wall, zone policy (kind
    flip only, uncounted), scan absence -- and otherwise stay stranded.
    Precedence is operator disposition > tree evidence > absence inference:
    exclusion stamps first, deletion before the wall/scope/zone branches,
    an import merge leaves review records to the import door, a suppressed
    open record is never zone/scan_absent-resolved, and a narrowed
    ``scan_path`` records ``scan_out_of_scope``, never ``scan_verified``.
    """
    resolved = skipped_other_lang = resolved_out_of_scope = 0
    resolved_detectors: set[str] = set()

    _backfill_resolution_kinds(existing)
    _attest_stranded_scan_exclusions(existing, attested_excludes)

    # Patterns compile once per pass; existence probes memoise within it.
    exclusions = _ExclusionSet(exclude)
    attested_exclusions = _ExclusionSet(attested_excludes)
    existence_cache: dict[str, bool] = {}

    def file_still_exists(rel_file: str) -> bool:
        cached = existence_cache.get(rel_file)
        if cached is None:
            assert project_root is not None
            cached = os.path.exists(os.path.join(project_root, rel_file))
            existence_cache[rel_file] = cached
        return cached

    for issue_id, previous in existing.items():
        if semantic_correction_ids and issue_id in semantic_correction_ids:
            continue
        previous_status = previous.get("status")
        stranded_scan_excluded = (
            previous_status == Status.AUTO_RESOLVED
            and previous.get("resolution_kind") == "scan_excluded"
        )
        if issue_id in current_ids or (
            previous_status
            not in (Status.OPEN, Status.WONTFIX, Status.FIXED, Status.FALSE_POSITIVE)
            and not stranded_scan_excluded
        ):
            continue
        if lang and previous.get("lang") != lang:
            skipped_other_lang += 1
            continue
        previous_file = coerce_text(previous.get("file"))
        if (
            scoped_files is not None
            and previous_file.replace("\\", "/").removeprefix("./") not in scoped_files
        ):
            continue
        detector_text = coerce_text(previous.get("detector"))
        detector_key = detector_text or "unknown"

        if stranded_scan_excluded:
            resolved_delta, detector_added = _resolve_stranded_scan_excluded(
                previous,
                now,
                previous_file=previous_file,
                detector_text=detector_text,
                detector_key=detector_key,
                exclusions=exclusions,
                project_root=project_root,
                scan_path=scan_path,
                suspect_detectors=suspect_detectors,
                import_merge=import_merge,
                confirmed_detectors=confirmed_detectors,
                zone_map=zone_map,
                file_still_exists=file_still_exists,
            )
            resolved += resolved_delta
            if detector_added:
                resolved_detectors.add(detector_key)
            continue

        if previous_status == Status.OPEN:
            resolved_delta, detector_added = _resolve_open_disappeared(
                previous,
                now,
                previous_file=previous_file,
                detector_text=detector_text,
                detector_key=detector_key,
                exclusions=exclusions,
                attested_exclusions=attested_exclusions,
                project_root=project_root,
                scan_path=scan_path,
                suspect_detectors=suspect_detectors,
                import_merge=import_merge,
                confirmed_detectors=confirmed_detectors,
                zone_map=zone_map,
                file_still_exists=file_still_exists,
            )
            resolved += resolved_delta
            if detector_added:
                resolved_detectors.add(detector_key)
            continue

        resolved_delta, out_of_scope_delta, detector_added = (
            _resolve_non_open_disappeared(
                previous,
                previous_status,
                now,
                previous_file=previous_file,
                detector_key=detector_key,
                exclusions=exclusions,
                scan_path=scan_path,
                suspect_detectors=suspect_detectors,
                import_merge=import_merge,
                confirmed_detectors=confirmed_detectors,
            )
        )
        resolved += resolved_delta
        resolved_out_of_scope += out_of_scope_delta
        if detector_added:
            resolved_detectors.add(detector_key)

    return resolved, skipped_other_lang, resolved_out_of_scope, resolved_detectors


def upsert_issues(
    existing: dict,
    current_issues: list[dict],
    ignore: list[str],
    now: str,
    *,
    lang: str | None,
    ignore_metadata: Mapping[str, Any] | None = None,
    canonical_false_positive_ids: frozenset[str] = frozenset(),
) -> tuple[set[str], int, int, dict[str, int], int, set[str]]:
    """Insert new issues and update existing ones.

    Returns (current_ids, new_count, reopened_count, by_detector, ignored_count, changed_detectors).
    """
    current_ids: set[str] = set()
    new_count = reopened_count = ignored_count = 0
    by_detector: dict[str, int] = {}
    changed_detectors: set[str] = set()
    deferred_merges: list[tuple[str, str]] = []
    # §4 reconcile BEFORE the fingerprint rebuild + legacy snapshot: both
    # key maps by record id, so a re-keyed survivor must use its new id.
    _reconcile_occurrences(existing, (str(issue.get("id")) for issue in current_issues))
    effective_ignore_metadata, suppression_fingerprints = (
        _suppression_metadata_from_state(existing, ignore_metadata)
    )
    legacy_primary_by_duplicate = _snapshot_legacy_primary_claims(existing)
    ignore_set = IgnoreSet(
        ignore, effective_ignore_metadata, fingerprints=suppression_fingerprints
    )

    for caller_issue in current_issues:
        issue, issue_id, detector = _normalise_current_issue(caller_issue)
        current_ids.add(issue_id)
        by_detector[detector] = by_detector.get(detector, 0) + 1
        matched_ignore = ignore_set.match(issue_id, issue["file"], issue=issue)
        if matched_ignore:
            ignored_count += 1

        if lang:
            issue["lang"] = lang

        if issue_id not in existing:
            if _insert_new_issue(
                existing, issue_id, issue, matched_ignore=matched_ignore, now=now
            ):
                new_count += 1
                changed_detectors.add(detector)
            continue

        outcome = _update_existing_issue(
            existing[issue_id], issue, issue_id, now,
            lang=lang,
            matched_ignore=matched_ignore,
            canonical_false_positive_ids=canonical_false_positive_ids,
            legacy_primary_by_duplicate=legacy_primary_by_duplicate,
        )
        reopened_count += _apply_issue_outcome(
            outcome, issue_id, detector,
            deferred_merges=deferred_merges,
            changed_detectors=changed_detectors,
        )

    if deferred_merges:
        deferred_reopened, deferred_detectors = _reopen_deferred_merges(
            existing, deferred_merges, legacy_primary_by_duplicate, now
        )
        reopened_count += deferred_reopened
        changed_detectors.update(deferred_detectors)

    return current_ids, new_count, reopened_count, by_detector, ignored_count, changed_detectors


def _suppression_metadata_from_state(
    existing: Mapping[str, Any],
    ignore_metadata: Mapping[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Rebuild the ignore-metadata fingerprint lists and hand the hashes back.

    Every suppressed issue under a ``::`` pattern is hashed once and recorded
    in a per-pattern ``set``: the old ``fingerprint not in fingerprints`` list
    scan made a merge with S suppressed issues quadratic in S. The same
    hashes are returned keyed by issue id so :class:`IgnoreSet` can reuse them
    instead of hashing the same issue a second time while matching.
    """
    metadata: dict[str, dict[str, Any]] = {}
    for pattern, raw in (ignore_metadata or {}).items():
        if isinstance(raw, Mapping):
            metadata[str(pattern)] = dict(raw)

    fingerprints: dict[str, str] = {}
    seen: dict[str, set[str]] = {}
    for key, issue in existing.items():
        if not isinstance(issue, Mapping) or not issue.get("suppressed"):
            continue
        suppression_pattern = issue.get("suppression_pattern")
        if not suppression_pattern or "*" in str(suppression_pattern) or "::" not in str(suppression_pattern):
            continue
        entry = metadata.setdefault(str(suppression_pattern), {})
        recorded = entry.setdefault("fingerprints", [])
        if not isinstance(recorded, list):
            recorded = []
            entry["fingerprints"] = recorded
        known = seen.get(str(suppression_pattern))
        if known is None:
            known = {str(value) for value in recorded if value}
            seen[str(suppression_pattern)] = known
        fingerprint = issue_suppression_fingerprint(issue)
        fingerprint_id = str(issue.get("id") or key)
        fingerprints[fingerprint_id] = fingerprint
        if fingerprint in known:
            continue
        known.add(fingerprint)
        recorded.append(fingerprint)
    return metadata, fingerprints


__all__ = [
    "apply_semantic_corrections",
    "verify_disappeared",
    "find_suspect_detectors",
    "upsert_issues",
]
