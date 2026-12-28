"""Low-level helpers for disappearance verification during scan merge."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from amussis.base.coercions import coerce_text
from amussis.base.discovery.file_paths import _normalize_exclusion
from amussis.base.enums import Status

_SCAN_CORROBORATED_KIND = "scan_corroborated"
_SCAN_OUT_OF_SCOPE_KIND = "scan_out_of_scope"
_SCAN_ABSENT_KIND = "scan_absent"
_ATTESTED_STATUSES = (Status.FIXED, Status.FALSE_POSITIVE)
_LEGACY_OUT_OF_SCOPE_TEXT = "Still absent in current scan scope"


class _ExclusionSet:
    """Exclusion patterns compiled once per pass (lazily, so invalid
    patterns fail at the same first-match point as ``matches_exclusion``,
    whose branches this mirrors)."""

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
        normalized_path = rel_path.removeprefix("./")
        for pattern, has_star, has_slash in patterns:
            if _matches_pattern_components(pattern, has_star, parts):
                return True
            if _matches_pattern_path(pattern, has_star, has_slash, normalized_path):
                return True
        return False


def _matches_pattern_components(
    pattern: str,
    has_star: bool,
    parts: tuple[str, ...],
) -> bool:
    if pattern in parts:
        return True
    return has_star and any(fnmatch.fnmatch(part, pattern) for part in parts)


def _matches_pattern_path(
    pattern: str,
    has_star: bool,
    has_slash: bool,
    normalized_path: str,
) -> bool:
    if has_star and has_slash and fnmatch.fnmatch(normalized_path, pattern):
        return True
    if not has_slash:
        return False
    return normalized_path == pattern or normalized_path.startswith(pattern + "/")


def _mark_scan_verified(
    issue: dict,
    now: str,
    *,
    note: str,
    attestation_text: str,
) -> bool:
    """Record corroboration; return whether it is new evidence. A wontfix
    keeps its operator ``note`` (evidence lands on the attestation) and
    earns no ``resolution_kind`` -- scoring charges it in every mode."""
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
    """Record a narrowed scan's non-coverage without verifying: absence
    from a scan that never read the file proves nothing. Memoised on the
    attestation so repeating the scan stays idempotent."""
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


def _has_scan_verification_evidence(previous: dict) -> bool:
    attestation = previous.get("resolution_attestation")
    if not isinstance(attestation, dict):
        return False
    if attestation.get("scan_verified") is not True:
        return False
    return bool(attestation.get("scan_verified_at")) and bool(
        attestation.get("scan_verification_text")
    )


def _resolution_kind_for_note(note: str, has_evidence: bool) -> str | None:
    for fragment, kind in _RESOLUTION_KIND_BY_NOTE:
        boilerplate = note.startswith(_NOTE_PREFIX_BY_KIND[kind])
        if fragment in note and (has_evidence or boilerplate):
            return kind
    return None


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
    has_evidence = _has_scan_verification_evidence(previous)
    note = coerce_text(previous.get("note"))
    kind = _resolution_kind_for_note(note, has_evidence)
    if kind is not None:
        previous["resolution_kind"] = kind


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
    """Stamp ``excluded`` when attested, else ``scan_excluded`` (which a
    later attestation can still promote)."""
    previous["status"] = Status.AUTO_RESOLVED
    previous["resolved_at"] = now
    previous["resolution_kind"] = "excluded" if attested else "scan_excluded"
    previous["note"] = _exclusion_resolution_note(attested)
    previous["suppressed"] = False
    previous["suppressed_at"] = None
    previous["suppression_pattern"] = None


def _attest_stranded_scan_exclusions(existing: dict, attested_excludes: tuple[str, ...]) -> int:
    """Flip kind/note on stranded ``scan_excluded`` records an attested
    pattern now covers: stays ``auto_resolved``, uncounted, strict-exempt."""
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


def _stamp_file_deleted(previous: dict, now: str) -> None:
    previous["status"] = Status.AUTO_RESOLVED
    previous["resolved_at"] = now
    previous["resolution_kind"] = "file_deleted"
    previous["note"] = "Auto-resolved: source file no longer exists"


def _stamp_scan_absent(previous: dict, now: str) -> None:
    previous["status"] = Status.AUTO_RESOLVED
    previous["resolved_at"] = now
    previous["resolution_kind"] = _SCAN_ABSENT_KIND
    previous["note"] = "Auto-resolved: absent from latest detector output"
    previous["suppressed"] = False
    previous["suppressed_at"] = None
    previous["suppression_pattern"] = None


def _stamp_zone_policy(
    previous: dict,
    detector_text: str,
    now: str,
    *,
    close: bool,
) -> None:
    if close:
        previous["status"] = Status.AUTO_RESOLVED
        previous["resolved_at"] = now
    previous["resolution_kind"] = "zone_policy"
    previous["note"] = (
        f"Auto-resolved: zone policy now skips {detector_text} for this file"
    )
    previous["suppressed"] = False
    previous["suppressed_at"] = None
    previous["suppression_pattern"] = None
