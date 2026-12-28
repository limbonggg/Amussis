"""State resolution operations (match + resolve)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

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

from amussis.base.text_utils import is_numeric
from amussis.base.rounding import display_score
from amussis.engine._state import recompute_stats
from amussis.engine._state.filtering import _matches_pattern
from amussis.engine._state.scope import scan_path_of
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import preserve_integrity_target
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.schema import (
    ensure_state_defaults,
    validate_state_invariants,
)
from amussis.engine._state.resolution_helpers import (
    _apply_resolution_updates,
    _issue_previous_status,
    _mark_stale_assessment,
    _should_skip_resolution,
    _touched_review_dimensions,
    _VERIFIED_AUTO_RESOLVED_KINDS,
)


@dataclass(frozen=True)
class _ResolutionRequest:
    """Options for applying one resolution batch."""

    status: str
    note: str | None = None
    attestation: str | None = None
    reattribute_auto_resolved: bool = False
    verdict_reason: str | None = None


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
    for dimension in sorted(_touched_review_dimensions(resolved_issues)):
        if dimension not in assessments:
            continue
        _mark_stale_assessment(assessments, dimension, status=status, now=now)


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
        _ResolutionRequest(
            status=canonical_status,
            note=note,
            attestation=attestation,
            reattribute_auto_resolved=reattribute_auto_resolved,
            verdict_reason=canonical_reason,
        ),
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
        _ResolutionRequest(
            status=status,
            note=note,
            attestation=attestation,
            reattribute_auto_resolved=reattribute_auto_resolved,
            verdict_reason=canonical_reason,
        ),
    )


def _resolve_matches(
    state: StateModel,
    matches: Iterable[dict],
    request: _ResolutionRequest,
) -> list[str]:
    """Apply the shared resolution semantics and finalize a complete batch."""
    now = utc_now()
    resolved: list[str] = []
    resolved_issues: list[dict] = []
    status = request.status
    note = request.note
    attestation = request.attestation
    reattribute_auto_resolved = request.reattribute_auto_resolved
    verdict_reason = request.verdict_reason

    for issue in matches:
        previous_status = _issue_previous_status(issue)
        if _should_skip_resolution(status, previous_status):
            continue
        _apply_resolution_updates(
            state,
            issue,
            status=status,
            note=note,
            attestation=attestation,
            now=now,
            previous_status=previous_status,
            reattribute_auto_resolved=reattribute_auto_resolved,
            verdict_reason=verdict_reason,
        )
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
