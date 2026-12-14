"""Queue-policy helpers shared by planning render/select modules."""

from __future__ import annotations

from dataclasses import replace

from amussis.base.config import target_strict_for_state
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._work_queue.context import queue_context
from amussis.engine._work_queue.core import (
    QueueBuildOptions,
    QueueVisibility,
    WorkQueueResult,
    build_work_queue,
    build_work_queue_with_visibility,
)


def _subjective_threshold(state: StateModel) -> float:
    """Resolve the subjective-pass threshold when no caller target is given.

    Operator-scoped only: with no explicit threshold and no context, the
    documented default applies. The repo-writable state's persisted
    ``subjective_integrity.target_score`` never sets the gate; callers
    carrying an operator-configured target pass it via
    ``QueueBuildOptions.subjective_threshold`` or a ``QueueContext``.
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
    if opts.subjective_threshold is None:
        opts = replace(
            opts,
            subjective_threshold=(
                opts.context.target_strict
                if opts.context is not None
                else _subjective_threshold(state)
            ),
        )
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
        if options.subjective_threshold is not None
        else options.context.target_strict
        if options.context is not None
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
    return build_work_queue_with_visibility(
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
        if options.subjective_threshold is not None
        else options.context.target_strict
        if options.context is not None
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
        if options.subjective_threshold is not None
        else ctx.target_strict
    )
    return build_work_queue_with_visibility(
        state,
        options=replace(options, context=ctx, subjective_threshold=resolved_threshold),
        visibility=QueueVisibility.BACKLOG,
    )


__all__ = [
    "build_backlog_queue",
    "build_execution_queue",
    "build_open_plan_queue",
]
