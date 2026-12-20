"""Shared render helpers for ``amussis next`` terminal output."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from amussis.base.enums import Status

if TYPE_CHECKING:
    from amussis.engine.work_queue import QueueSnapshot

from amussis.app.commands.helpers.queue_progress import format_partial_baseline_note, format_plan_delta
from amussis.app.commands.helpers.rendering import (
    CLUSTER_TYPE_LABELS,
    ClusterTypeLabels,
)
from amussis.base.coercions import coerce_sequence
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_score, display_score_int
from amussis.base.shell_quoting import quote_shell_arg
from amussis.state_ops import is_review_defect_work_item
from amussis.engine.scorecard.projection import scorecard_subjective_entries
from amussis.engine.work_queue import group_queue_items, is_auto_fix_item, item_temporal, temporal_label
from amussis.intelligence.integrity import subjective_review_open_breakdown


def scorecard_subjective(
    state: dict,
    dim_scores: dict,
) -> list[dict]:
    """Return scorecard-aligned subjective entries for current dimension scores."""
    if not dim_scores:
        return []
    return scorecard_subjective_entries(
        state,
        dim_scores=dim_scores,
    )


def subjective_coverage_breakdown(
    issues_scoped: dict,
) -> tuple[int, dict[str, int], dict[str, int]]:
    """Return open subjective-review count plus reason and holistic-reason breakdowns."""
    return subjective_review_open_breakdown(issues_scoped)


def is_auto_fix_command(command: str | None) -> bool:
    cmd = (command or "").strip()
    return cmd.startswith("amussis autofix ") and "--dry-run" in cmd


def behavioral_hotspot_multiplier(item: Mapping[str, Any]) -> float | None:
    """Boosted ``behavioral_hotspot`` stamp, or ``None`` when unboosted.

    The queue stamps the key only above 1.0 (see
    ``engine._work_queue.ranking.enrich_with_impact``); anything else —
    absent, neutral, bool, or non-numeric — carries no boost to explain.
    """
    multiplier = item.get("behavioral_hotspot")
    if isinstance(multiplier, bool) or not isinstance(multiplier, (int, float)):
        return None
    if multiplier <= 1.0:
        return None
    return float(multiplier)


def behavioral_hotspot_tag(item: Mapping[str, Any]) -> str:
    """Inline marker for one-line surfaces (grouped view, cluster drills)."""
    multiplier = behavioral_hotspot_multiplier(item)
    if multiplier is None:
        return ""
    return f" [hotspot {multiplier:.2f}x]"


def behavioral_hotspot_note(
    item: Mapping[str, Any], *, colorize_fn=colorize
) -> None:
    """Explain a behavioral-hotspot boost on the full issue-item card."""
    multiplier = behavioral_hotspot_multiplier(item)
    if multiplier is None:
        return
    print(
        colorize_fn(
            f"  Behavioral hotspot: frequently-changed file with several "
            f"open findings ({multiplier:.2f}x priority)",
            "dim",
        )
    )


def effort_tag(item: dict) -> str:
    """Return a short effort/type tag for a queue item."""
    if is_review_defect_work_item(item):
        return "[review]"
    if is_auto_fix_item(item):
        return "[auto]"
    return ""


def render_grouped(items: list[dict], group: str) -> None:
    grouped = group_queue_items(items, group)
    for key, grouped_items in grouped.items():
        print(colorize(f"\n  {key} ({len(grouped_items)})", "cyan"))
        for item in grouped_items:
            confidence = item.get("confidence", "medium")
            tag = effort_tag(item)
            tag_str = f" {tag}" if tag else ""
            print(
                f"    [{confidence}]{tag_str} "
                f"{safe_display(item.get('summary', ''), limit=0)}"
                f"{behavioral_hotspot_tag(item)}"
            )


def _cluster_type_label(cluster_name: str, action_type: str) -> str:
    if cluster_name in CLUSTER_TYPE_LABELS.cluster_names:
        return CLUSTER_TYPE_LABELS.cluster_names[cluster_name]
    return CLUSTER_TYPE_LABELS.action_types.get(action_type, "Grouped task")


def _render_cluster_files(members: list[dict]) -> None:
    file_counts = Counter(m.get("file", "?") for m in members)
    if len(file_counts) <= 5:
        print(colorize("\n  Files:", "dim"))
        for filename, count in file_counts.most_common():
            print(f"    {safe_display(filename, limit=0)} ({count})")
        return

    print(colorize(f"\n  Spread across {len(file_counts)} files:", "dim"))
    for filename, count in file_counts.most_common(3):
        print(f"    {safe_display(filename, limit=0)} ({count})")
    remaining = len(file_counts) - 3
    print(colorize(f"    ... and {remaining} more files", "dim"))


def _render_cluster_sample(members: list[dict]) -> None:
    print(colorize("\n  Sample:", "dim"))
    for member in members[:3]:
        summary = member.get("summary") or member.get("id", "")
        print(
            f"    - {safe_display(summary, limit=0)}"
            f"{behavioral_hotspot_tag(member)}"
        )
    if len(members) > 3:
        print(colorize(f"    ... and {len(members) - 3} more", "dim"))


def cluster_action_commands(cluster_name: str) -> dict[str, str]:
    """Return semantic cluster action commands independent of terminal labels."""
    quoted_name = quote_shell_arg(cluster_name)
    return {
        "resolve_all": (
            f"amussis plan resolve {quoted_name} "
            '--note "<what you did>" --confirm'
        ),
        "drill_in": f"amussis next --cluster {quoted_name} --count 10",
        "focus": f"amussis plan focus {quoted_name}",
        "skip": f"amussis plan skip {quoted_name}",
    }


def _render_optional_cluster_commands(cluster_name: str) -> None:
    commands = cluster_action_commands(cluster_name)
    print(colorize(f"\n  Skip:          {commands['skip']}", "dim"))
    print(colorize(f"  Drill in:      {commands['drill_in']}", "dim"))
    print(colorize(f"  Focus:         {commands['focus']}", "dim"))
    print(
        colorize(
            f"  Resolve all:   {commands['resolve_all']}",
            "dim",
        )
    )


def _render_required_cluster_commands(cluster_name: str) -> None:
    commands = cluster_action_commands(cluster_name)
    print(
        colorize(
            f"\n  Resolve all:   {commands['resolve_all']}",
            "dim",
        )
    )
    print(colorize(f"  Focus:         {commands['focus']}", "dim"))
    print(colorize(f"  Drill in:      {commands['drill_in']}", "dim"))
    print(colorize(f"  Skip cluster:  {commands['skip']}", "dim"))


def _step_display_text(step: str | dict) -> str:
    """Extract display text from an action step (string or dict with title)."""
    if isinstance(step, dict):
        return step.get("title", str(step))
    return str(step)


def _cluster_header_bits(item: dict) -> tuple[str, str, str, list[dict]]:
    cluster_name = item.get("id", "")
    action_type = item.get("action_type", "manual_fix")
    action_steps = coerce_sequence(item.get("action_steps"))
    done_count = sum(1 for s in action_steps if isinstance(s, dict) and s.get("done"))
    step_badge = f" [{done_count}/{len(action_steps)} steps done]" if action_steps else ""
    optional_tag = " — optional" if item.get("cluster_optional") else ""
    type_label = _cluster_type_label(cluster_name, action_type)
    return cluster_name, type_label, f"{step_badge}{optional_tag}", action_steps


def _render_cluster_steps(action_steps: list[dict]) -> None:
    if not action_steps:
        return
    show_count = min(3, len(action_steps))
    for i, step in enumerate(action_steps[:show_count], 1):
        marker = "[x]" if isinstance(step, dict) and step.get("done") else "[ ]"
        print(colorize(f"    {i}. {marker} {_step_display_text(step)}", "dim"))
    remaining = len(action_steps) - show_count
    if remaining > 0:
        print(colorize(f"    ... and {remaining} more — drill in to view all", "dim"))


def _render_cluster_priority(dep_order: object) -> None:
    if isinstance(dep_order, int) and not isinstance(dep_order, bool) and dep_order <= 2:
        print(
            colorize(
                f"  Dependency order: {dep_order} "
                "(informational; queue order unchanged)",
                "cyan",
            )
        )


def _render_cluster_primary_action(item: dict) -> None:
    autofix_hint = item.get("autofix_hint")
    primary_command = item.get("primary_command")
    if autofix_hint:
        print(colorize(f"\n  Try auto first: {autofix_hint}", "cyan"))
        print(colorize("  If auto finds 0, drill into individual issues:", "dim"))
    if primary_command:
        print(colorize(f"  Action: {primary_command}", "cyan"))


def render_cluster_item(item: dict) -> None:
    """Render an auto-cluster task card."""
    member_count = int(item.get("member_count", 0))
    is_optional = bool(item.get("cluster_optional"))
    cluster_name, type_label, suffix, action_steps = _cluster_header_bits(item)
    print(colorize(f"  ({type_label}, {member_count} issues{suffix})", "bold"))
    print(colorize("  " + "─" * 60, "dim"))
    print(f"  {colorize(safe_display(item.get('summary', ''), limit=0), 'yellow')}")

    _render_cluster_steps(action_steps)
    _render_cluster_priority(item.get("dependency_order"))

    members = item.get("members", [])
    if members:
        _render_cluster_files(members)
        _render_cluster_sample(members)

    _render_cluster_primary_action(item)

    if is_optional:
        _render_optional_cluster_commands(cluster_name)
        return

    _render_required_cluster_commands(cluster_name)


def render_queue_explanation(
    snapshot: QueueSnapshot,
    plan: dict | None,
) -> None:
    """Print a queue explanation preamble from the canonical snapshot."""
    from amussis.engine.work_queue import explain_queue

    text = explain_queue(snapshot, plan)
    print(colorize("\n  Queue context:", "cyan"))
    print(colorize(text, "dim"))
    print()

def render_phase_context_line(
    snapshot: QueueSnapshot,
    plan: dict | None,
    *,
    include_why: bool = True,
) -> None:
    """Print the one-line Mode/Why context plain ``next`` used to hide behind --explain.

    Reuses the exact ``explain_queue`` text the --explain block renders --
    the snapshot is already built by the queue context, so nothing is
    recomputed; only the Mode (and Why, when the phase carries one) lines
    surface, as a single ``Phase:`` line.
    """
    from amussis.engine.work_queue import explain_queue

    lines = [
        stripped
        for stripped in (
            line.strip() for line in explain_queue(snapshot, plan).splitlines()
        )
        if stripped
    ]
    if not lines:
        return
    mode = lines[0].removeprefix("Mode:").strip() or lines[0]
    why = ""
    if include_why:
        why = next(
            (
                line.removeprefix("Why:").strip()
                for line in lines[1:]
                if line.startswith("Why:")
            ),
            "",
        )
    suffix = f" \u2014 {why}" if why else ""
    print(colorize(f"  Phase: {mode}{suffix}", "cyan"))


def render_queue_header(
    queue: dict,
    explain: bool,
    *,
    snapshot: QueueSnapshot | None = None,
    plan: dict | None = None,
) -> None:
    """Print the queue header.

    ``queue["total"]`` is the size of the *rendered* view before ``--count``
    truncation — scope and cluster narrowing already applied — and
    ``queue["shown_total"]`` is the page size when truncation happened.  The
    header therefore derives both halves of "N of M" from the queue itself: an
    injected denominator would describe some queue other than the one the
    items came from (the unscoped plan queue once made a 1-item scoped view
    announce "1 of 2").

    The explanation is not part of either count branch: ``--explain`` is a
    request for stdout content, and the truncated "N of M" view is exactly
    when an agent needs the context block it used to lose here.
    """
    total = queue.get("shown_total", queue.get("total", 0))
    available = queue.get("total", 0)
    if available > total:
        print(
            colorize(
                f"\n  Queue: {total} of {available} items", "bold"
            )
        )
    else:
        print(colorize(f"\n  Queue: {total} item{'s' if total != 1 else ''}", "bold"))
        if total > 5:
            print(colorize("  (Skip items only when explicitly requested.)", "dim"))
    if explain and snapshot is not None:
        render_queue_explanation(snapshot, plan)


def show_empty_queue(
    queue: dict,
    strict: float | None,
    *,
    plan_start_strict: float | None = None,
    plan_start_qualification: str | None = None,
    target_strict: float | None = None,
    scope: str | None = None,
    cluster: str | None = None,
    cluster_from_arg: bool = False,
    cluster_reason: str | None = None,
    status: str = "open",
    full_queue_total: int | None = None,
) -> bool:
    del target_strict
    if queue.get("items"):
        return False

    filter_label = None
    filter_name = None
    if scope:
        filter_label = f"scope '{scope}'"
        filter_name = "scope"
    elif cluster:
        filter_label = f"cluster '{cluster}'"
        filter_name = "cluster"

    if status != Status.OPEN:
        if filter_label:
            print(colorize(
                f"\n  No items match {filter_label} with status '{status}'.",
                "green",
            ))
            if filter_name == "cluster" and cluster_reason:
                print(colorize(f"  {cluster_reason}", "dim"))
        else:
            print(colorize(f"\n  No items match status '{status}'.", "green"))
        return True

    if filter_label:
        item_word = "item" if full_queue_total == 1 else "items"
        print(colorize(f"\n  No items match {filter_label}.", "green"))
        if cluster_reason:
            print(colorize(f"  {cluster_reason}", "dim"))
        if not full_queue_total:
            return True
        if filter_name == "cluster":
            continuation = (
                "run `amussis next` without --cluster to continue."
                if cluster_from_arg
                else "run `amussis plan focus --clear`, then `amussis next` to continue."
            )
        else:
            continuation = "run `amussis next` without this scope to continue."
        print(colorize(
            f"  The full queue still has {full_queue_total} {item_word}; "
            f"{continuation}",
            "dim",
        ))
        return True
    view_total = queue.get("total") or 0
    if view_total:
        item_word = "item" if view_total == 1 else "items"
        print(colorize(
            f"\n  Nothing shown: this page is empty, but the queue still has "
            f"{view_total} {item_word}.",
            "yellow",
        ))
        print(colorize(
            "  Pass a positive --count, or omit it, to see them.",
            "dim",
        ))
        return True
    if plan_start_strict is not None and strict is not None:
        frozen_shown = display_score(float(plan_start_strict))
        live_shown = display_score(float(strict))
        delta = format_plan_delta(live_shown, frozen_shown)
        if delta:
            print(colorize("\n  Queue cleared!", "green"))
            print(colorize(
                f"  Frozen plan-start: strict {display_score_int(frozen_shown)} → Live estimate: strict {display_score_int(live_shown)} ({delta})",
                "cyan",
            ))
            if plan_start_qualification:
                print(colorize(
                    format_partial_baseline_note(plan_start_qualification),
                    "yellow",
                ))
            print(colorize(
                "  Run `amussis scan` now to finalize and reveal your updated score.",
                "dim",
            ))
            return True

    suffix = (
        f" Strict score: {display_score_int(float(strict))}/100"
        if strict is not None
        else ""
    )
    print(colorize(f"\n  Nothing to do!{suffix}", "green"))
    return True


def render_compact_item(item: dict, idx: int, total: int) -> None:
    """One-line summary for cluster drill-in items after the first."""
    confidence = item.get("confidence", "medium")
    tag = effort_tag(item)
    tag_str = f" {tag}" if tag else ""
    plan_cluster = item.get("plan_cluster")
    if isinstance(plan_cluster, dict) and (coerce_sequence(plan_cluster.get("action_steps"))):
        tag_str += " [plan]"
    fid = item.get("id", "")
    if "::" in fid:
        short = safe_display(fid.rsplit("::", 1)[-1], limit=0)[:8]
    else:
        short = safe_display(fid, limit=0)
    print(
        f"  [{idx + 1}/{total}] [{confidence}]{tag_str} "
        f"{safe_display(item.get('summary', ''), limit=0)}"
        f"{behavioral_hotspot_tag(item)}"
    )
    print(
        colorize(
            f"         {safe_display(item.get('file', ''), limit=0)}  [{short}]",
            "dim",
        )
    )
    if item.get("kind") in (None, "issue"):
        print(colorize(f"         Temporal: {temporal_label(item_temporal(item))}", "dim"))


__all__ = [
    "CLUSTER_TYPE_LABELS",
    "ClusterTypeLabels",
    "behavioral_hotspot_multiplier",
    "behavioral_hotspot_note",
    "behavioral_hotspot_tag",
    "cluster_action_commands",
    "effort_tag",
    "is_auto_fix_command",
    "render_cluster_item",
    "render_compact_item",
    "render_grouped",
    "render_queue_explanation",
    "render_phase_context_line",
    "render_queue_header",
    "scorecard_subjective",
    "show_empty_queue",
    "subjective_coverage_breakdown",
]
