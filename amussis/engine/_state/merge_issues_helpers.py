"""Private helpers for scan-merge semantic corrections and suppression metadata."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from amussis.base.enums import Status


def _semantic_correction_target(
    previous: object, issue_id: str, current_ids: set[str]
) -> dict | None:
    if not isinstance(previous, dict) or issue_id in current_ids:
        return None
    if previous.get("status") != Status.OPEN or previous.get("suppressed"):
        return None
    return previous


def _apply_semantic_correction(
    previous: dict,
    correction: Mapping[str, str],
    *,
    lang: str | None,
    confirmed_detectors: set[str],
    suspect_detectors: set[str],
    now: str,
) -> bool:
    proof = _semantic_correction_applies(
        previous,
        correction,
        lang=lang,
        confirmed_detectors=confirmed_detectors,
        suspect_detectors=suspect_detectors,
    )
    if proof is None:
        return False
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
    return True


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


def _correction_detail_matches(
    previous: dict, *, kind: str, key: str, line: str
) -> bool:
    detail = previous.get("detail")
    if not isinstance(detail, dict):
        return False
    return (
        detail.get("kind") == kind
        and str(detail.get("key", "")) == key
        and str(detail.get("line", "")) == line
    )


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
    return _correction_detail_matches(previous, kind=kind, key=key, line=line)


def _copied_ignore_metadata(
    ignore_metadata: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    metadata: dict[str, dict[str, Any]] = {}
    for raw_pattern, raw in (ignore_metadata or {}).items():
        if isinstance(raw, Mapping):
            metadata[str(raw_pattern)] = dict(raw)
    return metadata


def _recorded_fingerprints(metadata: dict[str, dict[str, Any]], pattern: str) -> list:
    entry = metadata.setdefault(pattern, {})
    recorded = entry.get("fingerprints")
    if not isinstance(recorded, list):
        recorded = []
        entry["fingerprints"] = recorded
    return recorded


def _known_fingerprints(
    seen: dict[str, set[str]], pattern: str, recorded: list
) -> set[str]:
    known = seen.get(pattern)
    if known is None:
        known = {str(value) for value in recorded if value}
        seen[pattern] = known
    return known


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


def _suppression_metadata_core(
    existing: Mapping[str, Any],
    metadata: dict[str, dict[str, Any]],
    fingerprint_fn: Callable[[Any], str],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    fingerprints: dict[str, str] = {}
    seen: dict[str, set[str]] = {}
    for key, issue in existing.items():
        pattern = _suppression_pattern_for(issue)
        if pattern is None:
            continue
        recorded = _recorded_fingerprints(metadata, pattern)
        known = _known_fingerprints(seen, pattern, recorded)
        fingerprint = fingerprint_fn(issue)
        fingerprints[str(issue.get("id") or key)] = fingerprint
        if fingerprint in known:
            continue
        known.add(fingerprint)
        recorded.append(fingerprint)
    return metadata, fingerprints
