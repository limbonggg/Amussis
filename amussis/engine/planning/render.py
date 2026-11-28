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
from amussis.engine._state.schema import work_items_of
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine.planning.queue_policy import (
    build_backlog_queue,
    build_execution_queue,
)
from amussis.engine.planning.render_items import (
    plan_item_sections as _plan_item_sections_core,
)
from amussis.engine.planning.render_items import (
    render_queue_item_sections as _render_queue_item_sections,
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
from amussis.state_scoring import score_snapshot


def _plan_header(state: PlanState, stats: dict) -> list[str]:
    """Build the plan header: title, score line, and codebase metrics."""
    scores = score_snapshot(state)
    # The aggregates are display-rounded where the engine writes them, but a
    # legacy or hand-edited state stores the raw float, and this header is the
    # plan's only score line. Round defensively: it is idempotent, and a stored
    # 99.96 cannot print "100.0" here.
    overall_score = scores.overall
    objective_score = scores.objective
    strict_score = scores.strict

    if (
        overall_score is not None
        and objective_score is not None
        and strict_score is not None
    ):
        header_score = (
            f"**Health:** overall {display_score(overall_score):.1f}/100 | "
            f"objective {display_score(objective_score):.1f}/100 | "
            f"strict {display_score(strict_score):.1f}/100"
        )
    elif overall_score is not None:
        header_score = f"**Score: {display_score(overall_score):.1f}/100**"
    else:
        header_score = "**Scores unavailable**"

    # ``codebase_metrics`` and ``stats`` are persisted input: every count here
    # can be a string, null, or a container. A count that is not a number reads
    # as 0 rather than raising or printing raw JSON in the header.
    metrics = coerce_mapping(state.get("codebase_metrics"))
    total_files = sum(
        int(coerce_number(coerce_mapping(metric).get("total_files"), default=0.0))
        for metric in metrics.values()
    )
    total_loc = sum(
        int(coerce_number(coerce_mapping(metric).get("total_loc"), default=0.0))
        for metric in metrics.values()
    )
    total_dirs = sum(
        int(coerce_number(coerce_mapping(metric).get("total_directories"), default=0.0))
        for metric in metrics.values()
    )

    counts = {
        key: int(coerce_number(stats.get(key), default=0.0))
        for key in ("open", "fixed", "wontfix", "auto_resolved", "deferred", "triaged_out")
    }
    deferred_total = counts["deferred"] + counts["triaged_out"]
    deferred_segment = f" | {deferred_total} deferred" if deferred_total else ""
    lines = [
        f"# Amussis Plan — {date.today().isoformat()}",
        "",
        f"{header_score} | "
        f"{counts['open']} open | "
        f"{counts['fixed']} fixed | "
        f"{counts['wontfix']} wontfix | "
        f"{counts['auto_resolved']} auto-resolved"
        f"{deferred_segment}",
        "",
    ]

    if total_files:
        loc_str = (
            f"{total_loc:,}"
            if total_loc < LOC_COMPACT_THRESHOLD
            else f"{total_loc // 1000}K"
        )
        lines.append(
            f"\n{total_files} files · {loc_str} LOC · {total_dirs} directories\n"
        )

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
    # Counts read ``n/a`` when unreadable: "0 checks" / "0 issues" would claim
    # the dimension was measured and came back empty.
    checks_cell = format_count_cell(ds.get("checks")) if show_checks else "—"
    issues_cell = format_count_cell(ds.get("failing"))
    # Bold on the *displayed* score: a stored 92.96 prints "93.0", and flagging
    # it as below-93 while the cell says 93.0 is the same number disagreeing
    # with its own emphasis.
    bold = "**" if score_val is not None and display_score(score_val) < 93 else ""
    return (
        f"| {bold}{name}{bold} | T{tier} | {checks_cell} | {issues_cell} | "
        f"{format_percent_cell(score_val)} | {format_percent_cell(strict_val)} | {action} |"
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
    static_names: set[str] = set()
    rendered_names: set[str] = set()
    subjective_display_names = {
        display.lower() for display in DISPLAY_NAMES.values()
    }

    def _looks_subjective(name: str, data: dict) -> bool:
        detectors = coerce_mapping(data.get("detectors"))
        if "subjective_assessment" in detectors:
            return True
        lowered = name.strip().lower()
        return lowered in subjective_display_names or lowered.startswith("elegance")

    for dim in DIMENSIONS:
        ds = dim_scores.get(dim.name)
        if not ds:
            continue
        static_names.add(dim.name)
        rendered_names.add(dim.name)
        lines.append(_plan_dimension_row(dim.name, ds, tier=dim.tier, action=dimension_action_type(dim.name, state=state)))

    from amussis.engine.planning.dimension_rows import scorecard_dimension_rows

    scorecard_rows = scorecard_dimension_rows(state)
    scorecard_subjective_rows = [
        (name, ds) for name, ds in scorecard_rows if _looks_subjective(name, ds)
    ]
    scorecard_subjective_names = {name for name, _ in scorecard_subjective_rows}

    # Show custom dimensions not present in scorecard.png in the main table.
    custom_non_subjective_rows: list[tuple[str, dict]] = []
    for name, ds in sorted(dim_scores.items(), key=lambda item: str(item[0]).lower()):
        if name in rendered_names or not isinstance(ds, dict):
            continue
        if _looks_subjective(name, ds):
            continue
        custom_non_subjective_rows.append((name, ds))
        rendered_names.add(name)

    for name, ds in custom_non_subjective_rows:
        tier = int(coerce_number(ds.get("tier"), default=3.0)) or 3
        lines.append(
            _plan_dimension_row(name, ds, tier=tier, action=dimension_action_type(name, state=state))
        )

    extra_subjective_rows = [
        (name, ds)
        for name, ds in sorted(
            dim_scores.items(), key=lambda item: str(item[0]).lower()
        )
        if (
            isinstance(ds, dict)
            and name not in scorecard_subjective_names
            and name.strip().lower() not in subjective_display_names
            and name.strip().lower() not in {"elegance", "elegance (combined)"}
            and _looks_subjective(name, ds)
        )
    ]
    subjective_rows = [*scorecard_subjective_rows, *extra_subjective_rows]

    if subjective_rows:
        lines.append("| **Subjective Measures (matches scorecard.png)** | | | | | | |")
        for name, ds in subjective_rows:
            tier = int(coerce_number(ds.get("tier"), default=4.0)) or 4
            lines.append(
                _plan_dimension_row(name, ds, tier=tier, action="review", show_checks=False)
            )

    lines.append("")
    return lines


def _plan_item_sections(
    issues: dict,
    *,
    state: PlanState | None = None,
    plan: dict | None = None,
) -> list[str]:
    """Build per-file sections from the shared work-queue backend."""
    return _plan_item_sections_core(issues, state=state, plan=plan)


def _backlog_item_section(items: list[dict]) -> list[str]:
    """Render backlog items as a dedicated markdown section."""
    if not items:
        return []
    lines = ["---", f"## Backlog ({len(items)})", ""]
    lines.extend(_render_queue_item_sections(items, include_header=False))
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


def generate_plan_md(state: PlanState, plan: dict | None = None) -> str:
    """Generate a prioritized markdown plan from state.

    When *plan* is provided (or auto-loaded from disk), user-ordered
    items, clusters, skipped, and superseded sections are rendered.
    When no plan exists, output is identical to the previous behavior.
    """
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    stats = coerce_mapping(state.get("stats"))

    # Auto-load plan if not provided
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

    has_plan = bool(
        plan
        and (
            plan.get("queue_order")
            or plan.get("skipped")
            or plan.get("clusters")
        )
    )

    lines = _plan_header(state, stats)
    lines.extend(_plan_dimension_table(state))
    lines.extend(_summary_lines(stats))

    if has_plan:
        execution_queue = build_execution_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                plan=plan,
            ),
        )
        execution_items = execution_queue.get("items", [])
        lines.extend(_plan_user_ordered_section(execution_items, plan))
        lines.extend(_plan_item_sections(issues, state=state, plan=plan))

        backlog_queue = build_backlog_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                plan=plan,
            ),
        )
        backlog_items = _untracked_backlog_items(
            backlog_queue.get("items", []), execution_items
        )
        lines.extend(_backlog_item_section(backlog_items))

        all_items = [*execution_items, *backlog_items]
        lines.extend(_plan_skipped_section(all_items, plan))
        lines.extend(_plan_superseded_section(plan))
    else:
        # Plan honesty: even without a living plan, every stored open ID must
        # be reachable. The execution partition alone drops backlog items
        # (e.g. unassessed subjective review requests); render the backlog
        # partition beside them instead of silently selecting a subset.
        execution_queue = build_execution_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                plan=None,
            ),
        )
        execution_items = execution_queue.get("items", [])
        lines.extend(_plan_item_sections(issues, state=state))

        backlog_queue = build_backlog_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                plan=None,
            ),
        )
        backlog_items = _untracked_backlog_items(
            backlog_queue.get("items", []), execution_items
        )
        lines.extend(_backlog_item_section(backlog_items))

    lines.extend(_addressed_section(issues))

    return "\n".join(lines)
