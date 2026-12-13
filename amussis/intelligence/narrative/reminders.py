"""Contextual reminders with decay."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.intelligence.narrative.action_models import ActionItem
from amussis.intelligence.narrative.reminders_rules_followup import (
    _apply_decay,
    _decorate_reminder_metadata,
    _feedback_reminder,
    _report_scores_reminder,
    _review_queue_reminders,
    _review_staleness_reminder,
    _stale_assessment_reminder,
)
from amussis.intelligence.narrative.reminders_rules_primary import (
    _auto_fixer_reminder,
    _badge_reminder,
    _compute_fp_rates,
    _dry_run_reminder,
    _fp_calibration_reminders,
    _ignore_suppression_reminder,
    _rescan_needed_reminder,
    _stagnation_reminders,
    _wontfix_debt_reminders,
    _zone_classification_reminder,
)
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.state_ops import path_scoped_issues
from amussis.state_io import StateModel, work_items_of
from amussis.state_scoring import score_snapshot
from amussis.intelligence.narrative.types import (
    BadgeStatus,
    DebtAnalysis,
    DimensionAnalysis,
    ReminderItem,
)


def compute_reminders(
    state: StateModel,
    phase: str,
    debt: DebtAnalysis,
    actions: list[ActionItem],
    dimensions: DimensionAnalysis,
    badge: BadgeStatus,
    command: str | None,
    config: ConfigView | None = None,
) -> tuple[list[ReminderItem], dict]:
    """Compute context-specific reminders, suppressing those shown too many times."""

    strict_score = score_snapshot(state).strict
    reminder_history = coerce_mapping(state.get("reminder_history"))
    scoped_issues = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))), scan_path_of(state)
    )
    reminders: list[ReminderItem] = []
    fp_rates = _compute_fp_rates(scoped_issues)

    reminders.extend(_report_scores_reminder(command))
    reminders.extend(_auto_fixer_reminder(actions))
    reminders.extend(_rescan_needed_reminder(command))
    reminders.extend(_badge_reminder(strict_score, badge))
    reminders.extend(_wontfix_debt_reminders(state, debt, command))
    reminders.extend(_ignore_suppression_reminder(state))
    reminders.extend(_stagnation_reminders(dimensions))
    reminders.extend(_dry_run_reminder(actions))
    reminders.extend(_zone_classification_reminder(state))
    reminders.extend(_fp_calibration_reminders(fp_rates))
    reminders.extend(
        _review_queue_reminders(state, scoped_issues, command, strict_score)
    )
    reminders.extend(_stale_assessment_reminder(state))
    reminders.extend(_review_staleness_reminder(state, config))
    reminders.extend(_feedback_reminder(state, phase, command, fp_rates))

    reminders = _decorate_reminder_metadata(reminders)
    return _apply_decay(reminders, reminder_history)


__all__ = ["compute_reminders"]
