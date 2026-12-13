"""Issue upsert/verification helpers for scan merge."""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.discovery.file_paths import _normalize_exclusion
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

_SCAN_CORROBORATED_KIND = "scan_corroborated"
_SCAN_OUT_OF_SCOPE_KIND = "scan_out_of_scope"
_SCAN_ABSENT_KIND = "scan_absent"
_ATTESTED_STATUSES = (Status.FIXED, Status.FALSE_POSITIVE)
_LEGACY_OUT_OF_SCOPE_TEXT = "Still absent in current scan scope"

class _ExclusionSet:
    """A fixed exclusion-pattern tuple compiled once for a whole merge pass.

    ``matches_exclusion`` re-normalises its pattern argument on every call, so
    a merge checking ``issues × patterns`` repeated the same string work for
    every issue even though the patterns never change during the pass. The
    normalisation happens once here (lazily, so invalid patterns fail at the
    same first-match point as before); matching mirrors ``matches_exclusion``
    branch for branch and the behaviour tests compare the two over a matrix
    of paths and patterns.
    """

    __slots__ = ("_raw", "_compiled")

    def __init__(self, patterns: tuple[str, ...] | list[str]) -> None:
        self._raw = tuple(patterns)
        self._compiled: tuple[tuple[str, bool, bool], ...] | None = None

    def _patterns(self) -> tuple[tuple[str, bool, bool], ...]:
        if self._compiled is None:
            compiled = []
            for exclusion in self._raw:
                pattern = _normalize_exclusion(exclusion)
                if pattern:
                    compiled.append((pattern, "*" in pattern, "/" in pattern))
            self._compiled = tuple(compiled)
        return self._compiled

    def matches(self, rel_path: str) -> bool:
        patterns = self._patterns()
        if not patterns:
            return False
        parts = Path(rel_path).parts
        normalized_path: str | None = None
        for pattern, has_star, has_slash in patterns:
            if pattern in parts:
                return True
            if has_star:
                if any(fnmatch.fnmatch(part, pattern) for part in parts):
                    return True
                if has_slash:
                    if normalized_path is None:
                        normalized_path = rel_path.removeprefix("./")
                    if fnmatch.fnmatch(normalized_path, pattern):
                        return True
            if has_slash:
                if normalized_path is None:
                    normalized_path = rel_path.removeprefix("./")
                if (
                    normalized_path == pattern
                    or normalized_path.startswith(pattern + "/")
                ):
                    return True
        return False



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


def _mark_scan_verified(
    issue: dict,
    now: str,
    *,
    note: str,
    attestation_text: str,
) -> bool:
    """Record detector corroboration and return whether it adds new evidence.

    A wontfix record keeps the operator's rationale in ``note``:
    the corroboration boilerplate must not clobber it. The evidence is still
    recorded on the attestation, where every consumer can read it; no
    ``resolution_kind`` is stamped for wontfix because scoring charges it in
    every mode and no consumer reads a verified kind for that status.
    """
    issue["suppressed"] = False
    issue["suppressed_at"] = None
    issue["suppression_pattern"] = None
    if issue.get("status") != Status.WONTFIX:
        issue["note"] = note
    existing = issue.get("resolution_attestation")
    if not isinstance(existing, dict):
        existing = {}
        issue["resolution_attestation"] = existing
    new_evidence = (
        not existing.get("scan_verified")
        or existing.get("scan_verification_text") != attestation_text
    )
    existing["scan_verified"] = True
    existing["scan_verified_at"] = now
    existing["scan_verification_text"] = attestation_text
    if issue.get("status") in _ATTESTED_STATUSES:
        issue["resolution_kind"] = _SCAN_CORROBORATED_KIND
    return new_evidence


def _mark_out_of_scope_absence(
    issue: dict,
    now: str,
    *,
    note: str,
    scan_path: str,
) -> bool:
    """Record that a narrowed scan never covered this finding, without verifying it.

    Absence from a scan that did not read the file says nothing about the
    finding: setting `scan_verified` here would let a `scan --path subdir`
    certify every disposition whose file lives outside ``subdir``. The
    observation is recorded as `resolution_kind: scan_out_of_scope` (only when
    no real corroboration exists to keep) and memoized on the attestation so
    repeating the same scan stays idempotent.
    """
    issue["suppressed"] = False
    issue["suppressed_at"] = None
    issue["suppression_pattern"] = None
    issue["note"] = note
    existing = issue.get("resolution_attestation")
    if not isinstance(existing, dict):
        existing = {}
        issue["resolution_attestation"] = existing
    new_evidence = existing.get("out_of_scope_scan_path") != scan_path
    existing["out_of_scope_scan_path"] = scan_path
    existing["out_of_scope_at"] = now
    if (
        issue.get("status") in _ATTESTED_STATUSES
        and existing.get("scan_verified") is not True
    ):
        issue["resolution_kind"] = _SCAN_OUT_OF_SCOPE_KIND
    return new_evidence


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


_RESOLUTION_KIND_BY_NOTE = (
    ("source file no longer exists", "file_deleted"),
    ("zone policy now skips", "zone_policy"),
    ("absent from latest detector output", _SCAN_ABSENT_KIND),
)

# Exact merge-written boilerplate prefixes. A legacy note matching one of
# these verbatim is merge output, not operator prose.
_NOTE_PREFIX_BY_KIND = {
    "file_deleted": "Auto-resolved: source file no longer exists",
    "zone_policy": "Auto-resolved: zone policy now skips",
    _SCAN_ABSENT_KIND: "Auto-resolved: absent from latest detector output",
}


def _backfill_resolution_kinds(existing: dict) -> None:
    """Stamp the current `resolution_kind` vocabulary on records from before it.

    Two legacy shapes predate the vocabulary's current meaning:

    * an ``auto_resolved`` record written before ``resolution_kind`` existed
      gets the kind its note describes;
    * a ``fixed``/``false_positive`` record stamped by a narrowed scan carries
      ``scan_verified`` even though that scan never covered its file. Older
      versions wrote the scope note as the verification text, so the shape is
      recognizable: keep the status and note, clear the verification claim,
      and record the observation as ``scan_out_of_scope``. Without this repair
      the inversion fix would inherit records that read as verified precisely
      because they were never checked.
    """
    for previous in existing.values():
        if previous.get("status") == Status.AUTO_RESOLVED:
            _backfill_auto_resolution_kind(previous)
            continue
        _repair_legacy_out_of_scope_stamp(previous)


def _backfill_auto_resolution_kind(previous: dict) -> None:
    """Recover a legacy kind only with corroborating evidence.

    Free-text notes alone must not manufacture a VERIFIED kind: an operator
    note merely containing a fragment exempted the record forever. A record
    earns its kind back only when the attestation already carries scan
    verification evidence (``scan_verified`` with its timestamp/text), or
    when the note is the exact boilerplate the merge itself wrote.
    """
    if previous.get("resolution_kind") is not None:
        return
    attestation = previous.get("resolution_attestation")
    has_evidence = (
        isinstance(attestation, dict)
        and attestation.get("scan_verified") is True
        and bool(attestation.get("scan_verified_at"))
        and bool(attestation.get("scan_verification_text"))
    )
    note = coerce_text(previous.get("note"))
    for fragment, kind in _RESOLUTION_KIND_BY_NOTE:
        boilerplate = note.startswith(_NOTE_PREFIX_BY_KIND[kind])
        if fragment in note and (has_evidence or boilerplate):
            previous["resolution_kind"] = kind
            break


def _repair_legacy_out_of_scope_stamp(previous: dict) -> None:
    if previous.get("status") not in _ATTESTED_STATUSES:
        return
    if previous.get("resolution_kind") is not None:
        return
    attestation = previous.get("resolution_attestation")
    if not isinstance(attestation, dict):
        return
    if attestation.get("scan_verified") is not True:
        return
    text = attestation.get("scan_verification_text")
    if not isinstance(text, str) or not text.startswith(_LEGACY_OUT_OF_SCOPE_TEXT):
        return
    attestation["scan_verified"] = False
    attestation.pop("scan_verified_at", None)
    attestation.pop("scan_verification_text", None)
    previous["resolution_kind"] = _SCAN_OUT_OF_SCOPE_KIND


def _exclusion_resolution_note(attested: bool) -> str:
    """Operator-facing note for an exclusion resolution."""
    if attested:
        return "Auto-resolved: file excluded from scan scope"
    return (
        "Auto-resolved: file excluded from scan scope "
        "(scan-time exclude, not attested)"
    )


def _stamp_excluded_resolution(previous: dict, *, attested: bool, now: str) -> None:
    """Resolve an excluded record, feeding the scan_excluded -> excluded chain.

    An attested ``amussis exclude`` stamps ``excluded`` (strict exempts the
    record); a scan-time exclude stamps ``scan_excluded`` so a later
    attestation can still promote it (see ``_attest_stranded_scan_exclusions``).
    """
    previous["status"] = Status.AUTO_RESOLVED
    previous["resolved_at"] = now
    previous["resolution_kind"] = "excluded" if attested else "scan_excluded"
    previous["note"] = _exclusion_resolution_note(attested)
    # The record left the open population: suppression state must not
    # contradict the resolution.
    previous["suppressed"] = False
    previous["suppressed_at"] = None
    previous["suppression_pattern"] = None


def _attest_stranded_scan_exclusions(existing: dict, attested_excludes: tuple[str, ...]) -> int:
    """Promote stranded ``scan_excluded`` records the operator has attested.

    A record stranded by a scan-time ``--exclude`` keeps failing strict
    ``until the operator attests`` (``amussis exclude`` with the same
    pattern). When the attested pattern now covers the record's file, flip
    only the kind and note: the record stays ``auto_resolved`` — no
    reopening, no re-resolved count — but strict exempts it from here on.
    Returns the number of records promoted.
    """
    if not attested_excludes:
        return 0
    attested_matcher = _ExclusionSet(attested_excludes)
    promoted = 0
    for previous in existing.values():
        if previous.get("status") != Status.AUTO_RESOLVED:
            continue
        if previous.get("resolution_kind") != "scan_excluded":
            continue
        if not attested_matcher.matches(coerce_text(previous.get("file"))):
            continue
        previous["resolution_kind"] = "excluded"
        previous["note"] = _exclusion_resolution_note(True)
        previous["suppressed"] = False
        previous["suppressed_at"] = None
        previous["suppression_pattern"] = None
        promoted += 1
    return promoted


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
    import_merge: bool = False,
) -> tuple[int, int, int, set[str]]:
    """Update scan corroboration for issues absent from scan.

    Returns (resolved_count, skipped_other_lang, resolved_out_of_scope, changed_detectors).
    Also promotes stranded ``scan_excluded`` records whose file the attested
    exclusion now covers (see ``_attest_stranded_scan_exclusions``); those do
    not count toward ``resolved_count``. Queue-tracked work stays
    user-controlled unless the detector is known to
    have run in the current scan or the source file no longer exists.
    Precedence is operator disposition > tree evidence > absence inference:
    an excluded mechanical record is stamped by the exclusion branch (feeding
    the ``scan_excluded`` -> ``excluded`` attestation chain) while
    import-origin records stay with the import door and fall through to the
    deletion probe, a deleted file's record resolves as ``file_deleted``
    before the suspect wall and before narrowed-scope/zone-policy
    dispositions, and only records whose file still exists fall through to the
    suspect guard. A scan merge probes
    every origin; an import merge (``import_merge``) leaves review records to
    the import door's own disposition. A suppressed open record is never
    zone/scan_absent-resolved; manually resolved items can be scan-verified
    when absent from a detector confirmed to have run — only for files the
    scan actually covered. A narrowed ``scan_path`` that excludes the file
    records ``scan_out_of_scope`` instead and never sets ``scan_verified``.
    """
    resolved = skipped_other_lang = resolved_out_of_scope = 0
    resolved_detectors: set[str] = set()

    _backfill_resolution_kinds(existing)
    _attest_stranded_scan_exclusions(existing, attested_excludes)

    # The pattern tuples are fixed for the whole pass, so they are compiled
    # once here instead of re-normalising every pattern per issue. File
    # existence probes repeat whenever several findings share a file; the
    # cache is scoped to this single pass, so a file created or deleted
    # between merges is always re-probed.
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
        if issue_id in current_ids or previous_status not in (
            Status.OPEN,
            Status.WONTFIX,
            Status.FIXED,
            Status.FALSE_POSITIVE,
        ):
            continue

        # Lang scoping is total: a record naming another
        # language — or no language at all — is not this scan's to
        # disappearance-process. ``DetectorMeta`` carries no lang, so no
        # owning language can be derived for a lang-less record; assigning
        # one from the detector would be a guess dressed as evidence.
        # Lang-less records are processed only by lang-less merges.
        if lang and previous.get("lang") != lang:
            skipped_other_lang += 1
            continue

        previous_file = coerce_text(previous.get("file"))
        detector_text = coerce_text(previous.get("detector"))
        detector_key = detector_text or "unknown"

        # Operator disposition outranks everything for mechanical records: an
        # excluded file is out of scan scope, so its finding's lifecycle
        # belongs to the exclusion narrative — ``scan_excluded`` (strict still
        # charges it) until an attested ``amussis exclude`` promotes it to
        # ``excluded``. Claiming such a record as ``file_deleted`` would
        # permanently break that promotion chain:
        # ``_attest_stranded_scan_exclusions`` promotes only ``scan_excluded``.
        #
        # Import-origin records are exempt: their disposition belongs to the
        # import door, and a scan-time exclusion must not auto-resolve
        # user-held review work. They fall through to the deletion probe (a
        # scan merge still resolves a gone file) and the suspect guard.
        open_mechanical = previous_status == Status.OPEN and not is_import_only_work_item(previous)
        excluded = exclusions.matches(previous_file) if open_mechanical else None
        if open_mechanical and excluded:
            attested = attested_exclusions.matches(previous_file)
            _stamp_excluded_resolution(previous, attested=attested, now=now)
            resolved_detectors.add(detector_key)
            resolved += 1
            continue

        # Deletion evidence follows the operator-exclusion stamp (mechanical
        # records only) and precedes the suspect wall. The suspect guard blocks
        # *absence inference* — a detector that did not run proves nothing by
        # staying silent. An os.path.exists probe is not absence inference: it
        # is a tree fact checkable without reading any code, and a file that no
        # longer exists cannot yield its finding again. Skipped slow phases
        # (``--skip-slow``) and phases that crashed without a coverage record
        # must not turn a deleted file's finding into an unmarked permanent
        # open record.
        #
        # Deletion also outranks the narrowed-scope and zone-policy
        # dispositions below: a gone file is out of every scope, and a zone
        # policy about where live code belongs is moot once the file is gone.
        # Exclusion is different — it is an operator disposition with its own
        # promotion chain, which is why it runs first.
        #
        # Import merges leave review records alone: their disposition belongs
        # to the import door (``preserve_open_issue_ids``,
        # ``auto_resolve_review_issues``, stale-holistic bookkeeping), so an
        # import never resolves user-held review work through this probe. A
        # scan merge probes every origin: a file that no longer exists cannot
        # yield its finding again for any detector.
        if (
            previous_status == Status.OPEN
            and project_root
            and not (import_merge and is_import_only_work_item(previous))
        ):
            early_file_path = previous_file
            if (
                early_file_path
                and early_file_path != "."
                and not file_still_exists(early_file_path)
            ):
                previous["status"] = Status.AUTO_RESOLVED
                previous["resolved_at"] = now
                previous["resolution_kind"] = "file_deleted"
                previous["note"] = "Auto-resolved: source file no longer exists"
                resolved_detectors.add(detector_key)
                resolved += 1
                continue

        # The suspect wall is detector-granular but exemptions are
        # record-granular: a mixed-origin detector (``concerns``)
        # is seeded suspect by its import-origin records, yet its
        # scan-origin records carry their own confirmation. Lift the wall
        # per record when the record is not import-only and a confirmed
        # detector ran this scan; import-only records stay behind the wall.
        # Never on an import merge: the import door publishes ``concerns``
        # potentials, but an import must not absence-resolve anything —
        # that is the scan door's evidence to give (deletion-probe
        # precedent above).
        if detector_key in suspect_detectors and not (
            not import_merge
            and not is_import_only_work_item(previous)
            and confirmed_detectors is not None
            and detector_key in confirmed_detectors
        ):
            continue

        if previous_status != Status.OPEN and (
            confirmed_detectors is None
            or detector_key not in confirmed_detectors
        ):
            continue

        if scan_path and scan_path != ".":
            prefix = scan_path.rstrip("/") + "/"
            # ``file == "."`` reads in-scope here exactly as scoring's
            # ``issue_in_scan_scope`` reads it: one predicate,
            # two consumers, no divergence.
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
                        resolved_detectors.add(detector_key)
                        resolved_out_of_scope += 1
                continue

        # Non-open records (and the force-resolve case) still reach the
        # exclusion guard here, after the narrowed-scope branch has had its
        # chance to attest ``scan_out_of_scope``. An excluded file must never
        # collect ``_mark_scan_verified`` evidence from a scan that skipped it.
        if excluded is None:
            excluded = exclusions.matches(previous_file)
        # The import-only OPEN exemption carried from the early guard
        #: a scan-time exclusion must not auto-resolve
        # user-held review work, even under --force-resolve — and the
        # record stays held open here rather than falling through to
        # absence inference below.
        if excluded:
            if previous_status == Status.OPEN and is_import_only_work_item(previous):
                continue
            if previous_status == Status.OPEN:
                attested = attested_exclusions.matches(previous_file)
                _stamp_excluded_resolution(previous, attested=attested, now=now)
                resolved_detectors.add(detector_key)
                resolved += 1
            continue

        if previous_status == Status.OPEN:
            file_path = previous_file
            detector = detector_text
            if zone_map and file_path and not previous.get("suppressed") and should_skip_issue(zone_map, file_path, detector):
                previous["status"] = Status.AUTO_RESOLVED
                previous["resolved_at"] = now
                previous["resolution_kind"] = "zone_policy"
                previous["note"] = f"Auto-resolved: zone policy now skips {detector} for this file"
                previous["suppressed"] = False
                previous["suppressed_at"] = None
                previous["suppression_pattern"] = None
                resolved_detectors.add(detector or "unknown")
                resolved += 1
                continue
            if detector and not previous.get("suppressed") and confirmed_detectors is not None and detector in confirmed_detectors:
                previous["status"] = Status.AUTO_RESOLVED
                previous["resolved_at"] = now
                previous["resolution_kind"] = _SCAN_ABSENT_KIND
                previous["note"] = "Auto-resolved: absent from latest detector output"
                previous["suppressed"] = False
                previous["suppressed_at"] = None
                previous["suppression_pattern"] = None
                resolved_detectors.add(detector)
                resolved += 1
                continue
            continue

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
            resolved_detectors.add(detector_key)
            resolved += 1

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
            previous.pop("resolution_attestation", None)
            previous.update(
                status=Status.OPEN,
                resolved_at=None,
                resolution_kind=None,
                note=(
                    f"Reopened (×{previous['reopen_count']}) "
                    f"— reappeared in scan (was {previous_status})"
                ),
            )
            reopened_count += 1
            if (
                previous_status != Status.FALSE_POSITIVE
                or issue_id not in canonical_false_positive_ids
            ):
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
