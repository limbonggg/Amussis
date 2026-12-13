"""Queue input resolution and non-open item gathering."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine._work_queue.helpers import ALL_STATUSES, scope_matches
from amussis.engine._work_queue.models import QueueBuildOptions
from amussis.engine.scan_path_option import _ScanPathFromState
from amussis.engine._work_queue.synthetic import build_subjective_items
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.state_reads import scan_path_of, work_items_of
from amussis.engine.contracts.state_types import StateModel


def resolve_queue_inputs(
    opts: QueueBuildOptions,
    state: StateModel,
) -> tuple[dict | None, str | None, str, float]:
    """Resolve plan, scan path, status, and subjective threshold."""
    ctx = opts.context
    plan = ctx.plan if ctx is not None else opts.plan

    scan_path: str | None = (
        scan_path_of(state)
        if isinstance(opts.scan_path, _ScanPathFromState)
        else opts.scan_path
    )

    status = opts.status
    if status not in ALL_STATUSES:
        raise ValueError(f"Unsupported status filter: {status}")

    threshold_value = (
        ctx.target_strict if ctx is not None else opts.subjective_threshold
    )
    try:
        threshold = float(threshold_value) if threshold_value is not None else 100.0
    except (TypeError, ValueError):
        threshold = 100.0
    threshold = max(0.0, min(100.0, threshold))
    return plan, scan_path, status, threshold


def gather_subjective_items(
    state: StateModel,
    opts: QueueBuildOptions,
    threshold: float,
) -> list[WorkQueueItem]:
    """Build subjective dimension candidates for non-open issue list views."""
    if not opts.include_subjective:
        return []
    if opts.status not in {Status.OPEN, "all"}:
        return []
    if opts.chronic:
        return []

    candidates = build_subjective_items(
        state,
        (work_items_of(state) or coerce_mapping(state.get("issues"))),
        threshold=threshold,
        plan=opts.context.plan if opts.context is not None else opts.plan,
    )
    return [item for item in candidates if scope_matches(item, opts.scope)]


__all__ = ["gather_subjective_items", "resolve_queue_inputs"]
