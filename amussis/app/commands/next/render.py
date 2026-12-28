"""Terminal rendering helpers for the `next` command."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.coercions import coerce_line_numbers, coerce_percent, coerce_sequence
from amussis.base.enums import Status
from amussis.base.rounding import display_score
from amussis.base.shell_quoting import quote_shell_arg
from amussis.base.discovery.paths import read_contained_code_snippet
from amussis.base.output.terminal import (
    colorize,
    log,
    safe_block,
    safe_display,
)
from amussis.base.output.agent_guidance import (
    SUBJECTIVE_REVIEW_GUIDANCE,
    print_agent_guidance,
)
from amussis.state_scoring import (
    compute_health_breakdown,
    compute_score_impact,
    get_dimension_for_detector,
)
from amussis.state_ops import (
    is_assessment_request,
    is_review_defect_work_item,
)
from amussis.engine.work_queue import (
    fixer_matches_issue,
    is_auto_fix_item,
    item_temporal,
    temporal_label,
    workflow_stage_name,
)

from .render_scoring import render_item_explain as _render_item_explain_impl
from .render_scoring import render_score_impact as _render_score_impact_impl
from .render_support import behavioral_hotspot_note as _render_behavioral_hotspot_note
from .render_support import is_auto_fix_command
from .render_support import render_cluster_item as _render_cluster_item
from .render_support import render_compact_item as _render_compact_item
from .render_support import render_grouped as _render_grouped
from .render_workflow import render_workflow_action as _render_workflow_action_impl
from .render_workflow import render_workflow_stage as _render_workflow_stage_impl
from .render_workflow import step_full, step_text


def _render_workflow_stage(item: dict) -> None:
    _render_workflow_stage_impl(
        item,
        colorize_fn=colorize,
        workflow_stage_name_fn=workflow_stage_name,
    )


def _render_workflow_action(item: dict) -> None:
    _render_workflow_action_impl(item, colorize_fn=colorize)


def _render_subjective_dimension(item: dict, *, explain: bool) -> None:
    """Render a subjective dimension re-review item."""
    detail = coerce_mapping(item.get("detail"))
    subjective_score = coerce_percent(detail.get("strict_score"))
    score_cell = (
        "n/a"
        if subjective_score is None
        else f"{display_score(subjective_score):.1f}%"
    )
    print(f"  Dimension: {safe_display(detail.get('dimension_name', 'unknown'))}")
    print(f"  Score: {score_cell}")
    print(
        colorize(
            f"  Action: {item.get('primary_command', 'amussis review --prepare')}",
            "cyan",
        )
    )
    print(colorize(
        "  Note: re-review scores what it finds — scores can go down if issues are discovered.",
        "dim",
    ))
    print_agent_guidance(SUBJECTIVE_REVIEW_GUIDANCE)
    if explain:
        reason = coerce_mapping(item.get("explain")).get(
            "policy",
            "subjective items sort after mechanical items at the same level.",
        )
        print(colorize(f"  explain: {reason}", "dim"))


def _normalize_issue_detail(raw_detail: object) -> dict:
    if isinstance(raw_detail, str):
        raw_detail = {"suggestion": raw_detail}
    detail = dict(raw_detail) if isinstance(raw_detail, dict) else {}
    detail.setdefault("line", None)
    detail.setdefault("category", None)
    detail.setdefault("importers", None)
    detail.setdefault("count", 0)
    detail["lines"] = coerce_line_numbers(detail.get("lines"))
    return detail


def _plan_step_matches_item(step: object, item_id: str, item_hash: str) -> bool:
    if not isinstance(step, dict):
        return False
    refs = coerce_sequence(step.get("issue_refs"))
    return item_id in refs or any(
        item_hash and ref.endswith(item_hash) for ref in refs
    )


def _relevant_plan_steps(item: dict, steps: list) -> list[tuple[int, dict]]:
    item_id = item.get("id", "")
    item_hash = item_id.rsplit("::", 1)[-1] if item_id else ""
    return [
        (idx, step)
        for idx, step in enumerate(steps, 1)
        if _plan_step_matches_item(step, item_id, item_hash)
    ]


def _render_plan_cluster_steps(
    item: dict,
    steps: list,
    *,
    single_item: bool,
    header_showed_plan: bool,
) -> None:
    relevant = _relevant_plan_steps(item, steps)
    if relevant:
        print(colorize("\n  Your step(s):", "bold"))
        for _idx, step in relevant:
            for line in step_full(step, indent="    "):
                print(colorize(line, "dim"))
        return
    if single_item and not header_showed_plan:
        print(colorize("\n  Steps:", "dim"))
        for idx, step in enumerate(steps, 1):
            print(colorize(f"    {idx}. {step_text(step)}", "dim"))


def _render_plan_cluster_detail(
    item: dict,
    *,
    single_item: bool,
    header_showed_plan: bool,
) -> None:
    plan_cluster = item.get("plan_cluster")
    if not isinstance(plan_cluster, dict):
        return
    cluster_name = plan_cluster.get("name", "")
    cluster_desc = plan_cluster.get("description") or ""
    total = plan_cluster.get("total_items", 0)
    desc_str = f' — "{cluster_desc}"' if cluster_desc else ""
    print(colorize(f"  Cluster: {cluster_name}{desc_str} ({total} items)", "dim"))
    steps = coerce_sequence(plan_cluster.get("action_steps"))
    if not steps:
        return
    _render_plan_cluster_steps(
        item,
        steps,
        single_item=single_item,
        header_showed_plan=header_showed_plan,
    )


def _render_issue_metadata(item: dict, detail: dict) -> None:
    file_val = item.get("file", "")
    if file_val and file_val != ".":
        print(f"  File: {safe_display(file_val, limit=0)}")
    print(colorize(f"  ID:   {safe_display(item.get('id', ''), limit=0)}", "dim"))
    temporal = item_temporal(item)
    print(colorize(f"  Temporal: {temporal_label(temporal)}", "dim"))

    lines = coerce_line_numbers(detail.get("lines"))
    if lines:
        print(f"  Lines: {', '.join(str(line_no) for line_no in lines[:8])}")
    for label, value in (
        ("Category", detail.get("category")),
        ("Active importers", detail.get("importers")),
    ):
        if value:
            print(f"  {label}: {safe_display(value, limit=0)}")
    suggestion = detail.get("suggestion")
    if suggestion:
        print(
            colorize(
                f"\n  Suggestion: {safe_display(suggestion, limit=0)}", "dim"
            )
        )


def _render_issue_snippet(item: dict, detail: dict) -> None:
    target_line = detail.get("line") or (
        coerce_line_numbers(detail.get("lines")) or [None]
    )[0]
    file_path = item.get("file")
    if not target_line or file_path in (".", ""):
        return
    snippet = read_contained_code_snippet(file_path, target_line)
    if not snippet:
        return
    print(colorize("\n  Code:", "dim"))
    print(safe_block(snippet))


def _render_issue_detail(
    item: dict, *, single_item: bool = False, header_showed_plan: bool = False,
) -> dict:
    """Render plan overrides, file info, and detail fields. Returns parsed detail dict."""
    plan_description = item.get("plan_description")
    if plan_description:
        print(colorize(f"  → {plan_description}", "cyan"))

    _render_plan_cluster_detail(
        item,
        single_item=single_item,
        header_showed_plan=header_showed_plan,
    )

    plan_note = item.get("plan_note")
    if plan_note:
        print(colorize(f"  Note: {plan_note}", "dim"))

    detail = _normalize_issue_detail(item.get("detail", {}))
    _render_issue_metadata(item, detail)
    _render_issue_snippet(item, detail)

    return detail


def _render_score_impact(
    item: dict, dim_scores: dict, potentials: dict | None,
) -> None:
    _render_score_impact_impl(
        item,
        dim_scores,
        potentials,
        colorize_fn=colorize,
        log_fn=log,
        compute_health_breakdown_fn=compute_health_breakdown,
        compute_score_impact_fn=compute_score_impact,
        get_dimension_for_detector_fn=get_dimension_for_detector,
    )


_KIND_RENDERERS = {
    "cluster": _render_cluster_item,
    "workflow_stage": _render_workflow_stage,
    "workflow_action": _render_workflow_action,
}


def _render_item_type(item: dict) -> None:
    if is_review_defect_work_item(item):
        print(colorize("  Type: Design review (requires judgment)", "dim"))
        return
    if is_assessment_request(item):
        print(colorize("  Type: Assessment request", "dim"))
        return
    if is_auto_fix_item(item):
        print(colorize("  Type: Auto-fixable", "dim"))


def _render_auto_fix_batch_hint(item: dict, issues_scoped: dict) -> None:
    auto_fix_command = item.get("primary_command")
    if not is_auto_fix_item(item) or not is_auto_fix_command(auto_fix_command):
        return
    detector_name = item.get("detector", "")
    command_parts = str(auto_fix_command).split()
    fixer = command_parts[2] if len(command_parts) > 2 else ""
    similar_count = sum(
        1
        for issue in issues_scoped.values()
        if issue.get("detector") == detector_name and issue["status"] == Status.OPEN
        and fixer_matches_issue(issue, fixer)
    )
    if similar_count <= 1:
        return
    print(
        colorize(
            f"\n  Auto-fixable: {similar_count} similar issues. "
            f"Run `{auto_fix_command}` to fix all at once.",
            "cyan",
        )
    )


def _render_item_explain(
    item: dict, detail: dict, confidence: str, dim_scores: dict,
) -> None:
    _render_item_explain_impl(
        item,
        detail,
        confidence,
        dim_scores,
        colorize_fn=colorize,
        get_dimension_for_detector_fn=get_dimension_for_detector,
    )


def _render_item(
    item: dict, dim_scores: dict, issues_scoped: dict, explain: bool,
    potentials: dict | None = None,
    single_item: bool = False,
    header_showed_plan: bool = False,
) -> None:
    kind = item.get("kind")
    kind_renderer = _KIND_RENDERERS.get(kind) if isinstance(kind, str) else None
    if kind_renderer is not None:
        kind_renderer(item)
        return
    if item.get("kind", "issue") == "subjective_dimension":
        _render_subjective_dimension(item, explain=explain)
        return

    confidence = item.get("confidence", "medium")
    print(colorize(f"  ({confidence} confidence)", "bold"))
    print(colorize("  " + "─" * 60, "dim"))
    print(
        f"  {colorize(safe_display(item.get('summary', ''), limit=0), 'yellow')}"
    )
    _render_item_type(item)
    _render_behavioral_hotspot_note(item)

    detail = _render_issue_detail(
        item, single_item=single_item, header_showed_plan=header_showed_plan,
    )
    _render_score_impact(item, dim_scores, potentials)
    _render_auto_fix_batch_hint(item, issues_scoped)
    if explain:
        _render_item_explain(item, detail, confidence, dim_scores)


def _item_label(item: dict, idx: int, total: int, command_name: str = "next") -> str:
    queue_pos = item.get("queue_position")
    if queue_pos and total > 1:
        return f"  [#{queue_pos}]"
    if total > 1:
        return f"  [{idx + 1}/{total}]"
    location = "queue" if command_name == "next" else command_name
    pos_str = f"  (#{ queue_pos} in {location})" if queue_pos else ""
    noun = "Next item" if command_name == "next" else f"{command_name.capitalize()} item"
    return f"  {noun}{pos_str}"


def _render_cluster_steps(steps: list) -> None:
    print(colorize("  │", "cyan"))
    print(colorize("  │ Steps:", "cyan"))
    for idx, step in enumerate(steps, 1):
        done = isinstance(step, dict) and step.get("done", False)
        marker = "[x]" if done else "[ ]"
        print(colorize(f"  │   {idx}. {marker} {step_text(step)}", "cyan"))


def _render_cluster_drill_header(
    *,
    items: list[dict],
    plan: dict,
    cluster_name: str,
    drill_total: int | None = None,
) -> bool:
    clusters = coerce_mapping(plan.get("clusters"))
    cluster_data = clusters.get(cluster_name, {})
    # The denominator is the drill *view* size, threaded in by the command as
    # the pre-slice queue total: the view deliberately keeps plan-level items
    # (workflow/triage/subjective) that are not cluster members, so counting
    # only ``issue_ids`` rendered impossible claims like "2 of 1 remaining".
    # Direct callers without a threaded total fall back to membership size.
    total = (
        drill_total
        if drill_total is not None
        else len(coerce_sequence(cluster_data.get("issue_ids")))
    )
    desc = cluster_data.get("description") or ""
    print(colorize(f"\n  ┌─ Cluster: {cluster_name} ({len(items)} of {total} remaining) ─┐", "cyan"))
    if desc:
        print(colorize(f"  │ {desc}", "cyan"))
    steps = coerce_sequence(cluster_data.get("action_steps"))
    if steps:
        _render_cluster_steps(steps)
    print(colorize("  └" + "─" * 60 + "┘", "cyan"))
    print(colorize("  Back to full queue: amussis next", "dim"))
    if steps:
        quoted_cluster = quote_shell_arg(cluster_name)
        print(colorize(f"  Step detail: amussis plan cluster show {quoted_cluster}", "dim"))
        print(colorize(f"  Mark step done: amussis plan cluster update {quoted_cluster} --done-step N", "dim"))
    return bool(steps)


def _render_terminal_item_list(
    items: list[dict],
    dim_scores: dict,
    issues_scoped: dict,
    *,
    explain: bool,
    potentials: dict | None,
    header_showed_plan: bool,
    is_cluster_drill: bool,
    command_name: str,
) -> None:
    for idx, item in enumerate(items):
        if idx > 0:
            print()
        if is_cluster_drill and idx > 0:
            _render_compact_item(item, idx, len(items))
            continue
        label = _item_label(item, idx, len(items), command_name)
        print(colorize(label, "bold"))
        _render_item(
            item, dim_scores, issues_scoped, explain=explain, potentials=potentials,
            single_item=len(items) == 1,
            header_showed_plan=header_showed_plan,
        )


def render_terminal_items(
    items: list[dict],
    dim_scores: dict,
    issues_scoped: dict,
    *,
    group: str,
    explain: bool,
    potentials: dict | None = None,
    plan: dict | None = None,
    cluster_filter: str | None = None,
    drill_total: int | None = None,
    command_name: str = "next",
) -> None:
    # ``cluster_filter`` is the resolved selection, threaded in by the
    # command (``--cluster`` or the plan's active cluster for plain ``next``;
    # ``None`` for a ``--scope`` selection).  The renderer never falls back to
    # ``plan["active_cluster"]``: that re-read is what rendered a fabricated
    # drill header ("2 of 1 remaining", ``[2/2]`` for non-members) whenever
    # the selection resolved to no cluster focus.
    header_showed_plan = False
    effective_cluster = cluster_filter
    if effective_cluster and plan:
        header_showed_plan = _render_cluster_drill_header(
            items=items,
            plan=plan,
            cluster_name=effective_cluster,
            drill_total=drill_total,
        )

    if group != "item":
        _render_grouped(items, group)
        return

    is_cluster_drill = len(items) > 1 and bool(effective_cluster)
    _render_terminal_item_list(
        items,
        dim_scores,
        issues_scoped,
        explain=explain,
        potentials=potentials,
        header_showed_plan=header_showed_plan,
        is_cluster_drill=is_cluster_drill,
        command_name=command_name,
    )


__all__ = [
    "render_terminal_items",
]
