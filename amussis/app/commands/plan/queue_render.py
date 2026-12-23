"""Compact queue table renderer for ``plan queue``."""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from amussis.state_io import StateModel
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.guardrails import (
    print_triage_guardrail_info,
    print_triage_state_line,
    triage_guardrail_messages,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.queue_progress import (
    QueueBreakdown,
    cluster_absent_from_execution_reason,
    format_queue_headline,
    plan_ordered_in_queue,
)
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.app.commands.helpers.rendering import CLUSTER_TYPE_LABELS
from amussis.app.commands.next.output import build_query_payload
from amussis.base.coercions import coerce_mapping, coerce_sequence, coerce_text
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize, print_table, safe_display
from amussis.base.shell_quoting import quote_shell_arg
from amussis.engine.plan_ops import compute_new_issue_ids
from amussis.engine.scorecard.projection import scorecard_dimensions_payload
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.engine.plan_state import load_plan
from amussis.state_scoring import measured_score_snapshot
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_execution_queue,
    cluster_exists,
    collapse_clusters,
    filter_cluster_focus,
    item_temporal,
    queue_context,
)


def _truncate(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + "\u2026"


def _print_queue_header(
    *,
    items: list[dict],
    include_skipped: bool,
    plan: dict,
    new_count: int = 0,
    focus: str | None = None,
) -> None:
    total = len(items)
    skipped_count = sum(1 for it in items if it.get("plan_skipped"))
    non_skipped = total - skipped_count
    plan_skipped_total = len(coerce_mapping(plan.get("skipped")))

    subjective = sum(
        1 for it in items if it.get("kind") == "subjective_dimension"
    )

    plan_ordered = plan_ordered_in_queue(items, plan)

    breakdown = QueueBreakdown(
        queue_total=non_skipped,
        plan_ordered=plan_ordered,
        skipped=plan_skipped_total,
        subjective=subjective,
    )
    headline = format_queue_headline(breakdown)
    new_suffix = f"  ({new_count} new this scan)" if new_count > 0 else ""
    print(colorize(f"\n  {headline}{new_suffix}", "bold"))

    if focus is None:
        focus = plan.get("active_cluster")
    if focus and cluster_exists(plan, focus):
        print(colorize(f"  Focus: {focus}", "cyan"))

    if include_skipped or skipped_count != 0:
        return
    if not plan_skipped_total:
        return
    print(
        colorize(
            f"  ({plan_skipped_total} skipped item{'s' if plan_skipped_total != 1 else ''}"
            " hidden — use --include-skipped)",
            "dim",
        )
    )


def _queue_display_items(items: list[dict], *, top: int) -> list[dict]:
    if top > 0 and len(items) > top:
        return items[:top]
    return items


def _cluster_type_label(cluster_name: str, action_type: str) -> str:
    if cluster_name in CLUSTER_TYPE_LABELS.cluster_names:
        return CLUSTER_TYPE_LABELS.cluster_names[cluster_name]
    return CLUSTER_TYPE_LABELS.action_types.get(action_type, "Grouped task")


def _render_cluster_banner(item: dict, position: int, new_ids: set[str]) -> None:
    """Render a collapsed cluster as a visually distinct banner."""
    name = item.get("cluster_name", item.get("id", ""))
    member_count = item.get("member_count", 0)
    action_type = item.get("action_type", "manual_fix")
    type_label = _cluster_type_label(name, action_type)
    cluster_type_tag = "[auto]" if item.get("cluster_auto", True) else "[triage]"
    new_in_cluster = sum(
        1 for m in item.get("members", [])
        if m.get("id") in new_ids
    )
    new_tag = f"  (+{new_in_cluster} new)" if new_in_cluster else ""
    action_steps = coerce_sequence(item.get("action_steps"))
    step_badge = ""
    if action_steps:
        done_count = sum(1 for s in action_steps if isinstance(s, dict) and s.get("done"))
        step_badge = f"  [{done_count}/{len(action_steps)} steps]"
    summary = item.get("summary", "")
    command = item.get("primary_command", "")
    display_name = safe_display(name, limit=0)
    quoted_name = quote_shell_arg(display_name)

    label = f"{position}. {cluster_type_tag} {type_label} — {member_count} items{step_badge}{new_tag}"
    width = max(len(label) + 4, 50)
    bar = "─" * width
    print(colorize(f"  {bar}", "dim"))
    print(colorize(f"  {label}", "bold"))
    print(colorize(f"     Cluster: {display_name}", "dim"))
    if summary:
        print(colorize(f"     {safe_display(summary, limit=0)}", "dim"))
    if command:
        print(colorize(f"     Run:      {safe_display(command, limit=0)}", "cyan"))
    print(colorize(f"     Drill in: amussis plan queue --cluster {quoted_name}", "dim"))
    print(colorize(f"  {bar}", "dim"))


def _build_rows(display_items: list[dict], new_ids: set[str] | None = None) -> list[list[str]]:
    rows: list[list[str]] = []
    _new = new_ids or set()
    for idx, item in enumerate(display_items, 1):
        pos = str(idx)
        kind = item.get("kind", "issue")

        if kind == "workflow_stage":
            blocked = item.get("is_blocked", False)
            blocked_tag = " [blocked]" if blocked else ""
            conf_str = "—"
            detector = "planning"
            summary = f"[TRIAGE] {item.get('summary', '')}{blocked_tag}"
            cluster_name = ""
        elif kind == "workflow_action":
            conf_str = "—"
            detector = "workflow"
            summary = item.get("summary", "")
            cluster_name = ""
        elif kind == "cluster":
            continue
        else:
            conf_str = item.get("confidence", "medium")
            detector = item.get("detector", "")
            summary = item.get("summary", "")
            plan_cluster = item.get("plan_cluster")
            cluster_name = plan_cluster.get("name", "") if isinstance(plan_cluster, dict) else ""

        prefix = "* " if item.get("id") in _new else ""
        suffix = " [skip]" if item.get("plan_skipped") else ""
        if kind in (None, "issue") and item_temporal(item)["provenance"] == "reopened":
            suffix += f" [reopened ×{item_temporal(item)['reopen_count']}]"
        summary_display = _truncate(prefix + safe_display(summary, limit=0), 48) + suffix
        item_id = safe_display(item.get("id", ""), limit=0)
        rows.append([pos, conf_str, detector, summary_display, cluster_name, item_id])
    return rows


def _resolve_effective_cluster(plan: dict, cluster_filter: str | None) -> str | None:
    """Resolve explicit cluster filter or fallback to active cluster focus.

    An explicit ``--cluster`` naming no cluster is bad input (exit 2).  A
    persisted ``active_cluster`` the plan no longer carries is ignored rather
    than reported: the same stale-focus guard the breakdown applies.
    """
    if cluster_filter:
        if not cluster_exists(plan, cluster_filter):
            raise UsageError(f"Cluster {cluster_filter!r} does not exist.")
        return cluster_filter
    active_cluster = plan.get("active_cluster")
    if active_cluster and cluster_exists(plan, active_cluster):
        return active_cluster
    return None


def _build_queue_items(
    *,
    state: StateModel,
    plan: dict,
    include_skipped: bool,
    effective_cluster: str | None,
    subjective_threshold: float | None = None,
    config: ConfigView | None = None,
) -> tuple[list[dict], dict]:
    """Build queue items with focus/collapse view transforms applied."""
    context = queue_context(state, config=config, plan=plan)
    if subjective_threshold is None:
        subjective_threshold = context.target_strict
    queue = build_execution_queue(
        state,
        options=QueueBuildOptions(
            count=None,
            status="open",
            include_subjective=True,
            subjective_threshold=subjective_threshold,
            plan=plan,
            include_skipped=include_skipped,
            context=context,
        ),
    )
    items = queue.get("items", [])
    if effective_cluster:
        items = filter_cluster_focus(items, plan, effective_cluster)
    if plan and not effective_cluster and not plan.get("active_cluster"):
        items = collapse_clusters(items, plan)
    return items, queue


def _compute_visible_new_ids(*, queue: dict, plan: dict, state: dict, items: list[dict]) -> set[str]:
    """Compute new IDs for the current queue view, including review-driven IDs."""
    all_new_ids: set[str] = queue.get("new_ids", set())
    all_new_ids |= compute_new_issue_ids(plan, state)
    item_ids = {it.get("id") for it in items}
    return all_new_ids & item_ids


def _render_cluster_banners(display_items: list[dict], new_ids: set[str]) -> int:
    """Render collapsed cluster banners and return banner count."""
    cluster_count = 0
    for idx, item in enumerate(display_items, 1):
        if item.get("kind") != "cluster":
            continue
        _render_cluster_banner(item, idx, new_ids)
        cluster_count += 1
    return cluster_count


def _render_queue_rows(display_items: list[dict], new_ids: set[str]) -> bool:
    """Render queue rows table. Returns True when rows were printed."""
    rows = _build_rows(display_items, new_ids=new_ids)
    if not rows:
        return False
    headers = ["#", "Confidence", "Detector", "Summary", "Cluster", "ID"]
    id_width = max(len("ID"), max(len(row[-1]) for row in rows))
    widths = [4, 4, 12, 50, 16, id_width]
    print_table(headers, rows, widths=widths)
    return True


def _json_mode(args: argparse.Namespace) -> bool:
    """Whether the invocation asked for JSON; accept either spelling."""
    return bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )


def plan_queue_error_payload(exc: CommandError) -> dict[str, object]:
    """The shared ``{"error": {code, exit_code, message, details}}`` refusal."""
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _build_queue_payload(
    *,
    args: argparse.Namespace,
    state: StateModel,
    settings: ConfigView,
    plan: dict,
    queue: dict,
    items: list[dict],
    display_items: list[dict],
    effective_cluster: str | None,
    include_skipped: bool,
    sort_by: str,
    top: int,
) -> dict:
    """Build the ``plan queue`` document through the shared queue shape.

    ``queue.total`` is the pre-``--top`` population; ``shown_total`` is the
    page size. ``build_query_payload`` derives ``mode`` from the command name,
    so it is corrected to ``execution``.
    """
    plan_data = plan if (
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
        or plan.get("skipped")
    ) else None
    lang = resolve_lang(args)
    narrative = compute_narrative(
        state,
        context=NarrativeContext(
            lang=lang.name if lang else None,
            command="plan queue",
            plan=plan_data,
            config=settings,
        ),
    )
    payload_queue = dict(queue)
    payload_queue["total"] = len(items)
    if top > 0:
        payload_queue["shown_total"] = len(display_items)
    payload = build_query_payload(
        payload_queue,
        display_items,
        command="plan queue",
        narrative=narrative,
        plan=plan_data,
    )
    payload["queue"]["mode"] = "execution"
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

    filters: dict[str, object] = {}
    if effective_cluster:
        filters["cluster"] = effective_cluster
    if include_skipped:
        filters["include_skipped"] = True
    if sort_by != "priority":
        filters["sort"] = sort_by
    if filters:
        payload["queue"]["filters"] = filters

    warnings = triage_guardrail_messages(plan=plan, state=state)
    if warnings:
        payload["warnings"] = warnings
    return payload


def _render_plan_queue(args: argparse.Namespace) -> None:
    """Render the queue table or the JSON document, without refusal handling."""
    runtime = command_runtime(args)
    state = runtime.state
    settings = runtime.settings
    require_issue_inventory(state)

    json_mode = _json_mode(args)
    output = getattr(args, "output", None)
    prose_stream = sys.stderr if (output or json_mode) else None

    top = getattr(args, "top", 30)
    cluster_filter = getattr(args, "cluster", None)
    include_skipped = bool(getattr(args, "include_skipped", False))

    plan = load_plan()
    effective_cluster = _resolve_effective_cluster(plan, cluster_filter)
    print_triage_guardrail_info(
        plan=plan,
        state=state,
        stream=prose_stream,
    )
    items, queue = _build_queue_items(
        state=state,
        plan=plan,
        include_skipped=include_skipped,
        effective_cluster=effective_cluster,
        subjective_threshold=target_strict_score_from_config(settings),
        config=settings,
    )

    sort_by = getattr(args, "sort", "priority")
    new_ids = _compute_visible_new_ids(queue=queue, plan=plan, state=state, items=items)

    if sort_by == "recent":
        items = sorted(items, key=lambda it: coerce_text(it.get("first_seen")), reverse=True)

    display_items = _queue_display_items(items, top=top)

    if json_mode:
        # One document on stdout, zero-match path included; advisories ride
        # stderr next to it (``next``/``show`` follow the same contract).
        emit_document(
            _build_queue_payload(
                args=args,
                state=state,
                settings=settings,
                plan=plan,
                queue=queue,
                items=items,
                display_items=display_items,
                effective_cluster=effective_cluster,
                include_skipped=include_skipped,
                sort_by=sort_by,
                top=top,
            )
        )
        print_triage_state_line(plan=plan, state=state, stream=sys.stderr)
        return

    _print_queue_header(
        items=items,
        include_skipped=include_skipped,
        plan=plan,
        new_count=len(new_ids),
        focus=effective_cluster,
    )

    if not items:
        if effective_cluster:
            print(colorize(f"\n  No items match cluster '{effective_cluster}'.", "green"))
            reason = cluster_absent_from_execution_reason(plan, effective_cluster)
            if reason:
                print(colorize(f"  {reason}", "dim"))
        else:
            print(colorize("\n  Queue is empty.", "green"))
        print_triage_state_line(
            plan=plan,
            state=state,
            stream=sys.stderr if getattr(args, "output", None) else None,
        )
        return

    print()
    cluster_count = _render_cluster_banners(display_items, new_ids)
    rows_rendered = _render_queue_rows(display_items, new_ids)

    if cluster_count and rows_rendered:
        print(colorize(
            f"  ({cluster_count} cluster banner{'s' if cluster_count != 1 else ''}"
            " shown above — table shows remaining individual items)",
            "dim",
        ))

    if top > 0 and len(items) > top:
        remaining = len(items) - top
        print(colorize(
            f"\n  ... and {remaining} more (use --top 0 to show all)", "dim"
        ))
    print_triage_state_line(
        plan=plan,
        state=state,
        stream=sys.stderr if getattr(args, "output", None) else None,
    )
    print()


def cmd_plan_queue(args: argparse.Namespace) -> None:
    """Render a compact table of all upcoming queue items.

    JSON mode swaps stdout for one document (zero-match included) and moves
    prose to stderr. Refusals emit the standard error document; with
    ``--output`` the dispatcher emits it after stdout capture unwinds.
    """
    try:
        _render_plan_queue(args)
    except CommandError as exc:
        if _json_mode(args) and not getattr(args, "output", None):
            emit_document(plan_queue_error_payload(exc))
            exc.document_emitted = True
        raise


__all__ = ["cmd_plan_queue", "plan_queue_error_payload"]
