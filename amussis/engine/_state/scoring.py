"""State suppression accounting helpers.

Scoring recomputation lives in :mod:`amussis.engine._scoring.state_integration`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "suppression_metrics",
]

from amussis.base.coercions import coerce_number
from amussis.engine.contracts.state_types import StateModel

_SUPPRESSION_FIELDS = frozenset({"ignored", "raw_issues", "suppressed_pct", "ignore_patterns"})


def _has_suppression_fields(finding: Mapping[str, Any]) -> bool:
    """Check if a scan-history entry has any suppression-related fields."""
    return isinstance(finding, dict) and bool(_SUPPRESSION_FIELDS & finding.keys())


def _count(entry: Mapping[str, Any], key: str) -> int:
    """Read a persisted count, treating an unreadable one as absent.

    ``scan_history`` is persisted input, so a count can be a string, ``null``,
    or a container. ``int(value or 0)`` raised ``ValueError`` for ``"x"`` and
    took down ``status`` before it rendered a line; a negative count is corrupt
    too, so it clamps to 0.
    """
    return max(0, int(coerce_number(entry.get(key), default=0.0)))


def _clamped_pct(value: float) -> float:
    """Clamp a percentage to [0, 100] and round to one decimal."""
    return round(max(0.0, min(100.0, value)), 1)


def _last_suppressed_pct(finding: Mapping[str, Any]) -> float:
    """Extract the last suppressed percentage from a scan-history entry."""
    if "suppressed_pct" in finding:
        return _clamped_pct(coerce_number(finding.get("suppressed_pct"), default=0.0))
    ignored = _count(finding, "ignored")
    raw = _count(finding, "raw_issues")
    return _clamped_pct(ignored / raw * 100) if raw else 0.0


def _empty_suppression_metrics() -> dict[str, int | float]:
    return {
        "last_ignored": 0,
        "last_raw_issues": 0,
        "last_suppressed_pct": 0.0,
        "last_ignore_patterns": 0,
        "recent_scans": 0,
        "recent_ignored": 0,
        "recent_raw_issues": 0,
        "recent_suppressed_pct": 0.0,
    }


def suppression_metrics(
    state: Mapping[str, Any], *, window: int = 5
) -> dict[str, int | float]:
    """Summarize ignore suppression from recent scan history."""
    history = state.get("scan_history", [])
    if not history:
        return _empty_suppression_metrics()

    scans_with_suppression = [
        entry for entry in history if _has_suppression_fields(entry)
    ]
    if not scans_with_suppression:
        return _empty_suppression_metrics()

    recent = scans_with_suppression[-max(1, window) :]
    last = recent[-1]

    recent_ignored = sum(_count(entry, "ignored") for entry in recent)
    recent_raw = sum(_count(entry, "raw_issues") for entry in recent)
    recent_pct = _clamped_pct(recent_ignored / recent_raw * 100) if recent_raw else 0.0

    last_ignored = _count(last, "ignored")
    last_raw = _count(last, "raw_issues")

    return {
        "last_ignored": last_ignored,
        "last_raw_issues": last_raw,
        "last_suppressed_pct": _last_suppressed_pct(last),
        "last_ignore_patterns": _count(last, "ignore_patterns"),
        "recent_scans": len(recent),
        "recent_ignored": recent_ignored,
        "recent_raw_issues": recent_raw,
        "recent_suppressed_pct": recent_pct,
    }
