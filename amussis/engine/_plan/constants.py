"""Shared constants and helpers for plan internals."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from amussis.engine.contracts.issues import (
    SYNTHETIC_PREFIXES,
    is_synthetic_id,
)

AUTO_PREFIX = "auto/"

SUBJECTIVE_PREFIX = "subjective::"

TRIAGE_PREFIX = "triage::"
# The ordered triage stage vocabulary. This tuple is the single owner: every
# other module derives its stage-ordered data (labels, queue order, gate
# subsets) from these names instead of restating them.
TRIAGE_STAGE_NAMES: tuple[str, ...] = (
    "strategize",
    "observe",
    "reflect",
    "organize",
    "enrich",
    "sense-check",
    "commit",
)

# Every stage except ``commit``: the stages an operator records or is
# prompted for before the final ``--complete`` seam. Derived, never restated.
TRIAGE_PRE_COMMIT_STAGE_NAMES: tuple[str, ...] = tuple(
    name for name in TRIAGE_STAGE_NAMES if name != "commit"
)
TRIAGE_STAGE_IDS = tuple(f"{TRIAGE_PREFIX}{name}" for name in TRIAGE_STAGE_NAMES)
TRIAGE_STAGE_SPECS = tuple(
    (name, f"{TRIAGE_PREFIX}{name}") for name in TRIAGE_STAGE_NAMES
)
TRIAGE_STAGE_ORDER = {
    stage_name: index for index, (stage_name, _stage_id) in enumerate(TRIAGE_STAGE_SPECS)
}
TRIAGE_IDS = set(TRIAGE_STAGE_IDS)
_TRIAGE_STAGE_NAMES = set(TRIAGE_STAGE_NAMES)
WORKFLOW_CREATE_PLAN_ID = "workflow::create-plan"
WORKFLOW_SCORE_CHECKPOINT_ID = "workflow::score-checkpoint"
WORKFLOW_IMPORT_SCORES_ID = "workflow::import-scores"
WORKFLOW_COMMUNICATE_SCORE_ID = "workflow::communicate-score"
WORKFLOW_DEFERRED_DISPOSITION_ID = "workflow::deferred-disposition"
WORKFLOW_RUN_SCAN_ID = "workflow::run-scan"
WORKFLOW_PREFIX = "workflow::"
WORKFLOW_IDS = {
    WORKFLOW_IMPORT_SCORES_ID,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
}
WORKFLOW_PRIORITY_ORDER = (
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_IMPORT_SCORES_ID,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    WORKFLOW_CREATE_PLAN_ID,
)
PRE_REVIEW_WORKFLOW_IDS = frozenset(
    {
        WORKFLOW_DEFERRED_DISPOSITION_ID,
        WORKFLOW_RUN_SCAN_ID,
        WORKFLOW_IMPORT_SCORES_ID,
    }
)
STRATEGY_PREFIX = "strategy::"


def is_workflow_id(issue_id: str) -> bool:
    """Return True when a raw plan ID is a workflow synthetic."""
    return issue_id.startswith(WORKFLOW_PREFIX)


def is_triage_id(issue_id: str) -> bool:
    """Return True when a raw plan ID is a triage synthetic."""
    return issue_id.startswith(TRIAGE_PREFIX)


@dataclass
class QueueSyncResult:
    """Unified result for all queue sync operations."""

    injected: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    resurfaced: list[str] = field(default_factory=list)
    auto_resolved: list[str] = field(default_factory=list)
    deferred: bool = False

    @property
    def changes(self) -> int:
        return (
            len(self.injected)
            + len(self.pruned)
            + len(self.resurfaced)
            + len(self.auto_resolved)
        )


def _resolve_triage_stages(meta_or_stages: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract the triage stages dict from meta or a raw stages dict.

    The stored stage map is the only view: a stage that never ran must not
    read as confirmed. An earlier version of this function backfilled a
    phantom ``strategize`` record (``confirmed_at: "legacy"``) for runs that
    predated the stage, and every consumer of the view inherited the lie —
    the dashboard reported strategize confirmed, the queue stopped injecting
    ``triage::strategize``, and ``--complete`` accepted a plan whose first
    stage never ran. There is no schema discriminator for "predates
    strategize" (``epic_triage_meta.version`` is a per-cycle counter, not a
    schema version), so the honest view is the stored one: a legacy plan
    simply shows strategize as the next stage and the user runs it.
    """
    if not isinstance(meta_or_stages, dict):
        return {}
    if "triage_stages" in meta_or_stages:
        raw = meta_or_stages.get("triage_stages")
        return raw if isinstance(raw, dict) else {}
    candidate_names = {str(name) for name in meta_or_stages.keys()}
    if candidate_names and candidate_names.issubset(_TRIAGE_STAGE_NAMES):
        return meta_or_stages
    return {}


def confirmed_triage_stage_names(meta_or_stages: Mapping[str, Any] | None) -> set[str]:
    """Return triage stage names with an explicit ``confirmed_at`` marker."""
    return {
        str(name)
        for name, payload in _resolve_triage_stages(meta_or_stages).items()
        if isinstance(payload, dict) and payload.get("confirmed_at")
    }


def recorded_unconfirmed_triage_stage_names(meta_or_stages: Mapping[str, Any] | None) -> set[str]:
    """Return recorded triage stage names that still need confirmation."""
    return {
        str(name)
        for name, payload in _resolve_triage_stages(meta_or_stages).items()
        if isinstance(payload, dict) and payload and not payload.get("confirmed_at")
    }


def normalize_queue_workflow_and_triage_prefix(queue_order: list[str]) -> None:
    """Keep workflow items ahead of triage, then preserve the rest as-is."""
    seen: set[str] = set()
    normalized: list[str] = []

    for issue_id in WORKFLOW_PRIORITY_ORDER:
        if issue_id in queue_order and issue_id not in seen:
            normalized.append(issue_id)
            seen.add(issue_id)

    for issue_id in queue_order:
        if issue_id.startswith(WORKFLOW_PREFIX) and issue_id not in seen:
            normalized.append(issue_id)
            seen.add(issue_id)

    for issue_id in TRIAGE_STAGE_IDS:
        if issue_id in queue_order and issue_id not in seen:
            normalized.append(issue_id)
            seen.add(issue_id)

    for issue_id in queue_order:
        if issue_id in seen:
            continue
        normalized.append(issue_id)
        seen.add(issue_id)

    queue_order[:] = normalized


__all__ = [
    "AUTO_PREFIX",
    "QueueSyncResult",
    "normalize_queue_workflow_and_triage_prefix",
    "confirmed_triage_stage_names",
    "is_synthetic_id",
    "is_triage_id",
    "is_workflow_id",
    "PRE_REVIEW_WORKFLOW_IDS",
    "recorded_unconfirmed_triage_stage_names",
    "STRATEGY_PREFIX",
    "SUBJECTIVE_PREFIX",
    "SYNTHETIC_PREFIXES",
    "TRIAGE_IDS",
    "TRIAGE_PREFIX",
    "TRIAGE_STAGE_ORDER",
    "TRIAGE_STAGE_IDS",
    "TRIAGE_STAGE_NAMES",
    "TRIAGE_PRE_COMMIT_STAGE_NAMES",
    "TRIAGE_STAGE_SPECS",
    "WORKFLOW_COMMUNICATE_SCORE_ID",
    "WORKFLOW_DEFERRED_DISPOSITION_ID",
    "WORKFLOW_IDS",
    "WORKFLOW_CREATE_PLAN_ID",
    "WORKFLOW_PRIORITY_ORDER",
    "WORKFLOW_IMPORT_SCORES_ID",
    "WORKFLOW_PREFIX",
    "WORKFLOW_RUN_SCAN_ID",
    "WORKFLOW_SCORE_CHECKPOINT_ID",
]
