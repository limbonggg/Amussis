"""Queue build and rendering flow for the next command."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, replace

from amussis.app.commands.helpers.guardrails import triage_guardrail_messages
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import (
    cluster_absent_from_execution_reason,
    plan_start_qualification,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize
from amussis.base.output.agent_guidance import print_agent_guidance
from amussis.state_ops import path_scoped_issues
from amussis.state_io import work_items_of
from amussis.engine.plan_state import load_plan
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_backlog_queue,
    build_execution_queue,
    build_queue_snapshot,
    collapse_clusters,
    explain_queue,
    filter_cluster_focus,
    queue_context,
)
from amussis.engine.scorecard.projection import scorecard_dimensions_payload
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.state_scoring import measured_score_snapshot

from . import output as next_output_mod
from . import render as next_render_mod
from . import render_nudges as next_nudges_mod
from .flow_helpers import merge_potentials_safe as _merge_potentials_safe
from .flow_helpers import plan_queue_context as _plan_queue_context
from .flow_helpers import resolve_cluster_focus as _resolve_cluster_focus
from .options import NextOptions
from .render_support import render_queue_header as _render_queue_header
from .render_support import render_phase_context_line as _render_phase_context_line
from .render_support import show_empty_queue as _show_empty_queue


@dataclass(frozen=True, slots=True)
class QueueViewConfig:
    command_name: str
    show_plan_context: bool
    collapse_plan_clusters: bool
    show_execution_prompt: bool


@dataclass(frozen=True, slots=True)
class QueueRenderDeps:
    resolve_lang_fn: Callable[..., object] = resolve_lang
    load_plan_fn: Callable[..., dict] = load_plan
    build_work_queue_fn: Callable[..., dict] = build_execution_queue
    write_query_fn: Callable[..., None] = write_query


@dataclass(frozen=True, slots=True)
class QueueViewInvocation:
    """One queue-view invocation: the inputs shared by every render path."""

    args: argparse.Namespace
    state: dict
    config: ConfigView
    plan_for_queue: dict
    plan_data: dict | None
    ctx: object
    queue: dict
    items: list[dict]
    cluster_filter: str | None
    opts: NextOptions
    target_strict: float
    guardrail_warnings: list[str]
    explain_snapshot: object | None
    view: QueueViewConfig
    deps: QueueRenderDeps
    phase_snapshot: object | None = None


EXECUTION_QUEUE_VIEW = QueueViewConfig(
    command_name="next",
    show_plan_context=True,
    collapse_plan_clusters=True,
    show_execution_prompt=True,
)
BACKLOG_QUEUE_VIEW = QueueViewConfig(
    command_name="backlog",
    show_plan_context=False,
    collapse_plan_clusters=False,
    show_execution_prompt=False,
)


def _active_filters(opts: NextOptions, effective_cluster: str | None) -> dict:
    """The filters that narrowed this view, as a payload fragment.

    ``queue["total"]`` is post-filter, so a filtered-empty queue and a
    genuinely clean project both emit ``items: []``. Echoing the active filters
    is what lets a consumer tell them apart without a second invocation; the
    terminal view has always said this in prose ("queue is empty for scope X").
    """
    filters: dict[str, str] = {}
    scope = getattr(opts, "scope", None)
    if scope:
        filters["scope"] = scope
    status = getattr(opts, "status", None)
    if status:
        filters["status"] = status
    if effective_cluster:
        filters["cluster"] = effective_cluster
    return filters


def _build_next_payload(
    *,
    queue: dict,
    items: list[dict],
    state: dict,
    narrative: dict,
    plan_data: dict | None,
    command_name: str = "next",
    filters: dict | None = None,
) -> dict:
    payload = next_output_mod.build_query_payload(
        queue, items, command=command_name, narrative=narrative, plan=plan_data
    )
    if filters:
        payload["queue"]["filters"] = filters
    scores = measured_score_snapshot(state)
    payload["overall_score"] = getattr(scores, "overall", state.get("overall_score"))
    payload["objective_score"] = getattr(
        scores, "objective", state.get("objective_score")
    )
    payload["strict_score"] = getattr(scores, "strict", state.get("strict_score"))
    payload["scorecard_dimensions"] = scorecard_dimensions_payload(
        state,
        dim_scores=coerce_mapping(state.get("dimension_scores")),
    )
    payload["subjective_measures"] = [
        row for row in payload["scorecard_dimensions"] if row.get("subjective")
    ]
    return payload


def _emit_requested_output(
    opts: NextOptions,
    payload: dict,
    items: list[dict],
    *,
    command_name: str = "next",
) -> bool:
    if opts.output_file:
        if next_output_mod.write_output_file(
            opts.output_file,
            payload,
            len(items),
            safe_write_text_fn=safe_write_text,
            colorize_fn=colorize,
            label=f"{command_name} output",
            output_format=opts.output_format,
            items=items,
            command=command_name,
        ):
            return True
        raise CommandError("Failed to write output file")

    return next_output_mod.emit_non_terminal_output(
        opts.output_format,
        payload,
        items,
        command=command_name,
    )


def _write_next_payload(
    *,
    queue: dict,
    items: list[dict],
    state: dict,
    narrative: dict,
    plan_data: dict | None,
    guardrail_warnings: list[str],
    write_query_fn,
    command_name: str,
    explain_snapshot=None,
    explain_plan: dict | None = None,
    filters: dict | None = None,
) -> dict:
    """Build and persist the payload for the current queue view."""
    payload = _build_next_payload(
        queue=queue,
        items=items,
        state=state,
        narrative=narrative,
        plan_data=plan_data,
        command_name=command_name,
        filters=filters,
    )
    if guardrail_warnings:
        payload["warnings"] = guardrail_warnings
    if explain_snapshot is not None:
        payload["queue_explanation"] = explain_queue(explain_snapshot, explain_plan)
    write_query_fn(payload)
    return payload


def _render_empty_queue_view(*, inv: QueueViewInvocation) -> None:
    """Render and persist the empty queue state.

    The machine-output flags are honoured *first* and the narrative is computed,
    exactly as the non-empty sibling does. They used to be ignored here, so ``next --format json``
    printed prose with exit 0 and ``--output FILE`` wrote nothing -- leaving the
    previous run's file in place. An empty queue is the moment an agent's poll
    loop most needs the artifact to be refreshed, not the moment it silently
    stops.
    """
    args = inv.args
    queue = inv.queue
    items = inv.items
    state = inv.state
    plan_for_queue = inv.plan_for_queue
    plan_data = inv.plan_data
    ctx = inv.ctx
    target_strict = inv.target_strict
    opts = inv.opts
    cluster_filter = inv.cluster_filter
    guardrail_warnings = inv.guardrail_warnings
    write_query_fn = inv.deps.write_query_fn
    command_name = inv.view.command_name
    show_plan_context = inv.view.show_plan_context
    resolve_lang_fn = inv.deps.resolve_lang_fn
    explain_snapshot = inv.explain_snapshot
    strict_score = measured_score_snapshot(state).strict
    plan_start_strict = None
    breakdown = None
    if show_plan_context:
        plan_start_strict, breakdown = _plan_queue_context(
            state=state,
            plan_data=plan_for_queue,
            context=ctx,
            focus=cluster_filter,
        )
    lang = resolve_lang_fn(args)
    lang_name = lang.name if lang else None
    narrative = compute_narrative(
        state,
        context=NarrativeContext(
            lang=lang_name, command=command_name, plan=plan_data, config=inv.config
        ),
    )
    payload = _write_next_payload(
        queue=queue,
        items=items,
        state=state,
        narrative=narrative,
        plan_data=plan_data,
        guardrail_warnings=guardrail_warnings,
        write_query_fn=write_query_fn,
        command_name=command_name,
        explain_snapshot=explain_snapshot,
        explain_plan=plan_for_queue,
        filters=_active_filters(opts, cluster_filter),
    )

    if _emit_requested_output(opts, payload, items, command_name=command_name):
        return

    _render_queue_header(queue, opts.explain, snapshot=explain_snapshot, plan=plan_for_queue)
    if show_plan_context and not opts.explain and inv.phase_snapshot is not None:
        _render_phase_context_line(
            inv.phase_snapshot,
            plan_for_queue,
            # An idle queue whose score did not move has no next cycle to
            # start: the imperative would only send an agent scanning again.
            include_why=bool(queue.get("items")) or plan_start_strict != strict_score,
        )
    _show_empty_queue(
        queue,
        strict_score,
        plan_start_strict=plan_start_strict,
        plan_start_qualification=plan_start_qualification(plan_for_queue),
        target_strict=target_strict,
        scope=opts.scope,
        cluster=cluster_filter,
        cluster_from_arg=bool(opts.cluster)
        and opts.cluster != plan_for_queue.get("active_cluster"),
        cluster_reason=cluster_absent_from_execution_reason(
            plan_for_queue, cluster_filter
        ),
        status=opts.status,
        full_queue_total=breakdown.queue_total if breakdown else None,
    )


def _render_terminal_queue_view(*, inv: QueueViewInvocation) -> None:
    """Render terminal output for a non-empty queue."""
    queue = inv.queue
    items = inv.items
    state = inv.state
    opts = inv.opts
    plan_for_queue = inv.plan_for_queue
    plan_data = inv.plan_data
    cluster_filter = inv.cluster_filter
    target_strict = inv.target_strict
    ctx = inv.ctx
    show_plan_context = inv.view.show_plan_context
    show_execution_prompt = inv.view.show_execution_prompt
    explain_snapshot = inv.explain_snapshot
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    issues_scoped = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))),
        scan_path_of(state),
    )
    plan_start_strict = None
    breakdown = None
    if show_plan_context:
        plan_start_strict, breakdown = _plan_queue_context(
            state=state,
            plan_data=plan_for_queue,
            context=ctx,
            focus=cluster_filter,
        )
    queue_total = breakdown.queue_total if breakdown else 0
    strict_score = measured_score_snapshot(state).strict

    _render_queue_header(
        queue,
        opts.explain,
        snapshot=explain_snapshot,
        plan=plan_for_queue,
    )
    if show_plan_context and not opts.explain and inv.phase_snapshot is not None:
        _render_phase_context_line(
            inv.phase_snapshot,
            plan_for_queue,
            include_why=bool(queue.get("items")) or plan_start_strict != strict_score,
        )
    if _show_empty_queue(
        queue,
        strict_score,
        plan_start_strict=plan_start_strict,
        plan_start_qualification=plan_start_qualification(plan_for_queue),
        target_strict=target_strict,
    ):
        return

    potentials = _merge_potentials_safe(coerce_mapping(state.get("potentials")))
    next_render_mod.render_terminal_items(
        items,
        dim_scores,
        issues_scoped,
        group=opts.group,
        explain=opts.explain,
        potentials=potentials,
        plan=plan_data,
        cluster_filter=cluster_filter,
        drill_total=queue.get("total"),
    )
    next_nudges_mod.render_single_item_resolution_hint(items)
    if show_plan_context:
        next_nudges_mod.render_uncommitted_reminder(plan_data)
        next_nudges_mod.render_followup_nudges(
            state,
            dim_scores,
            issues_scoped,
            strict_score=strict_score,
            target_strict_score=target_strict,
            queue_total=queue_total,
            plan_start_strict=plan_start_strict,
            plan_start_qualification=plan_start_qualification(plan_for_queue),
            breakdown=breakdown,
        )
    print()

    if items and plan_data and show_execution_prompt:
        print_agent_guidance(
            "Start working on the task above. When done:"
            " `amussis plan resolve`. Full queue:"
            " `amussis plan show`."
        )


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


def _render_non_empty_queue(*, inv: QueueViewInvocation) -> None:
    args = inv.args
    state = inv.state
    items = inv.items
    queue = inv.queue
    plan_data = inv.plan_data
    guardrail_warnings = inv.guardrail_warnings
    write_query_fn = inv.deps.write_query_fn
    view = inv.view
    opts = inv.opts
    plan_for_queue = inv.plan_for_queue
    cluster_filter = inv.cluster_filter
    resolve_lang_fn = inv.deps.resolve_lang_fn
    explain_snapshot = inv.explain_snapshot
    lang = resolve_lang_fn(args)
    lang_name = lang.name if lang else None
    narrative = compute_narrative(
        state,
        context=NarrativeContext(
            lang=lang_name, command=view.command_name, plan=plan_data, config=inv.config
        ),
    )
    payload = _write_next_payload(
        queue=queue,
        items=items,
        state=state,
        narrative=narrative,
        plan_data=plan_data,
        guardrail_warnings=guardrail_warnings,
        write_query_fn=write_query_fn,
        command_name=view.command_name,
        explain_snapshot=explain_snapshot,
        explain_plan=plan_for_queue,
        filters=_active_filters(opts, cluster_filter),
    )

    if _emit_requested_output(opts, payload, items, command_name=view.command_name):
        return

    _render_terminal_queue_view(inv=inv)


def _build_and_render_queue_view(
    args: argparse.Namespace,
    state: dict,
    config: ConfigView,
    *,
    deps: QueueRenderDeps,
    view: QueueViewConfig,
) -> None:
    """Build queue payload and render output for a queue surface."""
    opts = NextOptions.from_args(args)
    guardrail_warnings = triage_guardrail_messages(state=state)
    target_strict = target_strict_score_from_config(config)

    plan = deps.load_plan_fn()
    plan_for_queue = plan
    plan_data = _plan_data_for_view(plan, show_plan_context=view.show_plan_context)
    ctx, queue, items, effective_cluster = _resolve_queue_items(
        state=state,
        config=config,
        opts=opts,
        plan_for_queue=plan_for_queue,
        target_strict=target_strict,
        build_work_queue_fn=deps.build_work_queue_fn,
    )
    items = _apply_queue_view_transforms(
        items=items,
        queue=queue,
        opts=opts,
        plan_for_queue=plan_for_queue,
        effective_cluster=effective_cluster,
        collapse_plan_clusters=view.collapse_plan_clusters,
    )

    # One context snapshot serves both surfaces: --explain's Mode block and
    # plain next's Phase line must never disagree, so the scoped rebuild is shared.
    context_snapshot = None
    if opts.explain or view.show_plan_context:
        context_snapshot = (
            ctx.snapshot
            if opts.scope is None
            else build_queue_snapshot(
                state,
                options=QueueBuildOptions(
                    scope=opts.scope,
                    status=opts.status,
                    include_skipped=opts.include_skipped,
                    context=ctx,
                ),
                target_strict=target_strict,
            )
        )
    explain_snapshot = context_snapshot if opts.explain else None
    if (
        explain_snapshot is not None
        and view.collapse_plan_clusters
        and effective_cluster
    ):
        focused_items = filter_cluster_focus(
            list(explain_snapshot.execution_items),
            plan_for_queue,
            effective_cluster,
        )
        explain_snapshot = replace(
            explain_snapshot, execution_items=tuple(focused_items)
        )

    phase_snapshot = context_snapshot if view.show_plan_context else None

    inv = QueueViewInvocation(
        args=args,
        state=state,
        config=config,
        plan_for_queue=plan_for_queue,
        plan_data=plan_data,
        ctx=ctx,
        queue=queue,
        items=items,
        cluster_filter=effective_cluster if view.collapse_plan_clusters else None,
        opts=opts,
        target_strict=target_strict,
        guardrail_warnings=guardrail_warnings,
        explain_snapshot=explain_snapshot,
        phase_snapshot=phase_snapshot,
        view=view,
        deps=deps,
    )

    if not items:
        _render_empty_queue_view(inv=inv)
        return

    _render_non_empty_queue(inv=inv)


def build_and_render_execution_queue(
    args: argparse.Namespace,
    state: dict,
    config: ConfigView,
    *,
    deps: QueueRenderDeps | None = None,
) -> None:
    """Build queue payload and render output for `amussis next`."""
    build_and_render_queue(
        args,
        state,
        config,
        view=EXECUTION_QUEUE_VIEW,
        deps=deps or QueueRenderDeps(build_work_queue_fn=build_execution_queue),
    )


def build_and_render_backlog_queue(
    args: argparse.Namespace,
    state: dict,
    config: ConfigView,
    *,
    deps: QueueRenderDeps | None = None,
) -> None:
    """Build queue payload and render output for `amussis backlog`."""
    build_and_render_queue(
        args,
        state,
        config,
        view=BACKLOG_QUEUE_VIEW,
        deps=deps or QueueRenderDeps(build_work_queue_fn=build_backlog_queue),
    )


def build_and_render_queue(
    args: argparse.Namespace,
    state: dict,
    config: ConfigView,
    *,
    view: QueueViewConfig = EXECUTION_QUEUE_VIEW,
    deps: QueueRenderDeps | None = None,
) -> None:
    """Build queue payload and render output using one stable view contract."""
    _build_and_render_queue_view(
        args,
        state,
        config,
        deps=deps or QueueRenderDeps(build_work_queue_fn=build_execution_queue),
        view=view,
    )


__all__ = [
    "BACKLOG_QUEUE_VIEW",
    "EXECUTION_QUEUE_VIEW",
    "QueueRenderDeps",
    "QueueViewConfig",
    "build_and_render_backlog_queue",
    "build_and_render_execution_queue",
    "build_and_render_queue",
]
