"""Issue upsert/verification helpers for scan merge."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.enums import Status
from amussis.engine._state.filtering import (
    IgnoreSet,
    _reconcile_occurrences,
    issue_suppression_fingerprint,
    merge_group_representative,
)
import amussis.engine._state.filtering as _state_filtering
from amussis.engine.contracts.issues import (
    is_assessment_request,
    is_import_only_work_item,
)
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
    if (
        project_root
        and previous_file
        and previous_file != "."
        and not file_still_exists(previous_file)
    ):
        _stamp_file_deleted(previous, now)
        return 1, True
    if (
        scan_path
        and scan_path != "."
        and previous_file != "."
        and previous_file != scan_path
        and not previous_file.startswith(scan_path.rstrip("/") + "/")
    ):
        return 0, False
    if _suspect_wall_blocks(
        previous,
        detector_key,
        suspect_detectors,
        import_merge=import_merge,
        confirmed_detectors=confirmed_detectors,
    ):
        return 0, False
    if (
        zone_map
        and previous_file
        and not previous.get("suppressed")
        and should_skip_issue(zone_map, previous_file, detector_text)
    ):
        _stamp_zone_policy(previous, detector_text, now, close=False)
        return 0, False
    if (
        not import_merge
        and detector_text
        and not previous.get("suppressed")
        and confirmed_detectors is not None
        and detector_text in confirmed_detectors
    ):
        _stamp_scan_absent(previous, now)
        return 1, True
    return 0, False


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
    open_mechanical = not is_import_only_work_item(previous)
    excluded = exclusions.matches(previous_file) if open_mechanical else None
    if open_mechanical and excluded:
        attested = attested_exclusions.matches(previous_file)
        _stamp_excluded_resolution(previous, attested=attested, now=now)
        return 1, True
    if project_root and not (
        import_merge and is_import_only_work_item(previous)
    ):
        if (
            previous_file
            and previous_file != "."
            and not file_still_exists(previous_file)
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
    if scan_path and scan_path != ".":
        prefix = scan_path.rstrip("/") + "/"
        if (
            previous_file != "."
            and not previous_file.startswith(prefix)
            and previous_file != scan_path
        ):
            return 0, False
    if excluded is None:
        excluded = exclusions.matches(previous_file)
    if excluded:
        if is_import_only_work_item(previous):
            return 0, False
        attested = attested_exclusions.matches(previous_file)
        _stamp_excluded_resolution(previous, attested=attested, now=now)
        return 1, True
    if (
        zone_map
        and previous_file
        and not previous.get("suppressed")
        and should_skip_issue(zone_map, previous_file, detector_text)
    ):
        _stamp_zone_policy(previous, detector_text, now, close=True)
        return 1, True
    if (
        detector_text
        and not previous.get("suppressed")
        and confirmed_detectors is not None
        and detector_text in confirmed_detectors
    ):
        _stamp_scan_absent(previous, now)
        return 1, True
    return 0, False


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
    if confirmed_detectors is None or detector_key not in confirmed_detectors:
        return 0, 0, False
    if scan_path and scan_path != ".":
        prefix = scan_path.rstrip("/") + "/"
        if (
            previous_file != "."
            and not previous_file.startswith(prefix)
            and previous_file != scan_path
        ):
            if previous_status != Status.OPEN:
                scope_note = f"Still absent in current scan scope ({scan_path})"
                if _mark_out_of_scope_absence(
                    previous,
                    now,
                    note=scope_note,
                    scan_path=scan_path,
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


def _merged_duplicate_primary_id(
    previous: dict, legacy_primary_by_duplicate: Mapping[str, str]
) -> str:
    """Return the primary id an ``issue_merge`` resolution points at.

    Rows resolved by the current merge carry it in
    ``resolution_attestation.merged_into``. Legacy rows recorded the link
    only in the surviving primary's ``detail.merged_from``; resolve it
    from the pre-batch claim map so old state keeps honoring its merges.
    Empty when this is not an ``issue_merge`` resolution or no primary is
    recorded.
    """
    attestation = coerce_mapping(previous.get("resolution_attestation"))
    if attestation.get("kind") != "issue_merge":
        return ""
    primary_id = str(attestation.get("merged_into") or "").strip()
    if primary_id:
        return primary_id
    duplicate_id = str(previous.get("id", "")).strip()
    if not duplicate_id:
        return ""
    return str(legacy_primary_by_duplicate.get(duplicate_id) or "")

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
        _suppression_metadata_from_state(
            existing,
            ignore_metadata,
        )
    )

    # Legacy rows recorded the merge link only in the primary's
    # ``detail.merged_from``. Snapshot the claims before the pass runs:
    # the loop below replaces primary details (withdrawing their claims)
    # as it merges, but a duplicate's merge target was fixed when the
    # merge happened, so legacy links must resolve against the claims this
    # batch started with, not the mid-pass residue. First claimant wins,
    # mirroring the merge that wrote the claims.
    legacy_primary_by_duplicate: dict[str, str] = {}
    for primary_id, primary in existing.items():
        if not isinstance(primary, dict):
            continue
        detail = primary.get("detail")
        merged_from = detail.get("merged_from") if isinstance(detail, dict) else None
        if not isinstance(merged_from, list):
            continue
        for duplicate_id in merged_from:
            if (
                isinstance(duplicate_id, str)
                and duplicate_id
                and duplicate_id not in legacy_primary_by_duplicate
            ):
                legacy_primary_by_duplicate[duplicate_id] = str(primary_id)
    ignore_set = IgnoreSet(ignore, effective_ignore_metadata, fingerprints=suppression_fingerprints)

    for caller_issue in current_issues:
        # Normalise on a copy: filling in detector/file/note/lang must not
        # leak into dicts the caller may reuse after the merge.
        issue = dict(caller_issue)
        issue_id = issue["id"]
        detector = coerce_text(issue.get("detector")) or "unknown"
        issue["detector"] = detector
        if not isinstance(issue.get("file"), str):
            issue["file"] = ""
        if issue.get("note") is not None and not isinstance(issue["note"], str):
            issue["note"] = None
        current_ids.add(issue_id)
        by_detector[detector] = by_detector.get(detector, 0) + 1
        matched_ignore = ignore_set.match(
            issue_id,
            issue["file"],
            issue=issue,
        )
        if matched_ignore:
            ignored_count += 1

        if lang:
            issue["lang"] = lang

        if issue_id not in existing:
            existing[issue_id] = dict(issue)
            if matched_ignore:
                existing[issue_id]["suppressed"] = True
                existing[issue_id]["suppressed_at"] = now
                existing[issue_id]["suppression_pattern"] = matched_ignore
                continue
            new_count += 1
            changed_detectors.add(detector)
            continue

        previous = existing[issue_id]
        previous_detail = previous.get("detail")
        previous.update(
            last_seen=now,
            tier=issue["tier"],
            confidence=issue["confidence"],
            summary=issue["summary"],
            detail=issue.get("detail", {}),
        )
        # Merge metadata in detail is state-owned (written by
        # ``review --merge``), never by the reporting payload, so
        # it survives refreshes: carry merged_from/merged_at forward
        # when the incoming detail lacks them (and the previous
        # value has the right shape). A refresh replacing detail
        # wholesale must not erase a primary's merged_from member
        # list, or the group registry is lost for later passes once
        # a reopened stand-in's own attestation has been popped.
        if isinstance(previous_detail, Mapping):
            current_detail = previous.get("detail")
            if isinstance(current_detail, Mapping):
                merged_detail = dict(current_detail)
                carried_any = False
                if "merged_from" not in merged_detail:
                    members = previous_detail.get("merged_from")
                    if isinstance(members, list) and all(
                        isinstance(member, str) for member in members
                    ):
                        merged_detail["merged_from"] = list(members)
                        carried_any = True
                if "merged_at" not in merged_detail:
                    merged_at = previous_detail.get("merged_at")
                    if isinstance(merged_at, str):
                        merged_detail["merged_at"] = merged_at
                        carried_any = True
                if carried_any:
                    previous["detail"] = merged_detail
        if "zone" in issue:
            previous["zone"] = issue["zone"]
        if lang and not previous.get("lang"):
            previous["lang"] = lang

        attestation = previous.get("resolution_attestation")
        if (
            previous["status"] == Status.WONTFIX
            and isinstance(attestation, dict)
            and attestation.get("scan_verified")
        ):
            attestation["scan_verified"] = False
            attestation.pop("scan_verified_at", None)
            attestation.pop("scan_verification_text", None)

        if matched_ignore:
            previous["suppressed"] = True
            previous["suppressed_at"] = now
            previous["suppression_pattern"] = matched_ignore
            continue

        previous["suppressed"] = False
        previous["suppressed_at"] = None
        previous["suppression_pattern"] = None

        if previous["status"] == Status.WONTFIX:
            attestation = previous.get("resolution_attestation")
            if isinstance(attestation, dict):
                attestation["scan_verified"] = False

        if previous["status"] in (Status.FIXED, Status.AUTO_RESOLVED, Status.FALSE_POSITIVE):
            if (
                is_assessment_request(previous)
                and previous["status"] in {Status.FIXED, Status.AUTO_RESOLVED}
                and (coerce_mapping(previous.get("resolution_attestation"))).get("kind") == "agent_import"
            ):
                continue
            # A merged duplicate stays closed only while its chain still
            # has an open, unsuppressed representative. The chain can
            # change under this same batch (a later entry reopens the
            # primary, an ignore suppresses it), so the decision is
            # deferred to the post-batch pass below instead of being read
            # mid-pass; rows without a merge link keep the inline reopen.
            if previous["status"] == Status.AUTO_RESOLVED:
                primary_id = _merged_duplicate_primary_id(previous, legacy_primary_by_duplicate)
                if primary_id and primary_id != issue_id:
                    deferred_merges.append((issue_id, detector))
                    continue
            previous_status = previous["status"]
            previous["reopen_count"] = previous.get("reopen_count", 0) + 1
            previous["last_reopened_at"] = now
            reopened_count += 1
            if previous_status == Status.FALSE_POSITIVE and issue_id in canonical_false_positive_ids:
                # Canonical FP keeps status; re-detection revokes verification.
                attestation = previous.get("resolution_attestation")
                if isinstance(attestation, dict) and attestation.get("scan_verified"):
                    attestation["scan_verified"] = False
                    attestation.pop("scan_verified_at", None)
                    attestation.pop("scan_verification_text", None)
                continue
            previous.pop("resolution_attestation", None)
            previous.update(
                status=Status.OPEN, resolved_at=None, resolution_kind=None,
                note=f"Reopened (×{previous['reopen_count']}) "
                f"— reappeared in scan (was {previous_status})",
            )
            changed_detectors.add(detector)

    if deferred_merges:
        # Every payload entry has landed, so each deferred duplicate's
        # chain now reflects this batch's status and suppression changes.
        # Reopen only the ones whose whole merge group is closed: an
        # earlier reopened sibling already represents the group for the
        # later entries, and a payload that repeats a row re-decides it
        # against its own reopened state, so one merged concept can never
        # come back as two open rows.
        # Decide against a snapshot taken before any reopening:
        # reopening pops the attestation connecting the stand-in to
        # its group, so later entries decided against live state
        # could no longer reach it once a refreshed primary's member
        # list is gone too. The snapshot keeps those edges; its
        # status advances as each stand-in reopens, while live rows
        # keep the attestation-pop behaviour.
        representative_state = {
            issue_id: dict(row) if isinstance(row, dict) else row
            for issue_id, row in existing.items()
        }
        # The snapshot only advances status on reopens, so one adjacency
        # serves the whole pass.
        adjacency = _state_filtering.merge_group_adjacency(
            representative_state, legacy_primary_by_duplicate.get
        )
        for issue_id, detector in deferred_merges:
            if merge_group_representative(
                issue_id,
                representative_state,
                legacy_primary_of=legacy_primary_by_duplicate.get,
                adjacency=adjacency,
            ):
                continue
            duplicate = existing[issue_id]
            duplicate.pop("resolution_attestation", None)
            duplicate["reopen_count"] = duplicate.get("reopen_count", 0) + 1
            duplicate["last_reopened_at"] = now
            duplicate.update(
                status="open",
                resolved_at=None,
                resolution_kind=None,
                note=(
                    f"Reopened (×{duplicate['reopen_count']}) "
                    "— reappeared in scan (was auto_resolved)"
                ),
            )
            snapshot_duplicate = representative_state.get(issue_id)
            if isinstance(snapshot_duplicate, dict):
                snapshot_duplicate["status"] = "open"
            reopened_count += 1
            changed_detectors.add(detector)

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
