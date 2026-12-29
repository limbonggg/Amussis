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


def _filter_label(
    scope: str | None,
    cluster: str | None,
) -> tuple[str | None, str | None]:
    if scope:
        return f"scope '{scope}'", "scope"
    if cluster:
        return f"cluster '{cluster}'", "cluster"
    return None, None


def _strict_suffix(strict: float | None) -> str:
    return (
        f" Strict score: {display_score_int(float(strict))}/100"
        if strict is not None
        else ""
    )


def _print_status_filter_empty(
    status: str,
    filter_label: str | None,
    filter_name: str | None,
    cluster_reason: str | None,
) -> None:
    if filter_label:
        print(colorize(
            f"\n  No items match {filter_label} with status '{status}'.",
            "green",
        ))
        if filter_name == "cluster" and cluster_reason:
            print(colorize(f"  {cluster_reason}", "dim"))
    else:
        print(colorize(f"\n  No items match status '{status}'.", "green"))


def _print_filtered_empty(
    filter_label: str,
    filter_name: str | None,
    *,
    cluster_reason: str | None,
    cluster_from_arg: bool,
    full_queue_total: int | None,
    command_name: str,
) -> None:
    item_word = "item" if full_queue_total == 1 else "items"
    print(colorize(f"\n  No items match {filter_label}.", "green"))
    if cluster_reason:
        print(colorize(f"  {cluster_reason}", "dim"))
    if not full_queue_total:
        return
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


def _print_page_empty(view_total: int, command_name: str) -> None:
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


def _empty_blocker_message(
    blockers: str,
    strict: float | None,
    target_strict: float | None,
) -> str:
    shown = display_score(float(strict)) if strict is not None else None
    if shown is not None and target_strict is not None:
        gap = round(float(target_strict) - shown, 1)
        if gap > 0:
            return (
                f"{blockers} — the queue is empty, but blocking findings "
                f"must be resolved before target {float(target_strict):.1f} is met. "
                f"Strict score: {display_score_int(shown)}/100"
            )
        return (
            f"Strict score: {display_score_int(shown)}/100 meets "
            f"target {float(target_strict):.1f}, but {blockers} — "
            "the queue is empty."
        )
    if shown is not None:
        return (
            f"{blockers} — the queue is empty, but blocking findings remain. "
            f"Strict score: {display_score_int(shown)}/100"
        )
    return f"{blockers} — the queue is empty, but blocking findings remain."


def _print_empty_blocker_banner(
    open_blockers: int,
    strict: float | None,
    target_strict: float | None,
) -> None:
    verb = "remains" if open_blockers == 1 else "remain"
    blockers = f"{pluralize(open_blockers, 'open blocker')} {verb}"
    message = _empty_blocker_message(blockers, strict, target_strict)
    print(colorize(f"\n  {message}", "yellow"))


def _print_plan_cleared(
    strict: float,
    plan_start_strict: float,
    plan_start_qualification: str | None,
) -> bool:
    frozen_shown = display_score(float(plan_start_strict))
    live_shown = display_score(float(strict))
    delta = format_plan_delta(live_shown, frozen_shown)
    if not delta:
        return False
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


def _print_filter_state_empty(
    status: str,
    filter_label: str | None,
    filter_name: str | None,
    *,
    cluster_reason: str | None,
    cluster_from_arg: bool,
    full_queue_total: int | None,
    command_name: str,
) -> bool:
    if status != Status.OPEN:
        _print_status_filter_empty(status, filter_label, filter_name, cluster_reason)
        return True
    if not filter_label:
        return False
    _print_filtered_empty(
        filter_label,
        filter_name,
        cluster_reason=cluster_reason,
        cluster_from_arg=cluster_from_arg,
        full_queue_total=full_queue_total,
        command_name=command_name,
    )
    return True


def _print_page_or_blocker_empty(
    queue: dict,
    strict: float | None,
    *,
    state: dict | None,
    target_strict: float | None,
    command_name: str,
) -> bool:
    view_total = queue.get("total") or 0
    if view_total:
        _print_page_empty(view_total, command_name)
        return True
    open_blockers = _open_blocker_count(state) if command_name != "backlog" else 0
    if open_blockers > 0:
        _print_empty_blocker_banner(open_blockers, strict, target_strict)
        return True
    return False


def _print_plan_cleared_if_ready(
    strict: float | None,
    plan_start_strict: float | None,
    plan_start_qualification: str | None,
) -> bool:
    if plan_start_strict is None or strict is None:
        return False
    return _print_plan_cleared(strict, plan_start_strict, plan_start_qualification)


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

    filter_label, filter_name = _filter_label(scope, cluster)
    if _print_filter_state_empty(
        status,
        filter_label,
        filter_name,
        cluster_reason=cluster_reason,
        cluster_from_arg=cluster_from_arg,
        full_queue_total=full_queue_total,
        command_name=command_name,
    ):
        return True

    if _print_page_or_blocker_empty(
        queue,
        strict,
        state=state,
        target_strict=target_strict,
        command_name=command_name,
    ):
        return True

    if command_name == "backlog":
        print(colorize(f"\n  No backlog items.{_strict_suffix(strict)}", "green"))
        return True

    if _print_plan_cleared_if_ready(
        strict, plan_start_strict, plan_start_qualification
    ):
        return True

    print(colorize(f"\n  Nothing to do!{_strict_suffix(strict)}", "green"))
    return True


__all__ = [
    "render_phase_context_line",
    "render_queue_explanation",
    "show_empty_queue",
]
