"""Small helper functions for next command flow."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from amussis.app.commands.helpers.queue_progress import (
    get_plan_start_strict,
    plan_aware_queue_breakdown,
)
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS, UsageError
from amussis.engine._scoring.detection import merge_potentials
from amussis.engine.work_queue import cluster_exists

if TYPE_CHECKING:
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown
    from amussis.engine._work_queue.context import QueueContext

logger = logging.getLogger(__name__)


def _known_cluster(plan_data: dict[str, Any] | None, name: str) -> bool:
    """True when *name* is carried by ``plan_data["clusters"]``."""
    if not plan_data:
        return False
    return cluster_exists(plan_data, name)


def resolve_cluster_focus(
    plan_data: dict[str, Any] | None,
    *,
    cluster_arg: str | None,
    scope: str | None,
) -> str | None:
    """Resolve the cluster focus, refusing a name the plan does not carry.

    An explicit ``--cluster`` that names no cluster is bad input (exit 2), not
    "no filter": the previous behaviour rendered the whole queue under a
    fabricated drill-in header.  A persisted ``active_cluster`` the plan no
    longer carries is dropped instead — it is stale state, not user input, and
    the focus line is guarded separately.
    """
    if cluster_arg:
        if not _known_cluster(plan_data, cluster_arg):
            raise UsageError(f"Cluster {cluster_arg!r} does not exist.")
        return cluster_arg
    if plan_data and not scope:
        active_cluster = plan_data.get("active_cluster")
        if active_cluster and _known_cluster(plan_data, active_cluster):
            return active_cluster
    return None


def plan_queue_context(
    *,
    state: dict[str, Any],
    plan_data: dict[str, Any] | None,
    context: QueueContext | None = None,
    focus: str | None = None,
) -> tuple[float | None, QueueBreakdown | None]:
    """Plan-start score and breakdown for the already-resolved cluster focus.

    ``focus`` is *resolved*: ``None`` is the selection itself (``--scope``),
    not "unknown", so the breakdown never falls back to the plan's persisted
    ``active_cluster``.
    """
    effective_plan = context.plan if context is not None else plan_data
    plan_start_strict = get_plan_start_strict(effective_plan)
    try:
        breakdown = plan_aware_queue_breakdown(
            state, plan_data, context=context, focus=focus, focus_resolved=True
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.debug("Unable to build plan-aware queue breakdown.", exc_info=exc)
        breakdown = None
    return plan_start_strict, breakdown


def merge_potentials_safe(
    raw_potentials: dict[str, Any] | None,
) -> dict[str, Any] | None:
    try:
        return merge_potentials(raw_potentials) or None
    except (ImportError, TypeError, ValueError):
        return raw_potentials or None


__all__ = ["merge_potentials_safe", "plan_queue_context", "resolve_cluster_focus"]
