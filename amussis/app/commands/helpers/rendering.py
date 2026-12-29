"""Reusable CLI rendering snippets for command modules."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.discovery.file_paths import rel
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import colorize
from amussis.base.rounding import display_score


_ACTION_TYPE_LABELS = {
    "auto_fix": "Auto-fixable batch",
    "reorganize": "Reorganize batch",
    "refactor": "Refactor batch",
    "manual_fix": "Grouped task",
}
_CLUSTER_NAME_LABELS = {
    "auto/initial-review": "Initial subjective review",
    "auto/stale-review": "Stale subjective review",
    "auto/under-target-review": "Below-target re-review",
}


@dataclass(frozen=True)
class ClusterTypeLabels:
    action_types: dict[str, str]
    cluster_names: dict[str, str]


CLUSTER_TYPE_LABELS = ClusterTypeLabels(
    action_types=_ACTION_TYPE_LABELS,
    cluster_names=_CLUSTER_NAME_LABELS,
)


def print_agent_plan(
    steps: list[str],
    *,
    next_command: str | None = None,
    header: str = "  AGENT PLAN:",
    plan: dict | None = None,
) -> None:
    """Print a consistent AGENT PLAN block with numbered steps.

    When a living *plan* is active, renders plan focus/progress instead
    of the narrative-derived steps.
    """
    if plan and (plan.get("queue_order") or plan.get("clusters")):
        _print_plan_agent_block(plan, header=header)
        return
    if not steps:
        return
    print(colorize(header, "yellow"))
    for idx, step in enumerate(steps, 1):
        print(colorize(f"  {idx}. {step}", "dim"))
    if next_command:
        print(colorize(f"  Next command: `{next_command}`", "dim"))


def _print_plan_agent_block(plan: dict, *, header: str = "  AGENT PLAN:") -> None:
    """Render the living plan as the agent plan block."""
    active = plan.get("active_cluster")
    queue_order = coerce_sequence(plan.get("queue_order"))
    ordered = len(queue_order)
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    plan_ordered = sum(1 for fid in queue_order if fid not in skipped_ids)
    skipped_in_order = ordered - plan_ordered

    noun = "item" if ordered == 1 else "items"
    detail = (
        f" ({plan_ordered} planned \u00b7 {skipped_in_order} skipped)"
        if skipped_in_order
        else ""
    )
    if active:
        detail += f" \u00b7 focus {active}"

    print(colorize(header, "yellow"))
    print(colorize(f"  Living plan active: {ordered} {noun} ordered{detail}", "dim"))
    print(colorize("  Next command: `amussis next`", "dim"))
    print(colorize("  View plan: `amussis plan`", "dim"))


def print_replacement_groups(
    groups: dict[str, list[tuple[str, str]]],
    *,
    title: str,
    rel_fn: Callable[[str], str] = rel,
) -> None:
    """Print grouped old→new replacement lines by file."""
    if not groups:
        return
    print(colorize(title, "cyan"))
    for filepath, replacements in sorted(groups.items()):
        print(f"    {rel_fn(filepath)}:")
        for old, new in replacements:
            print(f"      {old}  →  {new}")
    print()


def print_ranked_actions(
    actions: list[dict], *, limit: int = 3, plan: dict | None = None
) -> bool:
    """Print the highest-impact narrative actions and return True when shown."""
    ranked = sorted(
        [action for action in actions if int(action.get("count", 0)) > 0],
        key=lambda action: (
            -float(action.get("impact", 0.0)),
            -int(action.get("count", 0)),
            int(action.get("priority", 999)),
        ),
    )
    if not ranked:
        return False
    has_plan = plan and (plan.get("queue_order") or plan.get("clusters"))
    label = "Score context:" if has_plan else "Biggest things impacting score:"
    print(colorize(f"  {label}", "cyan"))
    for action in ranked[:limit]:
        detector = action.get("detector", "unknown")
        count = int(action.get("count", 0))
        cluster_count = action.get("cluster_count")
        if cluster_count:
            print(colorize(f"    - {detector}: {count} open in {cluster_count} cluster(s) — `amussis next`", "dim"))
        else:
            command = action.get("command", "amussis next")
            print(colorize(f"    - {detector}: {count} open — `{command}`", "dim"))
    return True


def _strict_warning_text(strict_target: dict) -> str:
    warning = strict_target.get("warning")
    return warning.strip() if isinstance(warning, str) else ""


def _strict_blocking_count(strict_target: dict) -> int:
    blocking = strict_target.get("blocking_open")
    if isinstance(blocking, int) and not isinstance(blocking, bool) and blocking > 0:
        return blocking
    return 0


def _strict_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _strict_prefix_lines(strict_target: dict) -> tuple[list[tuple[str, str]], int]:
    warning_text = _strict_warning_text(strict_target)
    lines: list[tuple[str, str]] = []
    if warning_text:
        lines.append((f"  * {warning_text}", "yellow"))

    blocking_count = _strict_blocking_count(strict_target)
    warning_mentions_blockers = "blocker" in warning_text.lower()
    if blocking_count and not warning_mentions_blockers:
        lines.append(
            (
                f"  * {pluralize(blocking_count, 'blocker')} still open "
                "(tier 4 or security); resolve or skip before stopping",
                "yellow",
            )
        )
    return lines, blocking_count


def _strict_target_line(
    target_f: float,
    current_f: float,
    gap_f: float,
    blocking_count: int,
) -> tuple[str, str]:
    if gap_f > 0:
        return (
            f"  Strict target: {target_f:.1f}/100 · currently {current_f:.1f}/100 "
            f"({gap_f:.1f} below target)",
            "yellow",
        )
    if blocking_count:
        return (
            f"  Strict target: {target_f:.1f}/100 · currently {current_f:.1f}/100",
            "yellow",
        )
    if gap_f < 0:
        return (
            f"  Strict target: {target_f:.1f}/100 · currently {current_f:.1f}/100 "
            f"({abs(gap_f):.1f} above target)",
            "green",
        )
    return (f"  Strict target: {target_f:.1f}/100 · on target", "green")


def format_strict_target_progress(
    strict_target: dict | None,
) -> tuple[list[tuple[str, str]], float | None, float | None]:
    """Return display lines and numeric values for strict target progress."""
    if not isinstance(strict_target, dict):
        return [], None, None

    lines, blocking_count = _strict_prefix_lines(strict_target)

    target_f = _strict_number(strict_target.get("target"))
    if target_f is None:
        return lines, None, None

    current_f = _strict_number(strict_target.get("current"))
    if current_f is None:
        lines.append(
            (
                f"  Strict target: {target_f:.1f}/100 · current strict score unavailable",
                "dim",
            )
        )
        return lines, target_f, None

    displayed_current = display_score(current_f)
    gap_f = round(target_f - displayed_current, 1)
    lines.append(
        _strict_target_line(target_f, displayed_current, gap_f, blocking_count)
    )
    return lines, target_f, gap_f


def print_strict_target_progress(
    strict_target: dict | None,
) -> tuple[float | None, float | None]:
    """Print strict target progress lines and return (target, gap)."""
    lines, target, gap = format_strict_target_progress(strict_target)
    for message, style in lines:
        print(colorize(message, style))
    return target, gap


__all__ = [
    "CLUSTER_TYPE_LABELS",
    "ClusterTypeLabels",
    "format_strict_target_progress",
    "print_agent_plan",
    "print_strict_target_progress",
    "print_ranked_actions",
    "print_replacement_groups",
]
