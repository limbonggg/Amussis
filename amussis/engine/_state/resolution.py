"""State resolution operations (match + resolve)."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from amussis.base.enums import Status

__all__ = [
    "FORBIDDEN_CALLER_EVIDENCE_FIELDS",
    "VERDICT_REASON_TOKEN",
    "coerce_assessment_score",
    "match_issues",
    "normalize_operator_verdict",
    "normalize_resolution_status",
    "normalize_verdict_reason",
    "resolve_issue_ids",
    "resolve_issues",
]

VERDICT_REASON_TOKEN = "strict_is_corroborated"
"""Canonical verdict-reason token: a scan must corroborate the verdict
before either strict channel grants credit for it."""

_OPERATOR_VERDICT_ALIASES: dict[str, str] = {
    Status.FIXED: Status.FIXED,
    Status.FALSE_POSITIVE: Status.FALSE_POSITIVE,
    "false-positive": Status.FALSE_POSITIVE,
}

_VERDICT_REASON_ALIASES = frozenset({VERDICT_REASON_TOKEN, "strict-is-corroborated"})

_OPERATOR_RESOLUTION_STATUSES = frozenset(
    {
        Status.OPEN,
        Status.WONTFIX,
        Status.DEFERRED,
        Status.TRIAGED_OUT,
        Status.QUARANTINED,
    }
)

FORBIDDEN_CALLER_EVIDENCE_FIELDS = frozenset(
    {
        "resolution_kind",
        "resolution_attestation",
        "scan_verified",
        "scan_verified_at",
        "settled_kind",
        "duplicate_of",
    }
)
"""Record fields only reconciliation may write. Caller payloads and
command namespaces carrying them are injection attempts, not input:
a pre-stamped scan-corroboration would mint strict credit no scan
ever earned."""


def normalize_operator_verdict(value: object) -> str:
    """Canonicalize a typed operator verdict to its snake_case token.

    Exactly ``fixed``, ``false_positive``, and ``false-positive`` are
    accepted — no case folding, no trimming, no other types. Anything
    else (bool/int/list/dict, ``auto_resolved``, merger outcome names,
    misspellings) raises :class:`ValueError` naming the remedy, so an
    invalid preset can never degrade into a neutral status entry.
    """
    if isinstance(value, str) and value in _OPERATOR_VERDICT_ALIASES:
        return _OPERATOR_VERDICT_ALIASES[value]
    raise ValueError(
        f"invalid operator verdict {value!r}: expected 'fixed' or "
        "'false_positive' ('false-positive' accepted). "
        "'auto_resolved' and other merger outcome names are not "
        "operator verdicts."
    )


def normalize_verdict_reason(value: object) -> str:
    """Canonicalize the required verdict-reason token to snake_case.

    Only the exact tokens ``strict-is-corroborated`` and
    ``strict_is_corroborated`` are accepted. The token records that the
    operator knows strict credit still waits for a covering scan; it
    never substitutes for that scan.
    """
    if isinstance(value, str) and value in _VERDICT_REASON_ALIASES:
        return VERDICT_REASON_TOKEN
    raise ValueError(
        f"invalid verdict reason {value!r}: this verdict requires the "
        f"exact reason '{VERDICT_REASON_TOKEN}' "
        "('strict-is-corroborated' accepted)."
    )


def normalize_resolution_status(value: object) -> str:
    """Validate a caller-supplied resolution target status.

    Operator verdicts normalize through :func:`normalize_operator_verdict`;
    the remaining lifecycle statuses pass through unchanged. Merger-owned
    ``auto_resolved`` and every non-string or unrecognized value raise
    :class:`ValueError` before any record is touched.
    """
    if isinstance(value, Status):
        token: object = value.value
    else:
        token = value
    if isinstance(token, str) and token in _OPERATOR_VERDICT_ALIASES:
        return _OPERATOR_VERDICT_ALIASES[token]
    if isinstance(token, str) and token in _OPERATOR_RESOLUTION_STATUSES:
        return token
    raise ValueError(
        f"invalid resolution status {value!r}: expected an operator "
        "verdict ('fixed', 'false_positive'/'false-positive') or one of "
        f"{sorted(_OPERATOR_RESOLUTION_STATUSES)}. 'auto_resolved' is "
        "written only by reconciliation during a scan."
    )

from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.text_utils import is_numeric
from amussis.base.rounding import display_score
from amussis.engine._state import recompute_stats
from amussis.engine._state.filtering import _matches_pattern
from amussis.engine._state.scope import scan_path_of
from amussis.engine.contracts.issues import (
    is_imported_confirmed_concern,
    is_review_defect_work_item,
)
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import preserve_integrity_target, scan_count_for_lang
from amussis.engine.contracts.state_types import (
    StateModel,
    SubjectiveAssessment,
)
from amussis.engine._state.schema import (
    ensure_state_defaults,
    validate_state_invariants,
)

# Verified ``auto_resolved`` kinds whose evidence an attested reattribution to
# ``fixed`` may carry over (see ``reattribute_auto_resolved``). Mirrors
# ``VERIFIED_RESOLUTION_KINDS`` in ``engine/_scoring/policy/core.py``; a pin in
# ``test_merge_precedence_precedence_pins.py`` fails if the two drift apart.
_VERIFIED_AUTO_RESOLVED_KINDS = frozenset(
    {"file_deleted", "zone_policy", "excluded", "scan_absent", "lang_absent"}
)


def coerce_assessment_score(value: object) -> float | None:
    """Normalize a subjective assessment score payload to a 0-100 float.

    Returns ``None`` when the value cannot be interpreted as a numeric score
    (e.g. bools, non-numeric strings, missing keys).
    """
    if isinstance(value, (str, bytes, int, float)) and is_numeric(value):
        return display_score(max(0.0, min(100.0, float(value))))
    if isinstance(value, dict):
        raw = value.get("score")
        if not isinstance(raw, (str, bytes, int, float)) or not is_numeric(raw):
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
        if not is_review_defect_work_item(issue) and not is_imported_confirmed_concern(issue):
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
    verdict_reason: str | None = None,
) -> list[str]:
    """Set issue status for matches and return affected issue IDs.

    ``reattribute_auto_resolved`` (attested ``fixed`` only) preserves a
    verified ``auto_resolved`` record's evidence across the reattribution:
    operator disposition outranks tree evidence, but it must not *downgrade*
    it — see :func:`_resolve_matches`.

    ``status`` is normalized by :func:`normalize_resolution_status`
    before anything is touched: verdict spellings canonicalize, and
    merger-owned or unrecognized statuses raise ``ValueError``.
    ``verdict_reason`` (typed-verdict door only) must be the exact
    corroboration token when supplied and is recorded on the
    attestation; it grants no strict credit by itself.
    """
    canonical_status = normalize_resolution_status(status)
    canonical_reason = (
        normalize_verdict_reason(verdict_reason) if verdict_reason is not None else None
    )
    status_filter = (
        "all"
        if canonical_status == Status.OPEN
        or (
            canonical_status == Status.FIXED
            and bool(attestation)
        )
        else Status.OPEN
    )
    matches = match_issues(state, pattern, status_filter=status_filter)
    return _resolve_matches(
        state,
        matches,
        canonical_status,
        note,
        attestation,
        reattribute_auto_resolved=reattribute_auto_resolved,
        verdict_reason=canonical_reason,
    )


def resolve_issue_ids(
    state: StateModel,
    issue_ids: Iterable[str],
    status: str,
    note: str | None = None,
    attestation: str | None = None,
    *,
    reattribute_auto_resolved: bool = False,
    verdict_reason: str | None = None,
) -> list[str]:
    """Resolve exact IDs as one batch, recomputing statistics and validating once.

    Unknown IDs, duplicates, suppressed issues, and ineligible current statuses
    are ignored. Unlike ``resolve_issues``, IDs are never treated as patterns.
    Affected IDs retain their input order. Status and verdict reason are
    validated before the batch is touched, so a bad preset in a durable
    skip/false-positive batch fails closed with no partial write.
    """
    status = normalize_resolution_status(status)
    canonical_reason = (
        normalize_verdict_reason(verdict_reason) if verdict_reason is not None else None
    )
    ensure_state_defaults(state)
    issues = state["work_items"]

    def _eligible(issue: dict) -> bool:
        if status == Status.OPEN or issue.get("status") == Status.OPEN:
            return True
        # Attested reattribution reaches ``auto_resolved`` records, mirroring
        # ``resolve_issues``; without flag+attestation they stay ineligible
        # (the skip/autofix doors never pass the flag).
        return bool(
            reattribute_auto_resolved
            and status == Status.FIXED
            and bool(attestation)
            and issue.get("status") == Status.AUTO_RESOLVED
        )

    matches = [
        issue
        for issue_id in dict.fromkeys(issue_ids)
        if (issue := issues.get(issue_id)) is not None
        and not issue.get("suppressed")
        and _eligible(issue)
    ]
    return _resolve_matches(
        state,
        matches,
        status,
        note,
        attestation,
        reattribute_auto_resolved=reattribute_auto_resolved,
        verdict_reason=canonical_reason,
    )


def _resolve_matches(
    state: StateModel,
    matches: Iterable[dict],
    status: str,
    note: str | None,
    attestation: str | None,
    *,
    reattribute_auto_resolved: bool = False,
    verdict_reason: str | None = None,
) -> list[str]:
    """Apply the shared resolution semantics and finalize a complete batch."""
    now = utc_now()
    resolved: list[str] = []
    resolved_issues: list[dict] = []

    def _wontfix_scan_count(issue: dict) -> int:
        lang = issue.get("lang")
        return scan_count_for_lang(state, lang if isinstance(lang, str) else None)

    def _refresh_original_wontfix(issue: dict) -> None:
        if status != Status.FIXED or issue.get("detector") != "stale_wontfix":
            return
        detail = coerce_mapping(issue.get("detail"))
        original_issue_id = detail.get("original_issue_id")
        if not isinstance(original_issue_id, str) or not original_issue_id:
            return
        original = state["work_items"].get(original_issue_id)
        if not isinstance(original, dict) or original.get("status") != Status.WONTFIX:
            return
        snapshot_scan_count = _wontfix_scan_count(original)
        original["wontfix_scan_count"] = snapshot_scan_count
        original["wontfix_snapshot"] = {
            "captured_at": now,
            "scan_count": snapshot_scan_count,
            "tier": original.get("tier"),
            "confidence": original.get("confidence"),
            "detail": copy.deepcopy(original.get("detail", {})),
        }

    for issue in matches:
        previous_status = str(issue.get("status", Status.OPEN)).strip() or Status.OPEN
        if status == Status.FIXED and previous_status not in {Status.OPEN, Status.AUTO_RESOLVED}:
            continue
        if status == Status.OPEN and previous_status == Status.OPEN:
            continue

        extra_updates: dict[str, object] = {}
        if status == Status.WONTFIX:
            snapshot_scan_count = _wontfix_scan_count(issue)
            extra_updates["wontfix_scan_count"] = snapshot_scan_count
            extra_updates["wontfix_snapshot"] = {
                "captured_at": now,
                "scan_count": snapshot_scan_count,
                "tier": issue.get("tier"),
                "confidence": issue.get("confidence"),
                "detail": copy.deepcopy(issue.get("detail", {})),
            }
        if status == Status.OPEN:
            issue["reopen_count"] = int(issue.get("reopen_count", 0) or 0) + 1
            issue["last_reopened_at"] = now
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
        preserve_verified = (
            reattribute_auto_resolved
            and status == Status.FIXED
            and previous_status == Status.AUTO_RESOLVED
            and previous_kind in _VERIFIED_AUTO_RESOLVED_KINDS
        )
        if preserve_verified:
            resolution_attestation["scan_verified"] = True
            previous_attestation = issue.get("resolution_attestation")
            if isinstance(previous_attestation, dict):
                for field in ("scan_verified_at", "scan_verification_text"):
                    if field in previous_attestation:
                        resolution_attestation[field] = previous_attestation[field]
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
        _refresh_original_wontfix(issue)
        resolved.append(issue["id"])
        resolved_issues.append(issue)

    _mark_stale_assessments_on_review_resolve(
        state,
        status=status,
        resolved_issues=resolved_issues,
        now=now,
    )

    recompute_stats(
        state,
        scan_path=scan_path_of(state),
        subjective_integrity_target=preserve_integrity_target(state),
    )
    validate_state_invariants(state)
    return resolved
