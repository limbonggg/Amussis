"""Enums for issue attributes.

The canonical persisted form is the plain value: JSON state and CLI arguments
carry the string status and confidence tokens ("open", "high"), and
serialization stays that way. Status and Confidence are StrEnum conveniences
for in-memory decision sites; a member compares and hashes equal to its string
value, so both forms agree in lookups while new comparison code names the
member. Tier is a persisted integer with an IntEnum typing aid. Do not invent a
second encoding for persisted state.
"""

from __future__ import annotations

import enum


class Confidence(enum.StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Status(enum.StrEnum):
    OPEN = "open"
    FIXED = "fixed"
    WONTFIX = "wontfix"
    FALSE_POSITIVE = "false_positive"
    AUTO_RESOLVED = "auto_resolved"
    DEFERRED = "deferred"
    TRIAGED_OUT = "triaged_out"
    # Quarantined: a holistic finding a re-import did not
    # re-report, held out of the queue without being declared fixed. It is
    # lifecycle-documented (docs/development/QUEUE_LIFECYCLE.md): not open (no execution
    # work is created from it), not resolved (it earns no score credit and
    # ``resolved_at`` stays None), so the operator can reopen it with
    # ``plan reopen`` or confirm the disappearance with ``--resolve-missing``.
    QUARANTINED = "quarantined"


_CANONICAL_ISSUE_STATUSES = frozenset(
    {
        Status.OPEN.value,
        Status.FIXED.value,
        Status.WONTFIX.value,
        Status.FALSE_POSITIVE.value,
        Status.AUTO_RESOLVED.value,
        Status.DEFERRED.value,
        Status.TRIAGED_OUT.value,
        Status.QUARANTINED.value,
    }
)
_RESOLVED_STATUSES = frozenset(
    {
        Status.FIXED.value,
        Status.WONTFIX.value,
        Status.FALSE_POSITIVE.value,
        Status.AUTO_RESOLVED.value,
    }
)
# Read-time compatibility only: old persisted documents may still carry the
# pre-``fixed`` token. New writes always use ``Status.FIXED``.
_LEGACY_STATUS_ALIASES = {
    "resolved": Status.FIXED.value,
}


class Tier(enum.IntEnum):
    AUTO_FIX = 1
    QUICK_FIX = 2
    JUDGMENT = 3
    MAJOR_REFACTOR = 4


def canonical_issue_status(
    value: object, *, default: Status = Status.OPEN
) -> Status:
    """Normalize legacy/unknown issue status values to a canonical enum."""
    token = str(value).strip().lower()
    token = _LEGACY_STATUS_ALIASES.get(token, token)
    if token in _CANONICAL_ISSUE_STATUSES:
        return Status(token)
    return default


def issue_status_tokens(*, include_all: bool = False) -> frozenset[str]:
    """Return canonical issue-status tokens, optionally including `all`."""
    if include_all:
        return frozenset({*_CANONICAL_ISSUE_STATUSES, "all"})
    return _CANONICAL_ISSUE_STATUSES


def resolved_statuses() -> frozenset[str]:
    """Return the set of statuses that mean an issue is no longer open."""
    return _RESOLVED_STATUSES


__all__ = [
    "Confidence",
    "Status",
    "Tier",
    "canonical_issue_status",
    "issue_status_tokens",
    "resolved_statuses",
]
