"""Queue header, phase line and empty-queue rendering for ``amussis next``.

Split out of :mod:`amussis.app.commands.next.render_support` to keep both
modules small; the facade re-exports these names for existing importers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from amussis.app.commands.helpers.queue_progress import (
    format_partial_baseline_note,
    format_plan_delta,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import colorize
from amussis.base.rounding import display_score, display_score_int
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.state_api import blocking_open_ids
from amussis.state_io import work_items_of
from amussis.state_ops import path_scoped_issues

if TYPE_CHECKING:
    from amussis.engine.work_queue import QueueSnapshot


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


def _open_blocker_count(state: dict | None) -> int:
    if not isinstance(state, dict):
        return 0
    issues_scoped = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))),
        scan_path_of(state),
    )
    return len(blocking_open_ids(issues_scoped))


def show_empty_queue(
    queue: dict,
    strict: float | None,
    *,
    state: dict | None = None,
    plan_start_strict: float | None = None,
    plan_start_qualification: str | None = None,
    target_strict: float | None = None,
    scope: str | None = None,
    cluster: str | None = None,
    cluster_from_arg: bool = False,
    cluster_reason: str | None = None,
    status: str = "open",
    full_queue_total: int | None = None,
    command_name: str = "next",
) -> bool:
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
        surface = "backlog" if command_name == "backlog" else "queue"
        command = "amussis backlog" if command_name == "backlog" else "amussis next"
        if filter_name == "cluster":
            continuation = (
                f"run `{command}` without --cluster to continue."
                if cluster_from_arg
                else f"run `amussis plan focus --clear`, then `{command}` to continue."
            )
        else:
            continuation = f"run `{command}` without this scope to continue."
        print(colorize(
            f"  The full {surface} still has {full_queue_total} {item_word}; "
            f"{continuation}",
            "dim",
        ))
        return True
    view_total = queue.get("total") or 0
    if view_total:
        surface = "backlog" if command_name == "backlog" else "queue"
        item_word = "item" if view_total == 1 else "items"
        print(colorize(
            f"\n  Nothing shown: this page is empty, but the {surface} still has "
            f"{view_total} {item_word}.",
            "yellow",
        ))
        print(colorize(
            "  Pass a positive --count, or omit it, to see them.",
            "dim",
        ))
        return True
    open_blockers = _open_blocker_count(state) if command_name != "backlog" else 0
    if open_blockers > 0:
        verb = "remains" if open_blockers == 1 else "remain"
        blockers = f"{pluralize(open_blockers, 'open blocker')} {verb}"
        shown = display_score(float(strict)) if strict is not None else None
        if shown is not None and target_strict is not None:
            gap = round(float(target_strict) - shown, 1)
            if gap > 0:
                message = (
                    f"{blockers} — the queue is empty, but blocking findings "
                    f"must be resolved before target {float(target_strict):.1f} is met. "
                    f"Strict score: {display_score_int(shown)}/100"
                )
            else:
                message = (
                    f"Strict score: {display_score_int(shown)}/100 meets "
                    f"target {float(target_strict):.1f}, but {blockers} — "
                    "the queue is empty."
                )
        elif shown is not None:
            message = (
                f"{blockers} — the queue is empty, but blocking findings remain. "
                f"Strict score: {display_score_int(shown)}/100"
            )
        else:
            message = f"{blockers} — the queue is empty, but blocking findings remain."
        print(colorize(f"\n  {message}", "yellow"))
        return True
    if command_name == "backlog":
        suffix = (
            f" Strict score: {display_score_int(float(strict))}/100"
            if strict is not None
            else ""
        )
        print(colorize(f"\n  No backlog items.{suffix}", "green"))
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


__all__ = [
    "render_phase_context_line",
    "render_queue_explanation",
    "show_empty_queue",
]
