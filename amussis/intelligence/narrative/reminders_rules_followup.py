"""Follow-up reminder helpers for review lifecycle and reminder decay."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime as _dt

from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.engine.contracts.state_reads import work_items_of
from amussis.intelligence.narrative._constants import _REMINDER_DECAY_THRESHOLD
from amussis.intelligence.narrative.reminders_rules_primary import _feedback_base_url
from amussis.intelligence.narrative.review_staleness import (
    format_review_age,
    review_staleness,
)
from amussis.state_io import StateModel
from amussis.intelligence.narrative.types import ReminderItem


def _open_review_issues(scoped_issues: dict) -> list:
    return [
        issue
        for issue in scoped_issues.values()
        if issue.get("status") == "open" and issue.get("detector") == "review"
    ]


def _pending_review_reminders(scoped_issues: dict) -> list[ReminderItem]:
    open_review = _open_review_issues(scoped_issues)
    if not open_review:
        return []
    uninvestigated = [
        issue
        for issue in open_review
        if not coerce_mapping(issue.get("detail")).get("investigation")
    ]
    if not uninvestigated:
        return []
    return [
        {
            "type": "review_issues_pending",
            "message": (
                f"{len(uninvestigated)} review work item(s) need investigation. "
                "Run `amussis show review --status open` to see the work queue."
            ),
            "command": "amussis show review --status open",
        }
    ]


def _rereview_reminder(
    state: StateModel, command: str | None
) -> list[ReminderItem]:
    if command != "resolve" or not state.get("subjective_assessments"):
        return []
    return [
        {
            "type": "rereview_needed",
            "message": (
                "Subjective results may be stale after resolve. Re-run "
                "`amussis review --prepare` to refresh, or reset with "
                "`amussis scan --reset-subjective` before a clean rerun."
            ),
            "command": "amussis review --prepare",
        }
    ]


def _review_not_run_reminder(
    state: StateModel, strict_score: float | None
) -> list[ReminderItem]:
    if _review_cache_has_any_review(state):
        return []
    current_strict = strict_score or 0
    if not (current_strict >= 80):
        return []
    return [
        {
            "type": "review_not_run",
            "message": (
                "Mechanical checks look good! Run a subjective design review "
                "to catch issues linters miss: amussis review --prepare"
            ),
            "command": "amussis review --prepare",
        }
    ]


def _review_queue_reminders(
    state: StateModel,
    scoped_issues: dict,
    command: str | None,
    strict_score: float | None,
) -> list[ReminderItem]:
    reminders: list[ReminderItem] = []
    reminders.extend(_pending_review_reminders(scoped_issues))
    reminders.extend(_rereview_reminder(state, command))
    reminders.extend(_review_not_run_reminder(state, strict_score))
    return reminders

def _review_cache_has_any_review(state: StateModel) -> bool:
    """True when any review is on record, holistic or per-file.

    Batch/holistic imports stamp ``review_cache["holistic"]``; per-file imports
    stamp ``review_cache["files"]``. Checking only ``files`` reported a
    completed holistic review as "never run".
    """
    review_cache = state.get("review_cache")
    if not isinstance(review_cache, dict):
        return False
    return bool(review_cache.get("files")) or bool(review_cache.get("holistic"))

def _has_open_issues(state: StateModel) -> bool:
    """True when any non-suppressed open issues remain in the queue."""
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    return any(
        issue.get("status") == "open" and not issue.get("suppressed")
        for issue in issues.values()
    )


def _stale_assessment_reminder(state: StateModel) -> list[ReminderItem]:
    """Nudge when mechanical changes have staled subjective assessments."""
    if _has_open_issues(state):
        return []
    assessments = coerce_mapping(state.get("subjective_assessments"))
    stale_dims = [
        dim_key
        for dim_key, assessment in assessments.items()
        if isinstance(assessment, dict) and assessment.get("needs_review_refresh")
    ]
    if not stale_dims:
        return []
    dims_arg = ",".join(stale_dims[:10])
    return [
        {
            "type": "stale_assessments",
            "message": (
                f"{len(stale_dims)} subjective dimension"
                f"{'s' if len(stale_dims) != 1 else ''} stale after mechanical changes "
                f"— re-review with: `amussis review --prepare --dimensions {dims_arg}`"
            ),
            "command": f"amussis review --prepare --dimensions {dims_arg}",
        }
    ]


def _review_staleness_reminder(
    state: StateModel, config: ConfigView | None
) -> list[ReminderItem]:
    snapshot = review_staleness(state, config)
    now = _dt.now(UTC)
    if not snapshot.is_stale(now):
        return []
    newest_age = snapshot.newest_age(now)
    if newest_age is None:
        return []
    return [
        {
            "type": "review_stale",
            "message": (
                f"Design review is {format_review_age(newest_age)} old "
                "— run: amussis review --prepare"
            ),
            "command": "amussis review --prepare",
        }
    ]

def _feedback_reminder(
    state: StateModel,
    phase: str,
    command: str | None,
    fp_rates: dict[tuple[str, str], float],
) -> list[ReminderItem]:
    scan_count = len(state.get("scan_history", []))
    if scan_count < 2 or command != "scan":
        return []
    high_fp_dets = [
        detector for (detector, _zone), rate in fp_rates.items() if rate > 0.3
    ]
    feedback_url = _feedback_base_url()
    if high_fp_dets:
        nudge_msg = (
            f"Some detectors have high false-positive rates ({', '.join(high_fp_dets)}). "
            f"If patterns are being misclassified, file an issue at {feedback_url} "
            "with the file and expected behavior — it helps calibrate detection for everyone."
        )
    elif phase == "stagnation":
        nudge_msg = (
            "Score has plateaued — if you suspect amussis is missing patterns "
            f"or not capturing something it should, file an issue at {feedback_url} "
            "describing what you expected. Gaps in detection are a common cause of stagnation."
        )
    else:
        nudge_msg = (
            "If you notice patterns amussis doesn't detect, false positives, "
            f"or issues that seem off, file an issue at {feedback_url} — include the file "
            "and what you expected. It helps improve the tool."
        )
    return [
        {
            "type": "feedback_nudge",
            "message": nudge_msg,
            "command": None,
        }
    ]


_REMINDER_METADATA: dict[str, tuple[int, str]] = {
    "rescan_needed": (1, "high"),
    "ignore_suppression_high": (1, "high"),
    "review_issues_pending": (1, "high"),
    "rereview_needed": (1, "high"),
    "wontfix_growing": (2, "medium"),
    "wontfix_stale": (2, "medium"),
    "stagnant_nudge": (2, "medium"),
    "review_stale": (2, "medium"),
    "stale_assessments": (2, "medium"),
    "auto_fixers_available": (2, "medium"),
    "zone_classification": (2, "medium"),
    "fp_calibration": (2, "medium"),
    "badge_recommendation": (3, "low"),
    "dry_run_first": (3, "low"),
    "feedback_nudge": (3, "low"),
    "review_not_run": (3, "low"),
    "report_scores": (3, "low"),
}


def _decorate_reminder_metadata(reminders: list[ReminderItem]) -> list[ReminderItem]:
    """Attach stable priority/severity metadata and sort by priority."""
    decorated: list[ReminderItem] = []
    for reminder in reminders:
        reminder_type = str(reminder.get("type", ""))
        key = reminder_type
        if reminder_type.startswith("fp_calibration_"):
            key = "fp_calibration"
        priority, severity = _REMINDER_METADATA.get(key, (3, "low"))
        reminder.setdefault("priority", priority)
        reminder.setdefault("severity", severity)
        decorated.append(reminder)
    decorated.sort(key=lambda item: (int(item.get("priority", 3)), str(item.get("type", ""))))
    return decorated


def _report_scores_reminder(command: str | None) -> list[ReminderItem]:
    if command != "scan":
        return []
    return [
        {
            "type": "report_scores",
            "message": (
                "ALWAYS share ALL scores with the user: overall, objective, and strict, "
                "plus every dimension score (lenient + strict), including subjective dimensions. "
                "The goal is to maximize strict scores."
            ),
            "command": None,
            "no_decay": True,
        }
    ]


def _apply_decay(reminders: list[ReminderItem], reminder_history: dict) -> tuple[list[ReminderItem], dict]:
    filtered: list[ReminderItem] = []
    for reminder in reminders:
        if reminder.get("no_decay"):
            filtered.append(reminder)
            continue
        count = reminder_history.get(reminder["type"], 0)
        if count < _REMINDER_DECAY_THRESHOLD:
            filtered.append(reminder)

    updated_history = dict(reminder_history)
    for reminder in filtered:
        updated_history[reminder["type"]] = updated_history.get(reminder["type"], 0) + 1
    return filtered, updated_history


__all__ = [
    "_apply_decay",
    "_decorate_reminder_metadata",
    "_feedback_reminder",
    "_report_scores_reminder",
    "_review_queue_reminders",
    "_review_staleness_reminder",
    "_stale_assessment_reminder",
]
