"""Shared defer-tracking helpers for triage and subjective rerun fairness."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import last_scan_for_lang, scan_count_total
from amussis.engine.contracts.state_types import StateModel

logger = logging.getLogger(__name__)

DEFER_ESCALATE_AFTER_SCANS = 3
DEFER_ESCALATE_AFTER_DAYS = 7


@dataclass(frozen=True)
class DeferUpdateOptions:
    """Options for durable defer-state updates."""

    deferred_ids_field: str = "deferred_ids"
    now: str | None = None


@dataclass(frozen=True)
class DeferEscalationOptions:
    """Options for defer-state escalation checks."""

    deferred_ids_field: str = "deferred_ids"
    now: str | None = None
    min_scans: int = DEFER_ESCALATE_AFTER_SCANS
    min_days: int = DEFER_ESCALATE_AFTER_DAYS


def _coerce_non_negative_int(value: object, *, default: int = 0) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        parsed = int(cast(Any, value))
    except (TypeError, ValueError):
        logger.debug(
            "Discarding defer value %r: not coercible to int; using default %r",
            value,
            default,
        )
        return default
    if parsed < 0:
        logger.debug(
            "Discarding defer value %r: negative value %r; using default %r",
            value,
            parsed,
            default,
        )
        return default
    return parsed


def _scan_count(state: StateModel) -> int:
    return scan_count_total(state) or 0


def _normalize_timestamp(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    return value or None


def _parse_timestamp(raw: object) -> datetime | None:
    normalized = _normalize_timestamp(raw)
    if not normalized:
        if raw is not None and not (isinstance(raw, str) and not raw.strip()):
            logger.debug("Discarding timestamp value %r: not a valid timestamp", raw)
        return None
    try:
        return datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        logger.debug("Discarding timestamp value %r: not a valid timestamp", raw)
        return None


def _current_timestamp(
    state: StateModel,
    *,
    now: str | None = None,
) -> str:
    for raw in (last_scan_for_lang(state) or None, now):
        normalized = _normalize_timestamp(raw)
        if normalized:
            return normalized
    return utc_now()


def _normalized_ids(ids: set[str]) -> list[str]:
    return sorted({str(issue_id).strip() for issue_id in ids if str(issue_id).strip()})


def _deferred_ids(
    defer_state: dict[str, object],
    *,
    deferred_ids_field: str,
) -> list[str]:
    raw = defer_state.get(deferred_ids_field)
    if not isinstance(raw, list):
        return []
    return sorted(
        {
            str(issue_id).strip()
            for issue_id in raw
            if str(issue_id).strip()
        }
    )


def next_defer_state(
    defer_state: dict[str, object] | None,
    *,
    state: StateModel,
    deferred_ids: set[str],
    options: DeferUpdateOptions | None = None,
) -> dict[str, object]:
    """Return updated durable defer metadata for the current deferred ID set."""
    resolved_options = options or DeferUpdateOptions()
    previous = defer_state if isinstance(defer_state, dict) else {}
    current_ids = _normalized_ids(deferred_ids)
    previous_ids = _deferred_ids(
        previous,
        deferred_ids_field=resolved_options.deferred_ids_field,
    )
    scan_count = _scan_count(state)
    timestamp = _current_timestamp(state, now=resolved_options.now)

    updated = dict(previous)
    updated[resolved_options.deferred_ids_field] = current_ids
    updated["last_deferred_scan"] = scan_count
    updated["last_deferred_at"] = timestamp

    same_ids = bool(current_ids) and current_ids == previous_ids
    if same_ids:
        defer_count = _coerce_non_negative_int(previous.get("defer_count"), default=1)
        prior_scan = _coerce_non_negative_int(previous.get("last_deferred_scan"), default=-1)
        if prior_scan != scan_count:
            defer_count += 1
        branch_updates = {
            "defer_count": max(1, defer_count),
            "first_deferred_scan": _coerce_non_negative_int(
            previous.get("first_deferred_scan"),
            default=scan_count,
            ),
            "first_deferred_at": str(previous.get("first_deferred_at") or timestamp),
        }
    else:
        branch_updates = {
            "defer_count": 1 if current_ids else 0,
            "first_deferred_scan": scan_count,
            "first_deferred_at": timestamp,
        }
    updated.update(branch_updates)
    return updated


def _escalated_by_scans(
    defer_state: dict[str, object],
    state: StateModel,
    min_scans: int,
) -> bool:
    defer_count = _coerce_non_negative_int(defer_state.get("defer_count"), default=0)
    if defer_count >= min_scans:
        return True
    first_scan = _coerce_non_negative_int(
        defer_state.get("first_deferred_scan"),
        default=-1,
    )
    current_scan = _scan_count(state)
    return first_scan >= 0 and current_scan - first_scan + 1 >= min_scans


def _escalated_by_days(
    defer_state: dict[str, object],
    state: StateModel,
    options: DeferEscalationOptions,
    min_days: int,
) -> bool:
    first_deferred_at = _parse_timestamp(defer_state.get("first_deferred_at"))
    current_at = _parse_timestamp(
        last_scan_for_lang(state) or None
    ) or _parse_timestamp(options.now)
    if first_deferred_at is None or current_at is None:
        return False
    return (current_at - first_deferred_at).total_seconds() >= min_days * 86400


def should_escalate_defer_state(
    defer_state: dict[str, object] | None,
    *,
    state: StateModel,
    options: DeferEscalationOptions | None = None,
) -> bool:
    """Return True when defer metadata crosses configured escalation bounds."""
    if not isinstance(defer_state, dict):
        return False
    resolved_options = options or DeferEscalationOptions()

    deferred_ids = _deferred_ids(
        defer_state,
        deferred_ids_field=resolved_options.deferred_ids_field,
    )
    if not deferred_ids:
        return False

    min_scans = max(1, int(resolved_options.min_scans))
    min_days = max(1, int(resolved_options.min_days))
    if _escalated_by_scans(defer_state, state, min_scans):
        return True
    return _escalated_by_days(defer_state, state, resolved_options, min_days)


__all__ = [
    "DEFER_ESCALATE_AFTER_DAYS",
    "DEFER_ESCALATE_AFTER_SCANS",
    "DeferEscalationOptions",
    "DeferUpdateOptions",
    "should_escalate_defer_state",
    "next_defer_state",
]
