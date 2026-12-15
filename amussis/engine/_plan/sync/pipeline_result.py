"""Mutation result values for boundary-triggered reconciliation."""

from __future__ import annotations

from dataclasses import dataclass, field

from amussis.engine._plan.schema.constants import QueueSyncResult


@dataclass
class ReconcileResult:
    """Mutation summary for one boundary-triggered reconcile pass."""

    subjective: QueueSyncResult | None = None
    auto_cluster_changes: int = 0
    communicate_score: QueueSyncResult | None = None
    create_plan: QueueSyncResult | None = None
    triage: QueueSyncResult | None = None
    lifecycle_phase: str = ""
    lifecycle_phase_changed: bool = False
    queue_entries_pruned: list[str] | None = None
    phase_cleanup_pruned: list[str] | None = None
    checkpoint_plan_start: dict | None = None
    checkpoint_prev_start: dict | None = None
    protected_triage_flipped: list[str] = field(default_factory=list)

    @property
    def dirty(self) -> bool:
        return any(
            (
                self.subjective is not None and bool(self.subjective.changes),
                self.auto_cluster_changes > 0,
                self.communicate_score is not None and bool(self.communicate_score.changes),
                self.create_plan is not None and bool(self.create_plan.changes),
                self.triage is not None
                and bool(
                    self.triage.changes or getattr(self.triage, "deferred", False)
                ),
                self.lifecycle_phase_changed,
                bool(self.queue_entries_pruned) or bool(self.phase_cleanup_pruned),
                bool(self.protected_triage_flipped),
            )
        )

    @property
    def workflow_injected_ids(self) -> list[str]:
        injected: list[str] = []
        for result in (self.communicate_score, self.create_plan):
            if result is None:
                continue
            injected.extend(list(result.injected))
        return injected
