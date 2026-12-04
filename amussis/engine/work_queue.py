"""Public work-queue API facade.

Work-queue internals live in ``amussis.engine._work_queue``. This module
exposes a stable surface for app/intelligence callers.
"""

from __future__ import annotations

from amussis.engine._work_queue.context import QueueContext, queue_context
from amussis.engine._work_queue.core import (
    ATTEST_EXAMPLE,
    QueueBuildOptions,
    WorkQueueResult,
    build_work_queue,
)
from amussis.engine._work_queue.issues import (
    list_open_review_issues,
    mark_stale_holistic,
    update_investigation,
)
from amussis.engine._work_queue.plan_order import (
    cluster_exists,
    collapse_clusters,
    filter_cluster_focus,
)
from amussis.engine._work_queue.ranking import group_queue_items
from amussis.engine._work_queue.synthetic_workflow import (
    build_deferred_disposition_item,
)

__all__ = [
    "ATTEST_EXAMPLE",
    "QueueBuildOptions",
    "QueueContext",
    "WorkQueueResult",
    "build_deferred_disposition_item",
    "build_work_queue",
    "cluster_exists",
    "collapse_clusters",
    "filter_cluster_focus",
    "group_queue_items",
    "list_open_review_issues",
    "mark_stale_holistic",
    "queue_context",
    "update_investigation",
]
