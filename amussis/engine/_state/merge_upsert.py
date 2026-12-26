"""Low-level helpers for issue upserts during scan merge."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.enums import Status
from amussis.engine._state.filtering import (
    merge_group_adjacency,
    merge_group_representative,
)
from amussis.engine.contracts.issues import is_assessment_request


def _snapshot_legacy_primary_claims(existing: dict) -> dict[str, str]:
    """Map every legacy ``detail.merged_from`` duplicate to its first claimant.

    Legacy rows recorded the merge link only in the primary's
    ``detail.merged_from``. Snapshot the claims before the pass runs:
    the upsert loop replaces primary details (withdrawing their claims)
    as it merges, but a duplicate's merge target was fixed when the
    merge happened, so legacy links must resolve against the claims this
    batch started with, not the mid-pass residue. First claimant wins,
    mirroring the merge that wrote the claims.
    """
    legacy_primary_by_duplicate: dict[str, str] = {}
    for primary_id, primary in existing.items():
        if not isinstance(primary, dict):
            continue
        detail = primary.get("detail")
        merged_from = detail.get("merged_from") if isinstance(detail, dict) else None
        if not isinstance(merged_from, list):
            continue
        for duplicate_id in merged_from:
            if not isinstance(duplicate_id, str) or not duplicate_id:
                continue
            legacy_primary_by_duplicate.setdefault(duplicate_id, str(primary_id))
    return legacy_primary_by_duplicate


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


def _normalise_current_issue(caller_issue: dict) -> tuple[dict, Any, str]:
    """Copy and normalise an incoming issue payload for merging.

    Normalise on a copy: filling in detector/file/note/lang must not leak
    into dicts the caller may reuse after the merge.
    """
    issue = dict(caller_issue)
    issue_id = issue["id"]
    detector = coerce_text(issue.get("detector")) or "unknown"
    issue["detector"] = detector
    if not isinstance(issue.get("file"), str):
        issue["file"] = ""
    if issue.get("note") is not None and not isinstance(issue["note"], str):
        issue["note"] = None
    return issue, issue_id, detector


def _insert_new_issue(
    existing: dict,
    issue_id: str,
    issue: dict,
    *,
    matched_ignore: str | None,
    now: str,
) -> bool:
    """Insert a fresh row; return whether it counts as newly added."""
    existing[issue_id] = dict(issue)
    if matched_ignore:
        existing[issue_id]["suppressed"] = True
        existing[issue_id]["suppressed_at"] = now
        existing[issue_id]["suppression_pattern"] = matched_ignore
        return False
    return True


def _carried_merge_fields(
    previous_detail: Mapping,
    current_detail: Mapping,
) -> dict[str, Any]:
    """Return state-owned merge fields missing from the incoming detail."""
    carried: dict[str, Any] = {}
    if "merged_from" not in current_detail:
        members = previous_detail.get("merged_from")
        if isinstance(members, list) and all(
            isinstance(member, str) for member in members
        ):
            carried["merged_from"] = list(members)
    if "merged_at" not in current_detail:
        merged_at = previous_detail.get("merged_at")
        if isinstance(merged_at, str):
            carried["merged_at"] = merged_at
    return carried


def _carry_merge_metadata(previous: dict, previous_detail: object) -> None:
    """Carry state-owned merge metadata across a detail refresh.

    Merge metadata in detail is state-owned (written by ``review --merge``),
    never by the reporting payload, so it survives refreshes: carry
    merged_from/merged_at forward when the incoming detail lacks them (and
    the previous value has the right shape). A refresh replacing detail
    wholesale must not erase a primary's merged_from member list, or the
    group registry is lost for later passes once a reopened stand-in's own
    attestation has been popped.
    """
    if not isinstance(previous_detail, Mapping):
        return
    current_detail = previous.get("detail")
    if not isinstance(current_detail, Mapping):
        return
    additions = _carried_merge_fields(previous_detail, current_detail)
    if additions:
        previous["detail"] = {**current_detail, **additions}


def _refresh_existing_issue(
    previous: dict,
    issue: dict,
    *,
    now: str,
    lang: str | None,
) -> None:
    """Refresh scan-owned fields while preserving state-owned metadata."""
    previous_detail = previous.get("detail")
    previous.update(
        last_seen=now,
        tier=issue["tier"],
        confidence=issue["confidence"],
        summary=issue["summary"],
        detail=issue.get("detail", {}),
    )
    _carry_merge_metadata(previous, previous_detail)
    if "zone" in issue:
        previous["zone"] = issue["zone"]
    if lang and not previous.get("lang"):
        previous["lang"] = lang


def _clear_wontfix_scan_evidence(previous: dict) -> None:
    """Revoke stale scan verification on a refreshed wontfix row."""
    attestation = previous.get("resolution_attestation")
    if (
        previous["status"] == Status.WONTFIX
        and isinstance(attestation, dict)
        and attestation.get("scan_verified")
    ):
        attestation["scan_verified"] = False
        attestation.pop("scan_verified_at", None)
        attestation.pop("scan_verification_text", None)


def _apply_suppression_state(
    previous: dict,
    matched_ignore: str | None,
    now: str,
) -> bool:
    """Stamp or clear suppression; return True when the row stays ignored."""
    if matched_ignore:
        previous["suppressed"] = True
        previous["suppressed_at"] = now
        previous["suppression_pattern"] = matched_ignore
        return True
    previous["suppressed"] = False
    previous["suppressed_at"] = None
    previous["suppression_pattern"] = None
    if previous["status"] == Status.WONTFIX:
        attestation = previous.get("resolution_attestation")
        if isinstance(attestation, dict):
            attestation["scan_verified"] = False
    return False


def _is_agent_import_assessment(previous: dict) -> bool:
    """True for a closed assessment import's fixed/auto-resolved row."""
    return bool(
        is_assessment_request(previous)
        and previous["status"] in {Status.FIXED, Status.AUTO_RESOLVED}
        and coerce_mapping(previous.get("resolution_attestation")).get("kind")
        == "agent_import"
    )


def _reopen_closed_issue(
    previous: dict,
    issue_id: str,
    now: str,
    *,
    canonical_false_positive_ids: frozenset[str],
) -> bool:
    """Increment reopen counters; return whether the row reopened to OPEN."""
    previous_status = previous["status"]
    previous["reopen_count"] = previous.get("reopen_count", 0) + 1
    previous["last_reopened_at"] = now
    if (
        previous_status == Status.FALSE_POSITIVE
        and issue_id in canonical_false_positive_ids
    ):
        # Canonical FP keeps status; re-detection revokes verification.
        attestation = previous.get("resolution_attestation")
        if isinstance(attestation, dict) and attestation.get("scan_verified"):
            attestation["scan_verified"] = False
            attestation.pop("scan_verified_at", None)
            attestation.pop("scan_verification_text", None)
        return False
    previous.pop("resolution_attestation", None)
    previous.update(
        status=Status.OPEN,
        resolved_at=None,
        resolution_kind=None,
        note=f"Reopened (×{previous['reopen_count']}) "
        f"— reappeared in scan (was {previous_status})",
    )
    return True


def _handle_closed_issue(
    previous: dict,
    issue_id: str,
    now: str,
    *,
    canonical_false_positive_ids: frozenset[str],
    legacy_primary_by_duplicate: Mapping[str, str],
) -> str | None:
    """Resolve a reappearing closed row to a reopen/defer outcome.

    A merged duplicate stays closed only while its chain still has an
    open, unsuppressed representative. The chain can change under this
    same batch (a later entry reopens the primary, an ignore suppresses
    it), so the decision is deferred to the post-batch pass instead of
    being read mid-pass; rows without a merge link keep the inline reopen.
    """
    if _is_agent_import_assessment(previous):
        return None
    if previous["status"] == Status.AUTO_RESOLVED:
        primary_id = _merged_duplicate_primary_id(previous, legacy_primary_by_duplicate)
        if primary_id and primary_id != issue_id:
            return "deferred"
    reopened = _reopen_closed_issue(
        previous,
        issue_id,
        now,
        canonical_false_positive_ids=canonical_false_positive_ids,
    )
    return "reopened" if reopened else "canonical_fp"


def _update_existing_issue(
    previous: dict,
    issue: dict,
    issue_id: str,
    now: str,
    *,
    lang: str | None,
    matched_ignore: str | None,
    canonical_false_positive_ids: frozenset[str],
    legacy_primary_by_duplicate: Mapping[str, str],
) -> str | None:
    """Refresh an existing row and report any reopen/defer decision."""
    _refresh_existing_issue(previous, issue, now=now, lang=lang)
    _clear_wontfix_scan_evidence(previous)
    if _apply_suppression_state(previous, matched_ignore, now):
        return None
    if previous["status"] not in (
        Status.FIXED,
        Status.AUTO_RESOLVED,
        Status.FALSE_POSITIVE,
    ):
        return None
    return _handle_closed_issue(
        previous,
        issue_id,
        now,
        canonical_false_positive_ids=canonical_false_positive_ids,
        legacy_primary_by_duplicate=legacy_primary_by_duplicate,
    )


def _apply_issue_outcome(
    outcome: str | None,
    issue_id: str,
    detector: str,
    *,
    deferred_merges: list[tuple[str, str]],
    changed_detectors: set[str],
) -> int:
    """Apply an existing-row outcome; return the reopened-count delta."""
    if outcome == "reopened":
        changed_detectors.add(detector)
        return 1
    if outcome == "canonical_fp":
        return 1
    if outcome == "deferred":
        deferred_merges.append((issue_id, detector))
    return 0


def _reopen_deferred_merges(
    existing: dict,
    deferred_merges: list[tuple[str, str]],
    legacy_primary_by_duplicate: Mapping[str, str],
    now: str,
) -> tuple[int, set[str]]:
    """Reopen deferred merged duplicates whose whole merge group is closed.

    Every payload entry has landed, so each deferred duplicate's chain now
    reflects this batch's status and suppression changes. Reopen only the
    ones whose whole merge group is closed: an earlier reopened sibling
    already represents the group for the later entries, and a payload that
    repeats a row re-decides it against its own reopened state, so one
    merged concept can never come back as two open rows.

    Decide against a snapshot taken before any reopening: reopening pops
    the attestation connecting the stand-in to its group, so later entries
    decided against live state could no longer reach it once a refreshed
    primary's member list is gone too. The snapshot keeps those edges; its
    status advances as each stand-in reopens, while live rows keep the
    attestation-pop behaviour.
    """
    representative_state = {
        issue_id: dict(row) if isinstance(row, dict) else row
        for issue_id, row in existing.items()
    }
    # The snapshot only advances status on reopens, so one adjacency
    # serves the whole pass.
    adjacency = merge_group_adjacency(
        representative_state, legacy_primary_by_duplicate.get
    )
    reopened_count = 0
    changed_detectors: set[str] = set()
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
    return reopened_count, changed_detectors
