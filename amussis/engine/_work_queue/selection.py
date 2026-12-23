"""Queue item selection from canonical snapshot or raw issue lists."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine.plan_triage import protected_review_issue_ids
from amussis.engine.state_api import (
    is_assessment_request,
    is_review_work_item,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._work_queue.helpers import scope_matches
from amussis.engine._work_queue.inputs import gather_subjective_items
from amussis.engine._work_queue.models import QueueBuildOptions, QueueVisibility
from amussis.engine._work_queue.ranking import build_issue_items
from amussis.engine._work_queue.snapshot import build_queue_snapshot
from amussis.engine._work_queue.types import WorkQueueItem


_PROVENANCE_MISSING = object()


def _context_snapshot_matches(opts: QueueBuildOptions, scan_path: str | None) -> bool:
    """Whether the threaded context snapshot was built from these exact inputs.

    ``plan`` and ``target_strict`` are already authoritative on the context
    itself; the partition inputs that can diverge are ``scan_path``, ``scope``
    and ``chronic``. A context without provenance (a duck-typed stand-in)
    never matches, preserving the historical rebuild behavior.
    """
    ctx = opts.context
    if ctx is None:
        return False
    provenance = (
        getattr(ctx, "snapshot_scan_path", _PROVENANCE_MISSING),
        getattr(ctx, "snapshot_scope", _PROVENANCE_MISSING),
        getattr(ctx, "snapshot_chronic", _PROVENANCE_MISSING),
    )
    if any(value is _PROVENANCE_MISSING for value in provenance):
        return False
    return (
        provenance[0] == scan_path
        and provenance[1] == opts.scope
        and provenance[2] == bool(opts.chronic)
    )


def select_queue_items(
    state: StateModel,
    *,
    opts: QueueBuildOptions,
    plan: dict | None,
    scan_path: str | None,
    status: str,
    threshold: float,
    visibility: str,
) -> list[WorkQueueItem]:
    """Select the raw queue item list before ranking/finalization."""
    if status == Status.OPEN and not opts.chronic:
        ctx = opts.context
        snapshot = (
            ctx.snapshot
            if ctx is not None and _context_snapshot_matches(opts, scan_path)
            else build_queue_snapshot(
                state,
                options=opts,
                plan=plan,
                target_strict=threshold,
            )
        )
        items = filter_snapshot_items(
            items_for_visibility(snapshot=snapshot, visibility=visibility),
            opts,
        )
        if opts.include_skipped:
            items = _append_skipped_items(
                state, items, plan=plan, scan_path=scan_path, opts=opts
            )
        return items

    items = build_issue_items(
        state,
        scan_path=scan_path,
        status_filter=status,
        scope=opts.scope,
        chronic=opts.chronic,
    )
    if opts.include_subjective and status == "all":
        items += gather_subjective_items(state, opts, threshold)
    protected_ids = protected_review_issue_ids(plan)
    if protected_ids:
        items = [item for item in items if item.get("id", "") not in protected_ids]
    return items


def _append_skipped_items(
    state: StateModel,
    items: list[WorkQueueItem],
    *,
    plan: dict | None,
    scan_path: str | None,
    opts: QueueBuildOptions,
) -> list[WorkQueueItem]:
    """Add plan-skipped issues so finalization can re-append them on demand."""
    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")) or {})
    if not skipped_ids:
        return items
    present = {item.get("id", "") for item in items}
    missing = skipped_ids - present
    if not missing:
        return items
    # The skipped ids carry the state disposition of their skip kind
    # (temporary -> deferred, triaged_out -> triaged_out, permanent ->
    # wontfix, false_positive -> false_positive), so an open-only rebuild
    # hid exactly the records this flag exists to show.
    extra = build_issue_items(
        state,
        scan_path=scan_path,
        status_filter="all",
        scope=opts.scope,
        chronic=False,
        forced_ids=missing,
    )
    return [*items, *[item for item in extra if item.get("id", "") in missing]]


def items_for_visibility(*, snapshot, visibility: str) -> list[WorkQueueItem]:
    """Select the snapshot partition for one queue surface.

    With a living plan that tracks work, the backlog view is the snapshot's
    backlog partition and nothing else: ``build_backlog_queue`` documents
    "excluding work already tracked in the plan", and ``amussis plan``
    renders the backlog section beside the execution section, so falling back
    to execution items duplicated the queue head as backlog.

    The fallback belongs to the pre-plan surface only, and it must key on
    *visible* backlog items. ``load_plan`` returns ``empty_plan()`` — never
    ``None`` — so a plan-less project still runs this function with a plan
    dict; an empty plan leaves ``workflow::run-scan`` in the backlog partition,
    which is not a user-visible backlog item. Testing the raw partition would
    then hide the real execution work behind a filtered-out workflow action.
    """
    if visibility == QueueVisibility.BACKLOG:
        source_items = snapshot.backlog_items
        has_visible = any(
            item.get("kind") not in {"workflow_stage", "workflow_action"}
            for item in source_items
        )
        if not snapshot.plan_tracks_work and not has_visible:
            source_items = snapshot.execution_items
        return [
            item.copy()
            for item in source_items
            if item.get("kind") not in {"workflow_stage", "workflow_action"}
        ]
    return [item.copy() for item in snapshot.execution_items]


def filter_snapshot_items(
    items: list[WorkQueueItem],
    opts: QueueBuildOptions,
) -> list[WorkQueueItem]:
    """Apply view-local filtering after snapshot partition selection."""
    filtered = items
    if not opts.include_subjective:
        has_objective_issue = any(
            item.get("kind") in {"issue", "cluster"}
            and not is_review_work_item(item)
            and not is_assessment_request(item)
            for item in filtered
        )
        filtered = [
            item for item in filtered
            if item.get("kind") != "subjective_dimension"
            and not is_assessment_request(item)
            and not (has_objective_issue and is_review_work_item(item))
        ]
    if opts.scope:
        filtered = [
            item for item in filtered
            if item.get("kind")
            not in {"subjective_dimension", "workflow_stage", "workflow_action"}
            or scope_matches(item, opts.scope)
        ]
    return filtered


__all__ = [
    "filter_snapshot_items",
    "items_for_visibility",
    "select_queue_items",
]
