"""State-backed work queue for review work items.

Review work items live in the in-memory ``state["work_items"]`` map and serialize
as ``work_items`` on disk. This module provides:
- Listing/sorting open review work items by impact
- Storing investigation notes on review work items
- Expiring stale holistic review work items during scan
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from amussis.base.enums import Status
from amussis.base.output.issues import issue_weight
from amussis.engine.contracts.issues import (
    is_imported_confirmed_concern,
    is_review_defect_work_item,
)
from amussis.engine._work_queue.helpers import detail_dict

logger = logging.getLogger(__name__)

__all__ = [
    "impact_label",
    "list_open_review_issues",
    "update_investigation",
    "mark_stale_holistic",
]


def _state_work_items(state: dict) -> dict:
    work_items = state.get("work_items")
    if isinstance(work_items, dict):
        state["issues"] = work_items
        return work_items
    legacy_items = state.get("issues")
    if isinstance(legacy_items, dict):
        state["work_items"] = legacy_items
        return legacy_items
    empty: dict = {}
    state["work_items"] = empty
    state["issues"] = empty
    return empty


def impact_label(weight: float) -> str:
    """Convert weight to a human-readable impact label."""
    try:
        numeric = float(weight)
    except (TypeError, ValueError):
        return "+"
    if numeric >= 8:
        return "+++"
    if numeric >= 5:
        return "++"
    return "+"


def _is_open_review_issue(issue: dict) -> bool:
    """Whether *issue* is an unsuppressed, open review entry.

    Suppressed rows stay ``open`` but are permanently silenced; admitting one
    lets merge ranking keep the hidden row as primary and close the active
    duplicate. Both dry-run and persisted merge list through this predicate
    (via ``list_open_review_issues``, whose sole production caller is
    ``review --merge``).
    """
    if issue.get("status") != Status.OPEN or issue.get("suppressed"):
        return False
    return is_review_defect_work_item(issue) or is_imported_confirmed_concern(issue)


def list_open_review_issues(state: dict) -> list[dict]:
    """Return open review work items sorted by impact (highest first)."""
    issues = _state_work_items(state)
    review = [
        issue
        for issue in issues.values()
        if _is_open_review_issue(issue)
    ]

    def _sort_key(issue: dict) -> tuple[float, str]:
        weight, _impact, issue_id = issue_weight(issue)
        return (-weight, issue_id)

    review.sort(key=_sort_key)
    return review


def update_investigation(state: dict, issue_id: str, text: str) -> bool:
    """Store investigation text on a work item. Returns False if not found/not open.

    The ``False`` is a real outcome callers must be able to see: the plan-note
    path writes its note regardless, so silently returning would leave the
    investigation note unrecorded while the command still reported success.
    Log the skip at warning level; ``--quiet`` and ``--log-level error`` raise
    the threshold above it, so this is a diagnostic for a normal run, not a
    guaranteed user-facing line.
    """
    issue = _state_work_items(state).get(issue_id)
    if not issue:
        logger.warning(
            "Investigation note skipped: %s is not a known work item", issue_id
        )
        return False
    if issue.get("status") != Status.OPEN:
        logger.warning(
            "Investigation note skipped: %s is %s, not open",
            issue_id,
            issue.get("status"),
        )
        return False
    detail = detail_dict(issue)
    if not detail:
        detail = {}
        issue["detail"] = detail
    detail["investigation"] = text
    detail["investigated_at"] = datetime.now(UTC).isoformat()
    return True


def _is_holistic_candidate(issue: dict) -> bool:
    if not (
        is_review_defect_work_item(issue)
        or is_imported_confirmed_concern(issue)
    ):
        return False
    if issue.get("status") != Status.OPEN:
        return False
    return bool(detail_dict(issue).get("holistic"))


def _annotate_stale_holistic_issue(
    issue_id: str,
    issue: dict,
    now: datetime,
    max_age_days: int,
) -> bool:
    if not _is_holistic_candidate(issue):
        return False

    last_seen = issue.get("last_seen")
    if not last_seen:
        return False

    try:
        seen_dt = datetime.fromisoformat(last_seen)
    except (ValueError, TypeError) as exc:
        logger.debug(
            "Skipping holistic issue %s with invalid last_seen %r: %s",
            issue_id,
            last_seen,
            exc,
        )
        return False

    if (now - seen_dt).days > max_age_days:
        issue["note"] = "holistic review stale — re-run review to re-evaluate"
        return True
    return False


def mark_stale_holistic(state: dict, max_age_days: int = 30) -> list[str]:
    """Annotate stale holistic review issues without auto-resolving them."""
    now = datetime.now(UTC)
    expired: list[str] = []
    for issue_id, issue in _state_work_items(state).items():
        if _annotate_stale_holistic_issue(issue_id, issue, now, max_age_days):
            expired.append(issue_id)
    return expired
