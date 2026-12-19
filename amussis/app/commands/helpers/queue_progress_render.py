"""Queue progress rendering helpers."""

from __future__ import annotations

from amussis.base.rounding import display_score_int
from amussis.base.shell_quoting import quote_shell_arg


def format_plan_delta(live: float, frozen: float) -> str:
    """Format plan-start vs live delta, or '' if below threshold."""
    if abs(live - frozen) < 0.05:
        return ""
    delta = round(live - frozen, 1)
    return f"{'+' if delta > 0 else ''}{delta:.1f}"


def format_queue_headline(breakdown) -> str:
    """The one-line Queue summary. Same format everywhere.

    Uses the display view (``display_total`` / ``display_plan_ordered``) so a
    focused queue is described by the items it actually lists.
    """
    count = breakdown.display_total
    plan_ordered_count = breakdown.display_plan_ordered
    label = f"Queue: {count} item{'s' if count != 1 else ''}"

    segments: list[str] = []
    if breakdown.workflow > 0:
        segments.append(
            f"{breakdown.workflow} planning step{'s' if breakdown.workflow != 1 else ''}"
        )
    if plan_ordered_count > 0:
        segments.append(f"{plan_ordered_count} planned")
    if getattr(breakdown, "stale_plan_ordered", 0) > 0:
        stale = breakdown.stale_plan_ordered
        segments.append(f"{stale} stale tracked")
    if breakdown.skipped > 0:
        segments.append(f"{breakdown.skipped} skipped")
    if breakdown.subjective > 0:
        segments.append(f"{breakdown.subjective} subjective")
    if segments:
        detail = " \u00b7 ".join(segments)
        return f"{label} ({detail})"
    return label


def format_partial_baseline_note(qualification: str) -> str:
    """One-line caveat for a frozen baseline measured on a partial basis.

    The baseline number and the start-vs-current arithmetic stay as seeded;
    this only stops a scoped baseline from reading as a full-project start
    once the current score is measured completely.
    """
    return (
        f"  Plan-start baseline partial scope: {qualification} — delta is"
        " against a scoped measurement, not a full-project baseline."
    )


def format_queue_block(
    breakdown,
    *,
    frozen_score: float | None = None,
    live_score: float | None = None,
    frozen_qualification: str | None = None,
) -> list[tuple[str, str]]:
    """Full queue block: focus banner + queue line + contextual hints."""
    lines: list[tuple[str, str]] = []

    if breakdown.focus_cluster:
        focus_line = (
            f"  Focus: `{breakdown.focus_cluster}` "
            f"\u2014 {breakdown.focus_cluster_count}/{breakdown.focus_cluster_total}"
            f" items remaining"
        )
        lines.append((focus_line, "cyan"))

    if frozen_score is not None:
        delta_str = format_plan_delta(live_score, frozen_score) if live_score is not None else ""
        if delta_str and live_score is not None:
            lines.append(
                (
                    f"  Score: strict {display_score_int(live_score)}/100 (plan start: {display_score_int(frozen_score)}, {delta_str})",
                    "cyan",
                )
            )
        else:
            lines.append(
                (f"  Score (frozen at plan start): strict {display_score_int(frozen_score)}/100", "cyan")
            )
        if frozen_qualification:
            lines.append((format_partial_baseline_note(frozen_qualification), "yellow"))

    lines.append((f"  {format_queue_headline(breakdown)}", "bold"))

    if getattr(breakdown, "stale_plan_ordered", 0) > 0:
        stale = breakdown.stale_plan_ordered
        noun = "item" if stale == 1 else "items"
        verb = "is" if stale == 1 else "are"
        lines.append(
            (
                f"  Note: {stale} plan-tracked {noun} "
                f"{verb} stale and not part of the live queue.",
                "yellow",
            )
        )

    if breakdown.focus_cluster:
        quoted_focus = quote_shell_arg(breakdown.focus_cluster)
        if getattr(breakdown, "focus_ephemeral", False):
            lines.append(
                (
                    f"  Drill-in is ephemeral (--cluster) — exit by dropping the flag."
                    f" · Cluster details: `amussis next --cluster {quoted_focus} --count 10`",
                    "dim",
                )
            )
        else:
            lines.append(
                (
                    f"  Unfocus: `amussis plan focus --clear`"
                    f" · Cluster details: `amussis next --cluster {quoted_focus} --count 10`",
                    "dim",
                )
            )
    elif (
        breakdown.plan_ordered > 0
        or getattr(breakdown, "stale_plan_ordered", 0) > 0
        or breakdown.skipped > 0
    ):
        lines.append(
            (
                "  Details: `amussis plan queue`"
                " \u00b7 Skip: `amussis plan skip <id>`",
                "dim",
            )
        )
    else:
        lines.append(("  Start planning: `amussis plan`", "dim"))

    return lines


__all__ = [
    "format_partial_baseline_note",
    "format_plan_delta",
    "format_queue_block",
    "format_queue_headline",
]
