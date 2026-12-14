"""Unified queue-resolution context.

A frozen ``QueueContext`` computed once per operation replaces the scattered
``plan`` / ``target_strict`` / ``policy`` threading through function chains.
Callers build one context and pass it everywhere — makes the wrong thing
impossible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from amussis.base.config import ConfigView, target_strict_for_state
from amussis.engine.plan_state import (
    PlanLoadStatus,
    resolve_plan_load_status as resolve_persisted_plan_load_status,
)
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.scan_path_option import (
    ScanPathOption,
    _ScanPathFromState,
)
from amussis.engine._work_queue.snapshot import QueueSnapshot, build_queue_snapshot


class _ScanPathUnset:
    """Sentinel type: leave scan_path resolution to the snapshot builder."""


_SCAN_PATH_UNSET = _ScanPathUnset()


class _PlanAutoLoad:
    """Sentinel type: auto-load plan from disk."""


_PLAN_AUTO_LOAD = _PlanAutoLoad()
PlanOption = dict | None | _PlanAutoLoad


@dataclass(frozen=True)
class QueueContext:
    """Immutable snapshot of resolved queue parameters.

    Built once via :func:`queue_context`, then threaded through queue
    builders and command helpers so every call site agrees on plan,
    target, and canonical queue facts.
    """

    plan: dict | None
    target_strict: float
    plan_load_status: PlanLoadStatus
    snapshot: QueueSnapshot
    snapshot_scan_path: str | None = None
    snapshot_scope: str | None = None
    snapshot_chronic: bool = False


def resolve_plan_load_status(
    *,
    plan: PlanOption = _PLAN_AUTO_LOAD,
) -> PlanLoadStatus:
    """Resolve plan loading and explicitly report degraded mode."""
    if not isinstance(plan, _PlanAutoLoad):
        return PlanLoadStatus(plan=plan, degraded=False, error_kind=None)
    return resolve_persisted_plan_load_status()


def queue_context(
    state: StateModel,
    *,
    config: ConfigView | None = None,
    plan: PlanOption = _PLAN_AUTO_LOAD,
    target_strict: float | None = None,
    scan_path: ScanPathOption | _ScanPathUnset = _SCAN_PATH_UNSET,
    scope: str | None = None,
    chronic: bool = False,
) -> QueueContext:
    """Build a :class:`QueueContext` with all parameters resolved.

    Resolution order:

    1. **plan** — explicit value wins; sentinel ``_PLAN_AUTO_LOAD`` triggers
       ``load_plan()`` (guarded by ``PLAN_LOAD_EXCEPTIONS``).
    2. **target_strict** — explicit float wins; otherwise
       ``target_strict_for_state`` resolves *config* (operator scope),
       then ``DEFAULT_TARGET_STRICT_SCORE`` (85.0). The repo-writable
       state file is never consulted for the target.
    3. **snapshot** — canonical queue phase and partitions derived from the
       resolved plan and target_strict. ``scan_path`` / ``scope`` /
       ``chronic`` pin the partition inputs the snapshot is built with, so
       callers that already know their queue options build one snapshot that
       every downstream queue view can share.
    """
    plan_load_status = resolve_plan_load_status(plan=plan)
    resolved_plan = plan_load_status.plan

    if target_strict is not None:
        resolved_target = target_strict
    else:
        resolved_target = target_strict_for_state(state, config=config)

    snapshot_kwargs: dict[str, object] = {"scope": scope, "chronic": chronic}
    if scan_path is not _SCAN_PATH_UNSET:
        snapshot_kwargs["scan_path"] = scan_path
    snapshot = build_queue_snapshot(
        state,
        plan=resolved_plan,
        target_strict=resolved_target,
        **snapshot_kwargs,
    )

    resolved_scan_path = snapshot_kwargs.get("scan_path", scan_path_of(state))
    if isinstance(resolved_scan_path, _ScanPathFromState):
        resolved_scan_path = scan_path_of(state)

    return QueueContext(
        plan=resolved_plan,
        target_strict=resolved_target,
        plan_load_status=plan_load_status,
        snapshot=snapshot,
        snapshot_scan_path=cast(str | None, resolved_scan_path),
        snapshot_scope=scope,
        snapshot_chronic=chronic,
    )


__all__ = [
    "PlanLoadStatus",
    "QueueContext",
    "queue_context",
    "resolve_plan_load_status",
]
