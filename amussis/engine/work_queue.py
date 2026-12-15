"""Public work-queue API facade.

Work-queue internals live in ``amussis.engine._work_queue``. This module
exposes a stable surface for app/intelligence callers.
"""

from __future__ import annotations

from amussis.engine._work_queue.context import (
    QueueContext,
    queue_context,
    resolve_plan_load_status,
)
from amussis.engine._work_queue.core import (
    ATTEST_EXAMPLE,
    QueueBuildOptions,
    WorkQueueResult,
    build_work_queue,
    build_work_queue_with_visibility,
)
from amussis.engine._work_queue.helpers import (
    fixer_matches_issue,
    is_auto_fix_item,
    is_subjective_queue_item,
    scope_matches,
    workflow_stage_name,
)
from amussis.engine._work_queue.issues import (
    list_open_review_issues,
    mark_stale_holistic,
    update_investigation,
)
from amussis.engine._work_queue.models import QueueVisibility
from amussis.engine._work_queue.plan_order import (
    cluster_exists,
    collapse_clusters,
    filter_cluster_focus,
)
from amussis.engine._work_queue.policy import cluster_dependency_warnings, explain_queue
from amussis.engine._work_queue.plan_policy import (
    build_backlog_queue,
    build_execution_queue,
    build_open_plan_queue,
)
from amussis.engine._work_queue.ranking import build_issue_items, group_queue_items
from amussis.engine._work_queue.review_scope import (
    normalize_dimension_key,
    review_blockers,
    scored_dimensions,
)
from amussis.engine._work_queue.snapshot import QueueSnapshot, build_queue_snapshot
from amussis.engine._work_queue.snapshot_partitions import (
    has_executable_objective_work,
    queue_boundary_ready,
    served_queued_items,
)
from amussis.engine._work_queue.synthetic import build_subjective_items
from amussis.engine._work_queue.synthetic_workflow import (
    build_deferred_disposition_item,
)
from amussis.engine._work_queue.temporal import item_temporal, temporal_label
from amussis.engine._work_queue.types import (
    ItemTemporal,
    SerializedClusterMember,
    SerializedQueueItem,
    WorkQueueItem,
)

__all__ = [
    "build_backlog_queue",
    "build_execution_queue",
    "build_open_plan_queue",
    "ATTEST_EXAMPLE",
    "QueueBuildOptions",
    "QueueContext",
    "QueueSnapshot",
    "QueueVisibility",
    "ItemTemporal",
    "SerializedClusterMember",
    "SerializedQueueItem",
    "WorkQueueItem",
    "WorkQueueResult",
    "build_deferred_disposition_item",
    "build_issue_items",
    "build_queue_snapshot",
    "build_subjective_items",
    "build_work_queue",
    "build_work_queue_with_visibility",
    "cluster_exists",
    "collapse_clusters",
    "cluster_dependency_warnings",
    "explain_queue",
    "filter_cluster_focus",
    "fixer_matches_issue",
    "group_queue_items",
    "has_executable_objective_work",
    "queue_boundary_ready",
    "served_queued_items",
    "is_auto_fix_item",
    "is_subjective_queue_item",
    "item_temporal",
    "list_open_review_issues",
    "mark_stale_holistic",
    "normalize_dimension_key",
    "queue_context",
    "resolve_plan_load_status",
    "review_blockers",
    "scored_dimensions",
    "scope_matches",
    "temporal_label",
    "update_investigation",
    "workflow_stage_name",
]
