"""Markdown plan rendering."""

from __future__ import annotations

from datetime import date

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import (
    LOC_COMPACT_THRESHOLD,
    format_count_cell,
    format_percent_cell,
)
from amussis.base.rounding import display_score
from amussis.base.registry import dimension_action_type
from amussis.engine._scoring.policy.core import DIMENSIONS
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_backlog_queue,
    build_execution_queue,
)
from amussis.engine.planning.render_items import (
    plan_item_sections as _plan_item_sections_core,
)
from amussis.engine.planning.render_items import (
    format_queue_item_sections as _format_queue_item_sections,
)
from amussis.engine.planning.render_sections import (
    addressed_section as _addressed_section,
)
from amussis.engine.planning.render_sections import (
    plan_skipped_section as _plan_skipped_section,
)
from amussis.engine.planning.render_sections import (
    plan_superseded_section as _plan_superseded_section,
)
from amussis.engine.planning.render_sections import (
    plan_user_ordered_section as _plan_user_ordered_section,
)
from amussis.engine.planning.render_sections import (
    summary_lines as _summary_lines,
)
from amussis.engine.planning.types import PlanState
from amussis.engine.work_queue import QueueContext, queue_context
from amussis.engine.state_api import partial_scope_qualification
from amussis.state_scoring import measured_score_snapshot
from amussis.state_score_snapshot import incomplete_scope_qualification


def _partial_scope_note(state: PlanState) -> str | None:
    """Machine/human qualification for a headline fed by incomplete potentials.

    A dirty scoped measurement still publishes numbers; without this note the
    plan header would present them as a complete project measurement. The
    incomplete-only qualification names the scoped basis; otherwise the
    mixed-state helper names every dimension fed by incomplete
    potentials -- marked rows plus fully-abstained dimensions whose
    clean incomplete detector left no row to mark.
    """
    qualification = incomplete_scope_qualification(state)
    if qualification:
        return qualification
    return partial_scope_qualification(state)


def _header_score_line(state: PlanState) -> str:
    scores = measured_score_snapshot(state)
    overall_score = scores.overall
    objective_score = scores.objective
    strict_score = scores.strict
    if (
        overall_score is not None
        and objective_score is not None
        and strict_score is not None
    ):
        return (
            f"**Health:** overall {display_score(overall_score):.1f}/100 | "
            f"objective {display_score(objective_score):.1f}/100 | "
            f"strict {display_score(strict_score):.1f}/100"
        )
    if overall_score is not None:
        return f"**Score: {display_score(overall_score):.1f}/100**"
    return "**Scores unavailable**"


def _metric_total(metrics: dict, key: str) -> int:
    return sum(
        int(coerce_number(coerce_mapping(metric).get(key), default=0.0))
        for metric in metrics.values()
    )


def _header_counts(stats: dict) -> dict[str, int]:
    return {
        key: int(coerce_number(stats.get(key), default=0.0))
        for key in ("open", "fixed", "wontfix", "auto_resolved", "deferred", "triaged_out")
    }


def _codebase_metrics_line(state: PlanState) -> str | None:
    metrics = coerce_mapping(state.get("codebase_metrics"))
    total_files = _metric_total(metrics, "total_files")
    total_loc = _metric_total(metrics, "total_loc")
    total_dirs = _metric_total(metrics, "total_directories")
    if not total_files:
        return None
    loc_str = (
        f"{total_loc:,}"
        if total_loc < LOC_COMPACT_THRESHOLD
        else f"{total_loc // 1000}K"
    )
    return f"\n{total_files} files · {loc_str} LOC · {total_dirs} directories\n"


def _plan_header(state: PlanState, stats: dict) -> list[str]:
    """Build the plan header: title, score line, and codebase metrics."""
    header_score = _header_score_line(state)
    counts = _header_counts(stats)
    deferred_total = counts["deferred"] + counts["triaged_out"]
    deferred_segment = f" | {deferred_total} deferred" if deferred_total else ""
    partial_note = _partial_scope_note(state)
    partial_segment = f" · Partial scope: {partial_note}" if partial_note else ""
    lines = [
        f"# Amussis Plan — {date.today().isoformat()}",
        "",
        f"{header_score}{partial_segment} | "
        f"{counts['open']} open | "
        f"{counts['fixed']} fixed | "
        f"{counts['wontfix']} wontfix | "
        f"{counts['auto_resolved']} auto-resolved"
        f"{deferred_segment}",
        "",
    ]
    metrics_line = _codebase_metrics_line(state)
    if metrics_line is not None:
        lines.append(metrics_line)
    return lines


def _plan_dimension_row(
    name: str,
    ds: dict,
    *,
    tier: object,
    action: str,
    show_checks: bool = True,
) -> str:
    """One markdown table row, tolerating unreadable persisted numbers.

    ``dimension_scores`` is persisted input: ``score``/``strict``/``checks`` can
    be a string, ``null``, or a container. A number that cannot be read prints
    as ``n/a`` rather than raising or being rendered as 100 (which would read as
    a clean dimension). Subjective rows have no mechanical check count, so they
    pass ``show_checks=False`` and get the em dash the table always used.
    """
    score_val = coerce_number(ds.get("score"))
    strict_val = coerce_number(ds.get("strict", score_val))
    checks_cell = format_count_cell(ds.get("checks")) if show_checks else "—"
    issues_cell = format_count_cell(ds.get("failing"))
    bold = "**" if score_val is not None and display_score(score_val) < 93 else ""
    if ds.get("partial_scope"):
        action = f"{action} (partial scope)"
    return (
        f"| {bold}{name}{bold} | T{tier} | {checks_cell} | {issues_cell} | "
        f"{format_percent_cell(score_val)} | {format_percent_cell(strict_val)} | {action} |"
    )


def _looks_subjective(
    name: str, data: dict, subjective_display_names: set[str]
) -> bool:
    detectors = coerce_mapping(data.get("detectors"))
    if "subjective_assessment" in detectors:
        return True
    lowered = name.strip().lower()
    return lowered in subjective_display_names or lowered.startswith("elegance")


def _static_dimension_section(
    state: PlanState, dim_scores: dict
) -> tuple[list[str], set[str]]:
    lines: list[str] = []
    names: set[str] = set()
    for dim in DIMENSIONS:
        ds = dim_scores.get(dim.name)
        if not ds:
            continue
        names.add(dim.name)
        lines.append(
            _plan_dimension_row(
                dim.name,
                ds,
                tier=dim.tier,
                action=dimension_action_type(dim.name, state=state),
            )
        )
    return lines, names


def _scorecard_subjective_rows(
    state: PlanState, subjective_display_names: set[str]
) -> list[tuple[str, dict]]:
    from amussis.engine.scorecard.rows import scorecard_dimension_rows

    rows = scorecard_dimension_rows(state)
    return [
        (name, ds)
        for name, ds in rows
        if _looks_subjective(name, ds, subjective_display_names)
    ]


def _custom_non_subjective_rows(
    dim_scores: dict,
    rendered_names: set[str],
    subjective_display_names: set[str],
) -> list[tuple[str, dict]]:
    rows: list[tuple[str, dict]] = []
    for name, ds in sorted(dim_scores.items(), key=lambda item: str(item[0]).lower()):
        if name in rendered_names or not isinstance(ds, dict):
            continue
        if _looks_subjective(name, ds, subjective_display_names):
            continue
        rows.append((name, ds))
        rendered_names.add(name)
    return rows


def _is_extra_subjective_candidate(
    name: str,
    ds: object,
    scorecard_subjective_names: set[str],
    subjective_display_names: set[str],
) -> bool:
    if not isinstance(ds, dict):
        return False
    if name in scorecard_subjective_names:
        return False
    lowered = name.strip().lower()
    if lowered in subjective_display_names or lowered in {
        "elegance",
        "elegance (combined)",
    }:
        return False
    return _looks_subjective(name, ds, subjective_display_names)


def _extra_subjective_rows(
    dim_scores: dict,
    scorecard_subjective_names: set[str],
    subjective_display_names: set[str],
) -> list[tuple[str, dict]]:
    rows: list[tuple[str, dict]] = []
    for name, ds in sorted(dim_scores.items(), key=lambda item: str(item[0]).lower()):
        if _is_extra_subjective_candidate(
            name, ds, scorecard_subjective_names, subjective_display_names
        ):
            rows.append((name, ds))
    return rows


def _append_custom_dimension_rows(
    lines: list[str], rows: list[tuple[str, dict]], state: PlanState
) -> None:
    for name, ds in rows:
        tier = int(coerce_number(ds.get("tier"), default=3.0)) or 3
        lines.append(
            _plan_dimension_row(
                name, ds, tier=tier, action=dimension_action_type(name, state=state)
            )
        )


def _append_subjective_dimension_rows(
    lines: list[str], rows: list[tuple[str, dict]]
) -> None:
    if not rows:
        return
    lines.append("| **Subjective Measures (matches scorecard.png)** | | | | | | |")
    for name, ds in rows:
        tier = int(coerce_number(ds.get("tier"), default=4.0)) or 4
        lines.append(
            _plan_dimension_row(name, ds, tier=tier, action="review", show_checks=False)
        )


def _plan_dimension_table(state: PlanState) -> list[str]:
    """Build the dimension health table rows (empty list when no data)."""
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    if not dim_scores:
        return []

    lines = [
        "## Health by Dimension",
        "",
        "| Dimension | Tier | Checks | Issues | Health | Strict | Action |",
        "|-----------|------|--------|--------|--------|--------|--------|",
    ]
    subjective_display_names = {
        display.lower() for display in DISPLAY_NAMES.values()
    }
    static_lines, rendered_names = _static_dimension_section(state, dim_scores)
    lines.extend(static_lines)
    scorecard_subjective_rows = _scorecard_subjective_rows(
        state, subjective_display_names
    )
    scorecard_subjective_names = {name for name, _ in scorecard_subjective_rows}
    custom_rows = _custom_non_subjective_rows(
        dim_scores, rendered_names, subjective_display_names
    )
    _append_custom_dimension_rows(lines, custom_rows, state)
    extra_subjective_rows = _extra_subjective_rows(
        dim_scores, scorecard_subjective_names, subjective_display_names
    )
    _append_subjective_dimension_rows(
        lines, [*scorecard_subjective_rows, *extra_subjective_rows]
    )
    lines.append("")
    return lines


def _plan_item_sections(
    issues: dict,
    *,
    state: PlanState | None = None,
    plan: dict | None = None,
    context: QueueContext | None = None,
) -> list[str]:
    """Build per-file sections from the shared work-queue backend."""
    return _plan_item_sections_core(issues, state=state, plan=plan, context=context)


def _backlog_item_section(items: list[dict]) -> list[str]:
    """Render backlog items as a dedicated markdown section."""
    if not items:
        return []
    lines = ["---", f"## Backlog ({len(items)})", ""]
    lines.extend(_format_queue_item_sections(items, include_header=False))
    return lines


def _untracked_backlog_items(
    backlog_items: list[dict],
    execution_items: list[dict],
) -> list[dict]:
    """Drop backlog rows the execution partition already rendered.

    ``build_backlog_queue`` excludes execution work, but its pre-plan fallback
    (``items_for_visibility``) substitutes the execution partition whenever a
    plan exists without live queue work and its backlog partition has nothing
    visible — typically a plan whose only content is skips, clusters, or
    synthetic queue items. The renderer then composes the Open Items section
    from that partition and a Backlog section over the same rows, printing
    each row twice. The fallback is load-bearing for the pre-plan queue
    surfaces (a plan-less project has no execution section to show the work
    in), so the exclusion lives here, where both sections are composed.
    """
    rendered_ids = {item.get("id") for item in execution_items}
    return [item for item in backlog_items if item.get("id") not in rendered_ids]


def _resolve_plan(plan: dict | None) -> dict:
    if plan is None:
        try:
            from amussis.engine.plan_state import load_plan
            plan = load_plan()
        except PLAN_LOAD_EXCEPTIONS:
            plan = {}
    if not isinstance(plan, dict):
        plan = {}
    plan.setdefault("queue_order", [])
    plan.setdefault("skipped", {})
    plan.setdefault("clusters", {})
    return plan


def _plan_has_content(plan: dict) -> bool:
    return bool(
        plan.get("queue_order")
        or plan.get("skipped")
        or plan.get("clusters")
    )


def _queue_options(
    plan: dict | None, context: QueueContext
) -> QueueBuildOptions:
    return QueueBuildOptions(
        count=None,
        status="open",
        include_subjective=True,
        plan=plan,
        context=context,
    )


def _execution_items(
    state: PlanState, plan: dict | None, context: QueueContext
) -> list[dict]:
    queue = build_execution_queue(state, options=_queue_options(plan, context))
    return queue.get("items", [])


def _backlog_items(
    state: PlanState, plan: dict | None, context: QueueContext
) -> list[dict]:
    queue = build_backlog_queue(state, options=_queue_options(plan, context))
    return queue.get("items", [])


def _generate_with_plan(
    state: PlanState,
    issues: dict,
    plan: dict,
    queue_ctx: QueueContext,
) -> list[str]:
    execution_items = _execution_items(state, plan, queue_ctx)
    lines: list[str] = []
    lines.extend(_plan_user_ordered_section(execution_items, plan))
    lines.extend(
        _plan_item_sections(issues, state=state, plan=plan, context=queue_ctx)
    )
    backlog_items = _untracked_backlog_items(
        _backlog_items(state, plan, queue_ctx), execution_items
    )
    lines.extend(_backlog_item_section(backlog_items))
    all_items = [*execution_items, *backlog_items]
    lines.extend(_plan_skipped_section(all_items, plan))
    lines.extend(_plan_superseded_section(plan))
    return lines


def _generate_without_plan(
    state: PlanState, issues: dict, queue_ctx: QueueContext
) -> list[str]:
    execution_items = _execution_items(state, None, queue_ctx)
    lines: list[str] = []
    lines.extend(_plan_item_sections(issues, state=state, context=queue_ctx))
    backlog_items = _untracked_backlog_items(
        _backlog_items(state, None, queue_ctx), execution_items
    )
    lines.extend(_backlog_item_section(backlog_items))
    return lines


def generate_plan_md(state: PlanState, plan: dict | None = None) -> str:
    """Generate a prioritized markdown plan from state.

    When *plan* is provided (or auto-loaded from disk), user-ordered
    items, clusters, skipped, and superseded sections are rendered.
    When no plan exists, output is identical to the previous behavior.
    """
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    stats = coerce_mapping(state.get("stats"))
    plan = _resolve_plan(plan)
    has_plan = _plan_has_content(plan)

    lines = _plan_header(state, stats)
    lines.extend(_plan_dimension_table(state))
    lines.extend(_summary_lines(stats))

    # One canonical snapshot for the whole render: every queue build below
    # shares it through the context instead of re-deriving partitions.
    queue_ctx = queue_context(state, plan=plan if has_plan else None)
    if has_plan:
        lines.extend(_generate_with_plan(state, issues, plan, queue_ctx))
    else:
        lines.extend(_generate_without_plan(state, issues, queue_ctx))
    lines.extend(_addressed_section(issues))
    return "\n".join(lines)
