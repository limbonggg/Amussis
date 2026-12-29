"""Queue selection and view transforms for ``amussis next``.

Split out of :mod:`amussis.app.commands.next.queue_flow` to keep that
orchestration module small; the flow imports these helpers back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from amussis.base.config import ConfigView
from amussis.base.enums import Status
from amussis.engine.work_queue import (
    QueueBuildOptions,
    collapse_clusters,
    filter_cluster_focus,
    queue_context,
)

from .flow_helpers import resolve_cluster_focus as _resolve_cluster_focus
from .options import NextOptions

if TYPE_CHECKING:
    from .queue_flow import QueueViewInvocation


def _plan_data_for_view(plan: dict, *, show_plan_context: bool) -> dict | None:
    if not show_plan_context:
        return None
    if plan.get("queue_order") or plan.get("overrides") or plan.get("clusters"):
        return plan
    return None


def _empty_backlog_total(inv: QueueViewInvocation) -> int | None:
    """Return the unscoped backlog total for a filtered-empty backlog view.

    Backlog surfaces skip the plan-context breakdown, so the filtered-empty
    continuation has no total to cite unless the renderer asks for one. The
    context snapshot is unscoped, so this rebuild only filters/ranks the
    already-built partition and runs solely for a filtered-empty backlog.
    """
    if inv.view.command_name != "backlog" or not inv.opts.scope:
        return None
    if inv.opts.status != Status.OPEN:
        return None
    result = inv.deps.build_work_queue_fn(
        inv.state,
        options=QueueBuildOptions(
            count=None,
            status=inv.opts.status,
            include_subjective=True,
            subjective_threshold=inv.target_strict,
            include_skipped=inv.opts.include_skipped,
            context=inv.ctx,
        ),
    )
    return len(result.get("items", []))


def _resolve_queue_items(
    *,
    state: dict,
    config: ConfigView,
    opts: NextOptions,
    plan_for_queue: dict,
    target_strict: float,
    build_work_queue_fn,
) -> tuple[object, dict, list[dict], str | None]:
    ctx = queue_context(
        state,
        target_strict=target_strict,
        config=config,
        plan=plan_for_queue,
    )
    effective_cluster = _resolve_cluster_focus(
        plan_for_queue,
        cluster_arg=opts.cluster,
        scope=opts.scope,
    )
    queue = build_work_queue_fn(
        state,
        options=QueueBuildOptions(
            count=None,
            scope=opts.scope,
            status=opts.status,
            include_subjective=True,
            subjective_threshold=target_strict,
            explain=opts.explain,
            include_skipped=opts.include_skipped,
            context=ctx,
        ),
    )
    return ctx, queue, queue.get("items", []), effective_cluster


def _should_filter_cluster_focus(
    collapse_plan_clusters: bool,
    plan_for_queue: dict,
    effective_cluster: str | None,
) -> bool:
    return bool(collapse_plan_clusters and effective_cluster and plan_for_queue)


def _should_collapse_clusters(
    collapse_plan_clusters: bool,
    plan_for_queue: dict,
    effective_cluster: str | None,
) -> bool:
    return bool(
        collapse_plan_clusters
        and plan_for_queue
        and not effective_cluster
        and not plan_for_queue.get("active_cluster")
    )


def _apply_queue_view_transforms(
    *,
    items: list[dict],
    queue: dict,
    opts: NextOptions,
    plan_for_queue: dict,
    effective_cluster: str | None,
    collapse_plan_clusters: bool,
) -> list[dict]:
    visible = items
    if _should_filter_cluster_focus(
        collapse_plan_clusters, plan_for_queue, effective_cluster
    ):
        visible = filter_cluster_focus(visible, plan_for_queue, effective_cluster)
    elif _should_collapse_clusters(
        collapse_plan_clusters, plan_for_queue, effective_cluster
    ):
        visible = collapse_clusters(visible, plan_for_queue)

    queue["total"] = len(visible)
    if opts.count:
        visible = visible[: opts.count]
        queue["shown_total"] = len(visible)
    queue["items"] = visible
    return visible


__all__ = [
    "_apply_queue_view_transforms",
    "_empty_backlog_total",
    "_plan_data_for_view",
    "_resolve_queue_items",
]
