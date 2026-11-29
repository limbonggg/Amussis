"""State resolution operations (match + resolve)."""

from __future__ import annotations

import copy
from collections.abc import Iterable

__all__ = [
    "coerce_assessment_score",
    "match_issues",
    "resolve_issue_ids",
    "resolve_issues",
]

from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.text_utils import is_numeric
from amussis.base.rounding import display_score
from amussis.engine._state import _recompute_stats
from amussis.engine._state.filtering import _matches_pattern
from amussis.engine._state.issue_semantics import is_review_finding
from amussis.engine._state.schema import (
    StateModel,
    ensure_state_defaults,
    utc_now,
    validate_state_invariants,
)


def _preserve_integrity_target(state: StateModel) -> float | None:
    """Extract the current subjective integrity target so recompute doesn't erase it."""
    integrity = state.get("subjective_integrity")
    if not isinstance(integrity, dict):
        return None
    raw = integrity.get("target_score")
    if raw is None:
        return None
    try:
        return max(0.0, min(100.0, float(raw)))
    except (TypeError, ValueError):
        return None


def coerce_assessment_score(value: object) -> float | None:
    """Normalize a subjective assessment score payload to a 0-100 float.

    Returns ``None`` when the value cannot be interpreted as a numeric score
    (e.g. bools, non-numeric strings, missing keys).
    """
    if is_numeric(value):
        return display_score(max(0.0, min(100.0, float(value))))
    if isinstance(value, dict):
        raw = value.get("score")
        if not is_numeric(raw):
            return None
        return display_score(max(0.0, min(100.0, float(raw))))
    return None


def _mark_stale_assessments_on_review_resolve(
    state: StateModel,
    *,
    status: str,
    resolved_issues: list[dict],
    now: str,
) -> None:
    """Mark subjective assessments as stale when review issues are resolved.

    The assessment score is preserved (not zeroed) — only a fresh review import
    should change dimension scores.  The stale marker tells the UI to prompt
    for a re-review.  A legacy non-dict payload is migrated with the
    persisted-input rule: a readable score stays the measurement it spells
    (a genuine 0.0 included), while an unreadable one becomes a ``placeholder``
    — unmeasured, never a measured 0.0.
    """
    assessments = state.get("subjective_assessments")
    if not isinstance(assessments, dict) or not assessments:
        return

    touched_dimensions: set[str] = set()
    for issue in resolved_issues:
        if not is_review_finding(issue):
            continue
        dimension = str(coerce_mapping(issue.get("detail")).get("dimension", "")).strip()
        if dimension:
            touched_dimensions.add(dimension)

    for dimension in sorted(touched_dimensions):
        if dimension not in assessments:
            continue

        payload = assessments.get(dimension)
        if isinstance(payload, dict):
            payload["needs_review_refresh"] = True
            payload["refresh_reason"] = f"review_issue_{status}"
            payload["stale_since"] = now
        else:
            # Legacy non-dict payload: persisted input, so read it with the
            # domain rule (``coerce_percent``), not ``... or 0.0``. The old
            # fallback wrote a *measured* 0.0 for an unreadable value and for
            # a genuine zero alike, with no ``placeholder`` marker — a corrupt
            # assessment became a live 0.0 verdict. Out-of-domain values
            # (``500``, ``-5``) are corrupt too: no clamping into a score.
            score = coerce_percent(payload)
            stale: dict[str, object] = {
                "score": 0.0 if score is None else score,
                "needs_review_refresh": True,
                "refresh_reason": f"review_issue_{status}",
                "stale_since": now,
            }
            if score is None:
                stale["placeholder"] = True
            assessments[dimension] = stale


def match_issues(
    state: StateModel, pattern: str, status_filter: str = "open"
) -> list[dict]:
    """Return issues matching *pattern* with the given status.

    A known full ID selects only that issue, even when its status or
    suppression makes it ineligible. Explicit globs and incomplete prefixes
    still select multiple issues.
    """
    ensure_state_defaults(state)
    exact_id = pattern in state["work_items"]
    return [
        issue
        for issue_id, issue in state["work_items"].items()
        if not exact_id or issue_id == pattern
        if not issue.get("suppressed")
        if (status_filter == "all" or issue["status"] == status_filter)
        and _matches_pattern(issue_id, issue, pattern)
    ]


def resolve_issues(
    state: StateModel,
    pattern: str,
    status: str,
    note: str | None = None,
    attestation: str | None = None,
    *,
    reattribute_auto_resolved: bool = False,
) -> list[str]:
    """Set issue status for matches and return affected issue IDs."""
    status_filter = (
        "all"
        if status == "open"
        or (
            status == "fixed"
            and bool(attestation)
        )
        else "open"
    )
    matches = match_issues(state, pattern, status_filter=status_filter)
    return _resolve_matches(state, matches, status, note, attestation)


def resolve_issue_ids(
    state: StateModel,
    issue_ids: Iterable[str],
    status: str,
    note: str | None = None,
    attestation: str | None = None,
) -> list[str]:
    """Resolve exact IDs as one batch, recomputing statistics and validating once.

    Unknown IDs, duplicates, suppressed issues, and ineligible current statuses
    are ignored. Unlike ``resolve_issues``, IDs are never treated as patterns.
    Affected IDs retain their input order.
    """
    ensure_state_defaults(state)
    issues = state["work_items"]
    matches = [
        issue
        for issue_id in dict.fromkeys(issue_ids)
        if (issue := issues.get(issue_id)) is not None
        and not issue.get("suppressed")
        and (status == "open" or issue["status"] == "open")
    ]
    return _resolve_matches(state, matches, status, note, attestation)


def _resolve_matches(
    state: StateModel,
    matches: Iterable[dict],
    status: str,
    note: str | None,
    attestation: str | None,
) -> list[str]:
    """Apply the shared resolution semantics and finalize a complete batch."""
    now = utc_now()
    resolved: list[str] = []
    resolved_issues: list[dict] = []

    def _refresh_original_wontfix(issue: dict) -> None:
        if status != "fixed" or issue.get("detector") != "stale_wontfix":
            return
        detail = coerce_mapping(issue.get("detail"))
        if not isinstance(detail, dict):
            return
        original_issue_id = detail.get("original_issue_id")
        if not isinstance(original_issue_id, str) or not original_issue_id:
            return
        original = state["work_items"].get(original_issue_id)
        if not isinstance(original, dict) or original.get("status") != "wontfix":
            return
        snapshot_scan_count = int(state.get("scan_count", 0) or 0)
        original["wontfix_scan_count"] = snapshot_scan_count
        original["wontfix_snapshot"] = {
            "captured_at": now,
            "scan_count": snapshot_scan_count,
            "tier": original.get("tier"),
            "confidence": original.get("confidence"),
            "detail": copy.deepcopy(original.get("detail", {})),
        }

    for issue in matches:
        previous_status = str(issue.get("status", "open")).strip() or "open"
        if status == "fixed" and previous_status not in {"open", "auto_resolved"}:
            continue
        if status == "open" and previous_status == "open":
            continue

        extra_updates: dict[str, object] = {}
        if status == "wontfix":
            snapshot_scan_count = int(state.get("scan_count", 0) or 0)
            extra_updates["wontfix_scan_count"] = snapshot_scan_count
            extra_updates["wontfix_snapshot"] = {
                "captured_at": now,
                "scan_count": snapshot_scan_count,
                "tier": issue.get("tier"),
                "confidence": issue.get("confidence"),
                "detail": copy.deepcopy(issue.get("detail", {})),
            }
        if status == "open":
            issue["reopen_count"] = int(issue.get("reopen_count", 0) or 0) + 1
            issue.pop("wontfix_scan_count", None)
            issue.pop("wontfix_snapshot", None)
            previous_note = issue.get("note")
            next_note = note if note is not None else previous_note
            extra_updates["resolved_at"] = None
            extra_updates["note"] = next_note
            reopen_attestation = {
                "kind": "manual_reopen",
                "text": attestation or note,
                "attested_at": now,
                "scan_verified": False,
            }
            reopen_attestation["previous_status"] = previous_status
            extra_updates["resolution_attestation"] = reopen_attestation

        resolution_attestation = {
            "kind": "manual",
            "text": attestation,
            "attested_at": now,
            "scan_verified": False,
        }
        if previous_status == "auto_resolved":
            resolution_attestation["previous_status"] = previous_status
        updates: dict[str, object] = {
            "status": status,
            "note": note,
            "resolved_at": now,
            "suppressed": False,
            "suppressed_at": None,
            "suppression_pattern": None,
            "resolution_attestation": resolution_attestation,
            # A person's disposition replaces whatever the scan recorded, so
            # the scan's reason for the previous resolution does not carry
            # over: the evidence for this one is the attestation alone (and a
            # later scan either corroborates it or does not).
            "resolution_kind": None,
        }
        updates.update(extra_updates)
        issue.update(updates)
        _refresh_original_wontfix(issue)
        resolved.append(issue["id"])
        resolved_issues.append(issue)

    _mark_stale_assessments_on_review_resolve(
        state,
        status=status,
        resolved_issues=resolved_issues,
        now=now,
    )

    _recompute_stats(
        state,
        scan_path=state.get("scan_path"),
        subjective_integrity_target=_preserve_integrity_target(state),
    )
    validate_state_invariants(state)
    return resolved
