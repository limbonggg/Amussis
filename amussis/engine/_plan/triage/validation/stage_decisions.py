"""Decision core for the triage stage prerequisite gate.

The engine owns the *decision* — may this triage flow proceed past its
upstream stages? — and the wording that explains a refusal.  Terminal
rendering belongs to the application layer, so the core emits
:class:`DecisionMessage` values and the application renders them; stdout
stays byte-identical to the pre-move behaviour.
"""

from __future__ import annotations

from collections.abc import Callable

from amussis.engine._plan.triage.playbook import (
    TRIAGE_STAGE_PREREQUISITES,
    compute_triage_progress,
    triage_manual_stage_command,
)

from .decision_messages import DecisionMessage


def require_prerequisite(
    stages: dict,
    *,
    flow: str,
    messages: dict[str, tuple[str, str]],
    emit: Callable[[DecisionMessage], None],
) -> bool:
    """Decide whether one triage flow may proceed past its prerequisites.

    ``messages`` maps a prerequisite stage name to the
    ``(blocked_heading, command_hint)`` pair the application renders when
    that stage is missing or unconfirmed.  Every refusal is reported through
    ``emit`` in the order the lines must appear on the terminal.

    A refusal must always name the stage that actually blocks the flow.  The
    declared prerequisites in :data:`TRIAGE_STAGE_PREREQUISITES` are only the
    *immediate* ones, so a transitive gap (``strategize`` for both
    ``organize`` and ``enrich``) satisfies every loop iteration and would
    otherwise fall through to a guess.  ``compute_triage_progress`` already
    walks the full chain, so its ``current_stage`` is the honest answer and is
    what the fallback reports.
    """
    flow_stage = flow.removeprefix("complete:")
    progress = compute_triage_progress(stages)
    if flow_stage in stages or progress.current_stage == flow_stage:
        return True

    def _refuse(heading: str, hint: str | None) -> bool:
        emit(DecisionMessage(text=heading, color="red"))
        if hint:
            emit(DecisionMessage(text=hint, color="dim"))
        return False

    for prerequisite in TRIAGE_STAGE_PREREQUISITES.get(flow_stage, ()):
        stage_record = stages.get(prerequisite.stage_name)
        needs_confirmation = (
            prerequisite.require_confirmation
            and isinstance(stage_record, dict)
            and not stage_record.get("confirmed_at")
        )
        if not isinstance(stage_record, dict) or needs_confirmation:
            pair = messages.get(prerequisite.stage_name)
            if pair is None:
                return _refuse(
                    f"  Cannot {flow_stage}: {prerequisite.stage_name} stage not complete.",
                    f"  Run: {triage_manual_stage_command(prerequisite.stage_name)}",
                )
            return _refuse(*pair)

    if progress.blocked_reason:
        return _refuse(
            f"  {progress.blocked_reason}",
            f"  Run: {progress.next_command}" if progress.next_command else None,
        )

    gap = progress.current_stage
    if gap is not None:
        return _refuse(
            f"  Cannot {flow_stage}: {gap} stage not complete.",
            f"  Run: {progress.next_command}" if progress.next_command else None,
        )

    return _refuse(f"Cannot {flow_stage}: prerequisites are not satisfied.", None)


__all__ = ["require_prerequisite"]
