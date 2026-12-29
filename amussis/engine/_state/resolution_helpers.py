"""Private helpers for issue resolution state updates."""

from __future__ import annotations

import copy

from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.enums import Status
from amussis.engine.contracts.issues import (
    is_imported_confirmed_concern,
    is_review_defect_work_item,
)
from amussis.engine.contracts.state_reads import scan_count_for_lang
from amussis.engine.contracts.state_types import StateModel, SubjectiveAssessment

# Verified ``auto_resolved`` kinds whose evidence an attested reattribution to
# ``fixed`` may carry over (see ``reattribute_auto_resolved``). Mirrors
# ``VERIFIED_RESOLUTION_KINDS`` in ``engine/_scoring/policy/core.py``; a pin in
# ``test_merge_precedence_precedence_pins.py`` fails if the two drift apart.
_VERIFIED_AUTO_RESOLVED_KINDS = frozenset(
    {"file_deleted", "zone_policy", "excluded", "scan_absent", "lang_absent"}
)


def _touched_review_dimensions(resolved_issues: list[dict]) -> set[str]:
    touched: set[str] = set()
    for issue in resolved_issues:
        if not is_review_defect_work_item(issue) and not is_imported_confirmed_concern(issue):
            continue
        dimension = str(coerce_mapping(issue.get("detail")).get("dimension", "")).strip()
        if dimension:
            touched.add(dimension)
    return touched


def _mark_stale_assessment(
    assessments: dict, dimension: str, *, status: str, now: str
) -> None:
    payload = assessments.get(dimension)
    if isinstance(payload, dict):
        payload["needs_review_refresh"] = True
        payload["refresh_reason"] = f"review_issue_{status}"
        payload["stale_since"] = now
        return
    score = coerce_percent(payload)
    stale: SubjectiveAssessment = {
        "score": 0.0 if score is None else score,
        "needs_review_refresh": True,
        "refresh_reason": f"review_issue_{status}",
        "stale_since": now,
    }
    if score is None:
        stale["placeholder"] = True
    assessments[dimension] = stale


def _wontfix_scan_count(state: StateModel, issue: dict) -> int:
    lang = issue.get("lang")
    return scan_count_for_lang(state, lang if isinstance(lang, str) else None)


def _refresh_original_wontfix(
    state: StateModel, issue: dict, *, status: str, now: str
) -> None:
    if status != Status.FIXED or issue.get("detector") != "stale_wontfix":
        return
    detail = coerce_mapping(issue.get("detail"))
    original_issue_id = detail.get("original_issue_id")
    if not isinstance(original_issue_id, str) or not original_issue_id:
        return
    original = state["work_items"].get(original_issue_id)
    if not isinstance(original, dict) or original.get("status") != Status.WONTFIX:
        return
    snapshot_scan_count = _wontfix_scan_count(state, original)
    original["wontfix_scan_count"] = snapshot_scan_count
    original["wontfix_snapshot"] = {
        "captured_at": now,
        "scan_count": snapshot_scan_count,
        "tier": original.get("tier"),
        "confidence": original.get("confidence"),
        "detail": copy.deepcopy(original.get("detail", {})),
    }


def _issue_previous_status(issue: dict) -> str:
    return str(issue.get("status", Status.OPEN)).strip() or Status.OPEN


def _should_skip_resolution(status: str, previous_status: str) -> bool:
    if status == Status.FIXED:
        return previous_status not in {Status.OPEN, Status.AUTO_RESOLVED}
    if status == Status.OPEN:
        return previous_status == Status.OPEN
    return False


def _wontfix_updates(state: StateModel, issue: dict, now: str) -> dict[str, object]:
    snapshot_scan_count = _wontfix_scan_count(state, issue)
    return {
        "wontfix_scan_count": snapshot_scan_count,
        "wontfix_snapshot": {
            "captured_at": now,
            "scan_count": snapshot_scan_count,
            "tier": issue.get("tier"),
            "confidence": issue.get("confidence"),
            "detail": copy.deepcopy(issue.get("detail", {})),
        },
    }


def _reopen_updates(
    issue: dict,
    *,
    note: str | None,
    attestation: str | None,
    now: str,
    previous_status: str,
) -> dict[str, object]:
    issue["reopen_count"] = int(issue.get("reopen_count", 0) or 0) + 1
    issue["last_reopened_at"] = now
    issue.pop("wontfix_scan_count", None)
    issue.pop("wontfix_snapshot", None)
    previous_note = issue.get("note")
    next_note = note if note is not None else previous_note
    reopen_attestation = {
        "kind": "manual_reopen",
        "text": attestation or note,
        "attested_at": now,
        "scan_verified": False,
        "previous_status": previous_status,
    }
    return {
        "resolved_at": None,
        "note": next_note,
        "resolution_attestation": reopen_attestation,
    }


def _preserve_verified_evidence(
    reattribute_auto_resolved: bool,
    status: str,
    previous_status: str,
    previous_kind: object,
) -> bool:
    return (
        reattribute_auto_resolved
        and status == Status.FIXED
        and previous_status == Status.AUTO_RESOLVED
        and previous_kind in _VERIFIED_AUTO_RESOLVED_KINDS
    )


def _copy_prior_verification_fields(
    resolution_attestation: dict[str, object], previous_attestation: object
) -> None:
    if not isinstance(previous_attestation, dict):
        return
    for field in ("scan_verified_at", "scan_verification_text"):
        if field in previous_attestation:
            resolution_attestation[field] = previous_attestation[field]


def _resolution_attestation(
    issue: dict,
    *,
    status: str,
    previous_status: str,
    now: str,
    attestation: str | None,
    reattribute_auto_resolved: bool,
    verdict_reason: str | None,
) -> tuple[dict[str, object], object, bool]:
    resolution_attestation: dict[str, object] = {
        "kind": "manual",
        "text": attestation,
        "attested_at": now,
        "scan_verified": False,
    }
    if verdict_reason is not None:
        resolution_attestation["verdict_reason"] = verdict_reason
    if previous_status == Status.AUTO_RESOLVED:
        resolution_attestation["previous_status"] = previous_status
    # Attested reattribution preserves verified evidence: a record the
    # merge already verified (``scan_absent``/``file_deleted``/…) stays
    # verified when the operator claims it as ``fixed``. Scoring gates
    # ``fixed`` on ``scan_verified``, not on the kind, so the transfer
    # must carry the verification flag (and its timestamps/text when the
    # prior attestation recorded them) — preserving the kind alone would
    # leave the record charged by verified_strict, strictly worse than
    # the ``auto_resolved`` state it came from.
    previous_kind = issue.get("resolution_kind")
    preserve_verified = _preserve_verified_evidence(
        reattribute_auto_resolved, status, previous_status, previous_kind
    )
    if preserve_verified:
        resolution_attestation["scan_verified"] = True
        _copy_prior_verification_fields(
            resolution_attestation, issue.get("resolution_attestation")
        )
    return resolution_attestation, previous_kind, preserve_verified


def _apply_resolution_updates(
    state: StateModel,
    issue: dict,
    *,
    status: str,
    note: str | None,
    attestation: str | None,
    now: str,
    previous_status: str,
    reattribute_auto_resolved: bool,
    verdict_reason: str | None,
) -> None:
    extra_updates: dict[str, object] = {}
    if status == Status.WONTFIX:
        extra_updates.update(_wontfix_updates(state, issue, now))
    if status == Status.OPEN:
        extra_updates.update(
            _reopen_updates(
                issue,
                note=note,
                attestation=attestation,
                now=now,
                previous_status=previous_status,
            )
        )
    resolution_attestation, previous_kind, preserve_verified = _resolution_attestation(
        issue,
        status=status,
        previous_status=previous_status,
        now=now,
        attestation=attestation,
        reattribute_auto_resolved=reattribute_auto_resolved,
        verdict_reason=verdict_reason,
    )
    updates: dict[str, object] = {
        "status": status,
        "note": note,
        "resolved_at": now,
        "suppressed": False,
        "suppressed_at": None,
        "suppression_pattern": None,
        "resolution_attestation": resolution_attestation,
        "resolution_kind": previous_kind if preserve_verified else None,
    }
    updates.update(extra_updates)
    issue.update(updates)
    _refresh_original_wontfix(state, issue, status=status, now=now)
