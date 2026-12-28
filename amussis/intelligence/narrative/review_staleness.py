"""Shared review-staleness selection for reminders and status output.

One selector answers "how old is the design review?" for every surface that
asks. Two surfaces read the same ``review_cache`` but must not disagree about
which entry is old, so the timestamp set, the threshold, and the age formatting
live here rather than being re-derived per caller.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, timedelta
from datetime import datetime as _dt

from amussis.base.config import ConfigView
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

DEFAULT_REVIEW_MAX_AGE_DAYS = 30


@dataclass(frozen=True)
class ReviewStaleness:
    """Age of the review evidence on record, relative to one threshold.

    ``newest`` is the most recent review timestamp and ``oldest`` the least
    recent; both are ``None`` when no parseable timestamp exists.
    """

    threshold_days: int
    newest: _dt | None
    oldest: _dt | None

    @property
    def has_review(self) -> bool:
        return self.newest is not None

    def newest_age(self, now: _dt) -> timedelta | None:
        return None if self.newest is None else now - self.newest

    def oldest_age(self, now: _dt) -> timedelta | None:
        return None if self.oldest is None else now - self.oldest

    def is_stale(self, now: _dt) -> bool:
        """True when the newest review is older than the threshold.

        Freshness follows the newest review on purpose: a stale per-file entry
        must not keep nagging after a fresh holistic review, and a fresh
        partial review is still review activity.
        """
        if self.threshold_days <= 0 or self.newest is None:
            return False
        return now - self.newest > timedelta(days=self.threshold_days)


def resolve_threshold_days(config: ConfigView | None) -> int:
    """Return the configured staleness threshold, defaulting to 30 days.

    ``0`` means "never stale"; anything that is not an int (a string from a
    hand-edited config, a bool, ``None``) falls back to the documented default
    instead of raising on comparison.
    """
    raw = config.get("review_max_age_days") if isinstance(config, Mapping) else None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return DEFAULT_REVIEW_MAX_AGE_DAYS


def parse_review_timestamp(value: object) -> _dt | None:
    """Parse one ISO review timestamp; naive values are treated as UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = _dt.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _raw_review_timestamps(review_cache: object) -> list[object]:
    if not isinstance(review_cache, dict):
        return []
    raw: list[object] = []
    holistic = review_cache.get("holistic")
    if isinstance(holistic, dict):
        raw.append(holistic.get("reviewed_at"))
    files = review_cache.get("files")
    if isinstance(files, dict):
        raw.extend(
            entry.get("reviewed_at")
            for entry in files.values()
            if isinstance(entry, dict)
        )
    return raw


def _parse_review_timestamps(raw: list[object]) -> tuple[list[_dt], int]:
    timestamps: list[_dt] = []
    invalid = 0
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            continue
        parsed = parse_review_timestamp(value)
        if parsed is None:
            invalid += 1
            continue
        timestamps.append(parsed)
    return timestamps, invalid


def review_timestamps(review_cache: object) -> list[_dt]:
    """Return every parseable review timestamp on record.

    Both review paths stamp the cache: holistic and batch imports write
    ``review_cache["holistic"]["reviewed_at"]``, per-file imports write one
    ``review_cache["files"][path]["reviewed_at"]`` per reviewed file. A
    malformed entry is skipped individually and logged once, so one bad value
    cannot hide the rest of the evidence.
    """
    timestamps, invalid = _parse_review_timestamps(
        _raw_review_timestamps(review_cache)
    )
    if invalid:
        log_best_effort_failure(
            logger,
            f"parse {invalid} review timestamp(s)",
            ValueError("review timestamp is not ISO-8601"),
        )
    return timestamps


def review_staleness(state: object, config: ConfigView | None) -> ReviewStaleness:
    """Build the shared staleness view of one state payload."""
    review_cache = state.get("review_cache") if isinstance(state, dict) else None
    timestamps = review_timestamps(review_cache)
    return ReviewStaleness(
        threshold_days=resolve_threshold_days(config),
        newest=max(timestamps) if timestamps else None,
        oldest=min(timestamps) if timestamps else None,
    )


def format_review_age(elapsed: timedelta) -> str:
    """Render an exact elapsed duration as days/hours, never truncated to days."""
    total_hours = max(0, int(elapsed.total_seconds() // 3600))
    days, hours = divmod(total_hours, 24)
    if days and hours:
        return f"{days} days {hours} hours"
    if days:
        return f"{days} days"
    return f"{hours} hours"


def describe_review_staleness(snapshot: ReviewStaleness, now: _dt) -> str | None:
    """Return the one-line status label, or ``None`` when there is nothing to say.

    The label names the review it measured, and reports the oldest entry too
    when it differs from the newest: a fresh review alongside old per-file
    entries is exactly the case where one number would mislead.
    """
    if not snapshot.has_review:
        return None
    newest_age = snapshot.newest_age(now)
    if newest_age is None:
        return None
    oldest_age = snapshot.oldest_age(now)
    label = f"newest review is {format_review_age(newest_age)} old"
    if oldest_age is not None and oldest_age - newest_age > timedelta(hours=1):
        label += f", oldest is {format_review_age(oldest_age)} old"
    return f"{label} (threshold {snapshot.threshold_days} days)"


__all__ = [
    "DEFAULT_REVIEW_MAX_AGE_DAYS",
    "ReviewStaleness",
    "describe_review_staleness",
    "format_review_age",
    "parse_review_timestamp",
    "resolve_threshold_days",
    "review_staleness",
    "review_timestamps",
]
