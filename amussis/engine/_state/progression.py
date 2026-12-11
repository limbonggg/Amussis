"""Progression log — append-only lifecycle event log for CEO agent narrative.

Records boundary events (marker flips, phase transitions, scan completions)
to ``.amussis/progression.jsonl``.  Each line is a self-contained JSON
object with a discriminated ``event_type`` + ``payload``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from amussis.engine._state.progression_events import (
    PROGRESSION_VERSION,
    _queue_summary,
    build_command_attempt_event,
    build_entered_planning_event,
    build_execution_drain_event,
    build_plan_checkpoint_event,
    build_postflight_scan_event,
    build_review_complete_event,
    build_scan_complete_event,
    build_scan_preflight_event,
    build_triage_complete_event,
    extract_review_payload_detail,
)
from amussis.engine._state.progression_io import (
    append_progression_event,
    execution_log_ids_since,
    last_plan_checkpoint_timestamp,
    load_progression,
    progression_path,
    record_command_attempt,
)

if TYPE_CHECKING:
    from amussis.engine.plan_state import PlanModel

logger = logging.getLogger(__name__)

_PLANNING_PHASES = frozenset({
    "plan",
})


def maybe_append_entered_planning(
    state: dict[str, Any] | None,
    plan: dict[str, Any] | None,
    *,
    source_command: str,
    trigger_action: str,
    issue_ids: list[str] | None,
    phase_before: str | None,
) -> None:
    """Append ``entered_planning_mode`` if the phase just changed to a planning phase."""
    from amussis.engine._plan.refresh_lifecycle import current_lifecycle_phase

    if not isinstance(plan, dict):
        return
    phase_after = current_lifecycle_phase(cast("PlanModel", plan))
    if phase_after in _PLANNING_PHASES and phase_after != phase_before:
        try:
            append_progression_event(
                build_entered_planning_event(
                    state,
                    trigger_action=trigger_action,
                    issue_ids=issue_ids,
                    phase_before=phase_before,
                    phase_after=phase_after,
                    source_command=source_command,
                )
            )
        except Exception:
            logger.warning("Failed to append entered_planning_mode event", exc_info=True)


def maybe_append_execution_drain(
    state: dict[str, Any],
    plan: dict[str, Any] | None,
    *,
    trigger_action: str,
    issue_ids: list[str],
    cluster_name: str | None = None,
    phase_before: str | None,
    source_command: str = "resolve",
) -> None:
    """Append ``execution_drain`` if the lifecycle phase changed."""
    from amussis.engine._plan.refresh_lifecycle import current_lifecycle_phase

    if not isinstance(plan, dict):
        return
    phase_after = current_lifecycle_phase(cast("PlanModel", plan))
    if phase_after != phase_before:
        try:
            append_progression_event(
                build_execution_drain_event(
                    state,
                    trigger_action=trigger_action,
                    issue_ids=issue_ids,
                    cluster_name=cluster_name,
                    phase_before=phase_before,
                    phase_after=phase_after,
                    source_command=source_command,
                )
            )
        except Exception:
            logger.warning("Failed to append execution_drain event", exc_info=True)


__all__ = [
    "PROGRESSION_VERSION",
    "append_progression_event",
    "build_command_attempt_event",
    "build_entered_planning_event",
    "build_execution_drain_event",
    "build_plan_checkpoint_event",
    "build_postflight_scan_event",
    "build_review_complete_event",
    "build_scan_complete_event",
    "build_scan_preflight_event",
    "build_triage_complete_event",
    "last_plan_checkpoint_timestamp",
    "load_progression",
    "maybe_append_entered_planning",
    "maybe_append_execution_drain",
    "progression_path",
    "record_command_attempt",
    "_queue_summary",
    "execution_log_ids_since",
    "extract_review_payload_detail",
]
