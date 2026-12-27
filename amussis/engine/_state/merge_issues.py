"""Issue upsert/verification helpers for scan merge."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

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
from amussis.engine._state.merge_issues_rows import (
    _absent_row_eligible,
    _row_outside_scoped_files,
    _row_skips_lang,
    _semantic_correction_skip,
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

    previous_open_by_detector = _open_counts_by_detector(existing)
    suspect = _import_only_detectors(existing)

    if ran_detectors is not None:
        suspect.update(
            _unreported_detectors(existing, current_by_detector, ran_detectors)
        )
        return suspect

    for detector, previous_count in previous_open_by_detector.items():
        if detector in suspect or current_by_detector.get(detector, 0) > 0:
            continue
        if previous_count >= 3:
            suspect.add(detector)

    return suspect


def _open_counts_by_detector(existing: dict) -> dict[str, int]:
    previous_open_by_detector: dict[str, int] = {}
    for issue in existing.values():
        if issue["status"] != Status.OPEN:
            continue
        detector = coerce_text(issue.get("detector")) or "unknown"
        previous_open_by_detector[detector] = (
            previous_open_by_detector.get(detector, 0) + 1
        )
    return previous_open_by_detector


def _import_only_detectors(existing: dict) -> set[str]:
    return {
        coerce_text(issue.get("detector")) or "unknown"
        for issue in existing.values()
        if isinstance(issue, dict) and is_import_only_work_item(issue)
    }


def _unreported_detectors(
    existing: dict,
    current_by_detector: dict[str, int],
    ran_detectors: set[str],
) -> set[str]:
    existing_detectors = {
        coerce_text(issue.get("detector")) or "unknown"
        for issue in existing.values()
    }
    reported_detectors = {
        detector for detector, count in current_by_detector.items() if count > 0
    }
    return existing_detectors - ran_detectors - reported_detectors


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
        proof = _semantic_correction_applies(
            previous,
            correction,
            lang=lang,
            confirmed_detectors=confirmed_detectors,
            suspect_detectors=suspect_detectors,
        )
        if proof is None:
            continue
        rule, evidence = proof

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


def _semantic_correction_applies(
    previous: dict,
    correction: Mapping[str, str],
    *,
    lang: str | None,
    confirmed_detectors: set[str],
    suspect_detectors: set[str],
) -> tuple[str, str] | None:
    """Return (rule, evidence) when the correction applies to this issue."""
    detector = str(correction.get("detector", ""))
    if not _correction_matches_issue(
        previous, detector, correction, confirmed_detectors, suspect_detectors
    ):
        return None
    # Same total lang predicate as ``verify_disappeared``:
    # a lang-scoped scan never touches another language's — or a
    # lang-less legacy — record, corrections included.
    if lang and previous.get("lang") != lang:
        return None
    rule = str(correction.get("rule", "")).strip()
    evidence = str(correction.get("evidence", "")).strip()
    if not rule or not evidence:
        return None
    return rule, evidence


def _correction_matches_issue(
    previous: dict,
    detector: str,
    correction: Mapping[str, str],
    confirmed_detectors: set[str],
    suspect_detectors: set[str],
) -> bool:
    """True when a correction targets this confirmed, matching issue row."""
    kind = str(correction.get("kind", "")).strip()
    file_name = str(correction.get("file", "")).strip()
    key = str(correction.get("key", "")).strip()
    line = str(correction.get("line", "")).strip()
    if not all((detector, kind, file_name, key, line)):
        return False
    if previous.get("detector") != detector or previous.get("file") != file_name:
        return False
    if detector not in confirmed_detectors or detector in suspect_detectors:
        return False
    detail = previous.get("detail")
    if not isinstance(detail, dict):
        return False
    return (
        detail.get("kind") == kind
        and str(detail.get("key", "")) == key
        and str(detail.get("line", "")) == line
    )


class _AbsentPass(NamedTuple):
    current_ids: set[str]
    semantic_correction_ids: set[str] | None
    lang: str | None
    scoped_files: frozenset[str] | None
    now: str
    scan_path: str | None
    project_root: str | None
    suspect_detectors: set[str]
    import_merge: bool
    confirmed_detectors: set[str] | None
    zone_map: Any
    exclusions: _ExclusionSet
    attested_exclusions: _ExclusionSet
    file_still_exists: Callable[[str], bool]


def _suspect_wall_blocks(
    previous: dict,
    detector_key: str,
    ctx: _AbsentPass,
) -> bool:
    if detector_key not in ctx.suspect_detectors:
        return False
    return not (
        not ctx.import_merge
        and not is_import_only_work_item(previous)
        and ctx.confirmed_detectors is not None
        and detector_key in ctx.confirmed_detectors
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
    ctx: _AbsentPass,
) -> bool:
    """True when tree evidence proves the issue's source file is gone."""
    if not ctx.project_root or (
        ctx.import_merge and is_import_only_work_item(previous)
    ):
        return False
    return bool(
        previous_file
        and previous_file != "."
        and not ctx.file_still_exists(previous_file)
    )


def _resolve_stranded_scan_excluded(
    previous: dict,
    ctx: _AbsentPass,
    previous_file: str,
    detector_text: str,
    detector_key: str,
) -> tuple[int, bool]:
    """Return (resolved_delta, detector_added) for a stranded scan_excluded row."""
    # Import-only or still-excluded rows stay stranded; deletion is tree
    # evidence and outranks scope/wall; the zone flip stays uncounted.
    if (
        is_import_only_work_item(previous)
        or ctx.exclusions.matches(previous_file)
    ):
        return 0, False
    if _resolves_by_deletion(previous, previous_file, ctx):
        _stamp_file_deleted(previous, ctx.now)
        return 1, True
    if _outside_narrowed_scope(previous_file, ctx.scan_path):
        return 0, False
    if _suspect_wall_blocks(previous, detector_key, ctx):
        return 0, False
    if _zone_policy_skips(
        ctx.zone_map, previous, previous_file, detector_text
    ):
        _stamp_zone_policy(previous, detector_text, ctx.now, close=False)
        return 0, False
    if not ctx.import_merge and _confirmed_scan_absence(
        previous, detector_text, ctx.confirmed_detectors
    ):
        _stamp_scan_absent(previous, ctx.now)
        return 1, True
    return 0, False


def _resolve_open_exclusion(
    previous: dict,
    previous_file: str,
    import_only: bool,
    ctx: _AbsentPass,
) -> tuple[int, bool] | None:
    """Stamp an exclusion resolution before tree evidence for an OPEN row."""
    if import_only or not ctx.exclusions.matches(previous_file):
        return None
    attested = ctx.attested_exclusions.matches(previous_file)
    _stamp_excluded_resolution(previous, attested=attested, now=ctx.now)
    return 1, True


def _resolve_open_by_inference(
    previous: dict,
    previous_file: str,
    detector_text: str,
    ctx: _AbsentPass,
) -> tuple[int, bool] | None:
    """Apply zone-policy then confirmed-absence inference to an OPEN row."""
    if _zone_policy_skips(ctx.zone_map, previous, previous_file, detector_text):
        _stamp_zone_policy(previous, detector_text, ctx.now, close=True)
        return 1, True
    if _confirmed_scan_absence(previous, detector_text, ctx.confirmed_detectors):
        _stamp_scan_absent(previous, ctx.now)
        return 1, True
    return None


def _resolve_open_disappeared(
    previous: dict,
    ctx: _AbsentPass,
    previous_file: str,
    detector_text: str,
    detector_key: str,
) -> tuple[int, bool]:
    """Return (resolved_delta, detector_added) for an OPEN absent row."""
    # Operator disposition outranks tree evidence: exclusion stamps first,
    # then deletion, then the suspect wall and narrowed scope.
    import_only = is_import_only_work_item(previous)
    exclusion = _resolve_open_exclusion(
        previous, previous_file, import_only, ctx
    )
    if exclusion is not None:
        return exclusion
    if _resolves_by_deletion(previous, previous_file, ctx):
        _stamp_file_deleted(previous, ctx.now)
        return 1, True
    if _suspect_wall_blocks(previous, detector_key, ctx):
        return 0, False
    if _outside_narrowed_scope(previous_file, ctx.scan_path):
        return 0, False
    # Import-origin OPEN rows stay open at the second exclusion guard.
    if import_only and ctx.exclusions.matches(previous_file):
        return 0, False
    inferred = _resolve_open_by_inference(
        previous, previous_file, detector_text, ctx
    )
    if inferred is not None:
        return inferred
    return 0, False


def _mark_narrowed_out_of_scope(
    previous: dict,
    previous_status: object,
    ctx: _AbsentPass,
) -> bool:
    """Record out-of-scope absence for a narrowed scan on a non-open row."""
    if previous_status == Status.OPEN or ctx.scan_path is None:
        return False
    scope_note = f"Still absent in current scan scope ({ctx.scan_path})"
    return _mark_out_of_scope_absence(
        previous,
        ctx.now,
        note=scope_note,
        scan_path=ctx.scan_path,
    )


def _resolve_non_open_disappeared(
    previous: dict,
    previous_status: object,
    ctx: _AbsentPass,
    previous_file: str,
    detector_key: str,
) -> tuple[int, int, bool]:
    """Return (resolved_delta, out_of_scope_delta, detector_added)."""
    # Narrowed scope records out-of-scope before the second exclusion guard;
    # excluded files never collect scan-verified evidence.
    if _suspect_wall_blocks(previous, detector_key, ctx):
        return 0, 0, False
    if not _detector_confirmed(detector_key, ctx.confirmed_detectors):
        return 0, 0, False
    if _outside_narrowed_scope(previous_file, ctx.scan_path):
        if _mark_narrowed_out_of_scope(previous, previous_status, ctx):
            return 0, 1, True
        return 0, 0, False
    if ctx.exclusions.matches(previous_file):
        return 0, 0, False
    verification_note = (
        "Still absent from scan after manual wontfix"
        if previous_status == Status.WONTFIX
        else "Still absent from scan after manual resolution"
    )
    if _mark_scan_verified(
        previous,
        ctx.now,
        note=verification_note,
        attestation_text="Absent from detector output in latest scan",
    ):
        return 1, 0, True
    return 0, 0, False


def _stranded_scan_excluded(previous_status: object, previous: dict) -> bool:
    return (
        previous_status == Status.AUTO_RESOLVED
        and previous.get("resolution_kind") == "scan_excluded"
    )


def _row_detector_keys(previous: dict) -> tuple[str, str]:
    detector_text = coerce_text(previous.get("detector"))
    return detector_text, detector_text or "unknown"


def _verify_absent_issue(
    issue_id: str,
    previous: dict,
    ctx: _AbsentPass,
) -> tuple[int, int, int, str, bool]:
    """Resolve one absent issue row; return counters, detector and changed flag."""
    if _semantic_correction_skip(issue_id, ctx.semantic_correction_ids):
        return 0, 0, 0, "", False
    previous_status = previous.get("status")
    stranded_scan_excluded = _stranded_scan_excluded(previous_status, previous)
    status_allowed = previous_status in (
        Status.OPEN, Status.WONTFIX, Status.FIXED, Status.FALSE_POSITIVE
    )
    if not _absent_row_eligible(
        issue_id, status_allowed, stranded_scan_excluded, ctx.current_ids
    ):
        return 0, 0, 0, "", False
    if _row_skips_lang(previous, ctx.lang):
        return 0, 1, 0, "", False
    previous_file = coerce_text(previous.get("file"))
    if _row_outside_scoped_files(previous_file, ctx.scoped_files):
        return 0, 0, 0, "", False
    detector_text, detector_key = _row_detector_keys(previous)
    if stranded_scan_excluded:
        resolved_delta, detector_added = _resolve_stranded_scan_excluded(
            previous, ctx, previous_file, detector_text, detector_key
        )
        return resolved_delta, 0, 0, detector_key, detector_added
    if previous_status == Status.OPEN:
        resolved_delta, detector_added = _resolve_open_disappeared(
            previous, ctx, previous_file, detector_text, detector_key
        )
        return resolved_delta, 0, 0, detector_key, detector_added
    resolved_delta, out_of_scope_delta, detector_added = (
        _resolve_non_open_disappeared(
            previous, previous_status, ctx, previous_file, detector_key
        )
    )
    return resolved_delta, 0, out_of_scope_delta, detector_key, detector_added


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
    pass_ctx = _AbsentPass(
        current_ids=current_ids, semantic_correction_ids=semantic_correction_ids,
        lang=lang, now=now, suspect_detectors=suspect_detectors, exclusions=exclusions,
        scoped_files=scoped_files, project_root=project_root, import_merge=import_merge,
        scan_path=scan_path, confirmed_detectors=confirmed_detectors, zone_map=zone_map,
        attested_exclusions=attested_exclusions, file_still_exists=file_still_exists,
    )

    for issue_id, previous in existing.items():
        (
            resolved_delta,
            skipped_delta,
            out_of_scope_delta,
            detector_key,
            detector_added,
        ) = _verify_absent_issue(issue_id, previous, pass_ctx)
        resolved += resolved_delta
        skipped_other_lang += skipped_delta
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


def _suppression_pattern_for(issue: Any) -> str | None:
    """Return the issue's ``::`` suppression pattern when fingerprinted."""
    if not isinstance(issue, Mapping) or not issue.get("suppressed"):
        return None
    pattern = issue.get("suppression_pattern")
    if not pattern:
        return None
    text = str(pattern)
    if "*" in text or "::" not in text:
        return None
    return text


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
    for raw_pattern, raw in (ignore_metadata or {}).items():
        if isinstance(raw, Mapping):
            metadata[str(raw_pattern)] = dict(raw)

    fingerprints: dict[str, str] = {}
    seen: dict[str, set[str]] = {}
    for key, issue in existing.items():
        pattern = _suppression_pattern_for(issue)
        if pattern is None:
            continue
        entry = metadata.setdefault(pattern, {})
        recorded = entry.get("fingerprints")
        if not isinstance(recorded, list):
            recorded = []
            entry["fingerprints"] = recorded
        known = seen.get(pattern)
        if known is None:
            known = {str(value) for value in recorded if value}
            seen[pattern] = known
        fingerprint = issue_suppression_fingerprint(issue)
        fingerprints[str(issue.get("id") or key)] = fingerprint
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
