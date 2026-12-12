"""Queue/stage mutation helpers for triage workflow."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_mapping

from amussis.engine._plan.triage.lifecycle import (
    has_triage_in_queue,
    inject_triage_stages,
)
from amussis.engine._plan.triage.protection import (
    protected_review_issue_ids_from_meta,
)
from amussis.engine._plan.operations.lifecycle import purge_ids
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema.constants import TRIAGE_PRE_COMMIT_STAGE_NAMES

# Confirmation cascade order: every stage except ``commit``, which has no
# downstream stage to cascade into. Derived from the single vocabulary owner.
STAGE_ORDER = list(TRIAGE_PRE_COMMIT_STAGE_NAMES)


def purge_triage_stage(plan: PlanModel, stage_name: str) -> None:
    """Remove one triage stage workflow item from the plan."""
    purge_ids(plan, [f"triage::{stage_name}"])


def cascade_clear_dispositions(meta: dict[str, Any], from_stage: str) -> None:
    """Reset issue_dispositions when an earlier stage reruns.

    - observe rerun: wipe the entire disposition map (verdicts change)
    - reflect rerun: clear reflect decision/target/decision_source entries
      (observe verdicts and observe-auto skips remain)
    """
    dispositions = meta.get("issue_dispositions")
    if not dispositions:
        return
    protected_ids = protected_review_issue_ids_from_meta(meta)
    for issue_id in protected_ids:
        dispositions.pop(issue_id, None)
    if from_stage == "observe":
        meta["issue_dispositions"] = {}
    elif from_stage == "reflect":
        for entry in dispositions.values():
            if entry.get("decision_source") == "observe_auto":
                continue
            entry.pop("decision", None)
            entry.pop("target", None)
            entry.pop("decision_source", None)


def cascade_clear_later_confirmations(
    stages: Mapping[str, Mapping[str, object]],
    from_stage: str,
) -> list[str]:
    """Clear later-stage confirmations after mutating an earlier stage."""
    try:
        idx = STAGE_ORDER.index(from_stage)
    except ValueError:
        return []
    cleared: list[str] = []
    for later in STAGE_ORDER[idx + 1 :]:
        if later in stages and coerce_mapping(stages[later]).get("confirmed_at"):
            stage = cast(dict[str, Any], stages[later])
            stage.pop("confirmed_at", None)
            stage.pop("confirmed_text", None)
            cleared.append(later)
    return cleared


__all__ = [
    "STAGE_ORDER",
    "cascade_clear_dispositions",
    "cascade_clear_later_confirmations",
    "has_triage_in_queue",
    "inject_triage_stages",
    "purge_triage_stage",
]
