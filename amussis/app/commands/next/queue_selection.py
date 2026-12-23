"""Queue selection and view transforms for ``amussis next``.

Split out of :mod:`amussis.app.commands.next.queue_flow` to keep that
orchestration module small; the flow imports these helpers back.
"""

from __future__ import annotations

from amussis.base.config import ConfigView
from amussis.engine.work_queue import (
    QueueBuildOptions,
    collapse_clusters,
    filter_cluster_focus,
    queue_context,
)

from .flow_helpers import resolve_cluster_focus as _resolve_cluster_focus
from .options import NextOptions


def _plan_data_for_view(plan: dict, *, show_plan_context: bool) -> dict | None:
    if not show_plan_context:
        return None
    if plan.get("queue_order") or plan.get("overrides") or plan.get("clusters"):
        return plan
    return None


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
    if collapse_plan_clusters and effective_cluster and plan_for_queue:
        visible = filter_cluster_focus(visible, plan_for_queue, effective_cluster)
    elif (
        collapse_plan_clusters
        and plan_for_queue
        and not effective_cluster
        and not plan_for_queue.get("active_cluster")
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
    "_plan_data_for_view",
    "_resolve_queue_items",
]
