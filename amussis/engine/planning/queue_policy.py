"""Queue-policy helpers shared by planning render/select modules."""

from __future__ import annotations

from dataclasses import replace

from amussis.base.config import target_strict_for_state
from amussis.engine._state.schema import StateModel
from amussis.engine._work_queue.context import queue_context
from amussis.engine._work_queue.core import (
    QueueBuildOptions,
    QueueVisibility,
    WorkQueueResult,
    _build_work_queue_with_visibility,
    build_work_queue,
)


def _subjective_threshold(state: StateModel) -> float:
    """Resolve the subjective-pass threshold for *state*.

    Reads the derived ``subjective_integrity.target_score`` (kept in sync by
    scan); never the removed ``state["config"]`` shadow channel.
    """
    return target_strict_for_state(state)


def _queue_plan_from_options(options: QueueBuildOptions) -> dict | None:
    if options.context is not None:
        return options.context.plan
    return options.plan


def build_open_plan_queue(
    state: StateModel,
    *,
    options: QueueBuildOptions | None = None,
) -> WorkQueueResult:
    """Build one open-status queue with consistent planning policy defaults."""
    opts = replace(options) if options is not None else QueueBuildOptions(count=None)
    if options is None:
        opts = replace(opts, status="open", include_subjective=True)
    elif opts.status == QueueBuildOptions().status:
        opts = replace(opts, status="open")
    if opts.subjective_threshold == QueueBuildOptions().subjective_threshold:
        opts = replace(opts, subjective_threshold=_subjective_threshold(state))
    return build_work_queue(
        state,
        options=opts,
    )


def build_execution_queue(
    state: StateModel,
    *,
    options: QueueBuildOptions | None = None,
) -> WorkQueueResult:
    """Build the execution queue that follows the living plan when present."""
    options = options or QueueBuildOptions()
    resolved_threshold = (
        options.subjective_threshold
        if options.subjective_threshold != 100.0
        else _subjective_threshold(state)
    )
    ctx = options.context or queue_context(
        state,
        plan=_queue_plan_from_options(options),
        target_strict=resolved_threshold,
        scan_path=options.scan_path,
        scope=options.scope,
        chronic=options.chronic,
    )
    return _build_work_queue_with_visibility(
        state,
        options=replace(options, context=ctx, subjective_threshold=resolved_threshold),
        visibility=QueueVisibility.EXECUTION,
    )


def build_backlog_queue(
    state: StateModel,
    *,
    options: QueueBuildOptions | None = None,
) -> WorkQueueResult:
    """Build the broader backlog, excluding work already tracked in the plan."""
    options = options or QueueBuildOptions()
    resolved_threshold = (
        options.subjective_threshold
        if options.subjective_threshold != 100.0
        else _subjective_threshold(state)
    )
    ctx = options.context or queue_context(
        state,
        plan=_queue_plan_from_options(options),
        target_strict=resolved_threshold,
        scan_path=options.scan_path,
        scope=options.scope,
        chronic=options.chronic,
    )
    resolved_threshold = (
        options.subjective_threshold
        if options.subjective_threshold != 100.0
        else ctx.target_strict
    )
    return _build_work_queue_with_visibility(
        state,
        options=replace(options, context=ctx, subjective_threshold=resolved_threshold),
        visibility=QueueVisibility.BACKLOG,
    )


__all__ = [
    "build_backlog_queue",
    "build_execution_queue",
    "build_open_plan_queue",
]
