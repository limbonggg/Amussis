"""Terminal rendering helpers for resolve command flows."""

from __future__ import annotations

import argparse
import logging

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import load_config
from amussis.base.enums import Status
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.git_context import detect_git_context
from amussis.base.output.terminal import colorize, safe_display
from amussis.state_io import work_items_of
from amussis.engine.plan_state import get_uncommitted_issues, suggest_commit_message
from amussis.app.commands.helpers.guardrails import print_triage_state_line


def _print_resolve_summary(
    *, status: str, all_resolved: list[str], reattributed_count: int = 0
) -> None:
    if reattributed_count:
        print(
            colorize(
                f"\nRe-attributed {reattributed_count} auto-resolved issue(s) as fixed",
                "green",
            )
        )
    verb = "Reopened" if status == Status.OPEN else "Resolved"
    print(colorize(f"\n{verb} {len(all_resolved)} issue(s) as {status}:", "green"))
    for fid in all_resolved[:20]:
        print(f"  {fid}")
    if len(all_resolved) > 20:
        print(f"  ... and {len(all_resolved) - 20} more")


def _subjective_stale_dimensions(
    work_items: dict, state: dict, all_resolved: list[str]
) -> list[str]:
    assessments = coerce_mapping(state.get("subjective_assessments"))
    dims = {
        str(
            coerce_mapping(work_items.get(fid, {}).get("detail")).get("dimension", "")
        ).strip()
        for fid in all_resolved
        if work_items.get(fid, {}).get("detector") == "review"
    }
    return sorted(dim for dim in dims if dim and dim in assessments)


def _print_subjective_reset_lines(stale_dims: list[str], shown: str) -> None:
    print(
        colorize(
            f"  Subjective scores unchanged — re-run review for updated scores: {shown}",
            "yellow",
        )
    )
    print(
        colorize(
            "  Next subjective step: "
            + (
                "`amussis review --prepare --dimensions "
                f"{','.join(safe_display(dim) for dim in stale_dims)} "
                "--force-review-rerun`"
            ),
            "dim",
        )
    )


def _print_subjective_reset_hint(
    *,
    args: argparse.Namespace,
    state: dict,
    all_resolved: list[str],
    prev_subjective_scores: dict[str, float],
) -> None:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    has_review = any(
        work_items.get(fid, {}).get("detector") == "review"
        for fid in all_resolved
    )
    if not has_review or not state.get("subjective_assessments"):
        return

    stale_dims = _subjective_stale_dimensions(work_items, state, all_resolved)
    if not stale_dims:
        return

    shown_names = [safe_display(dim) for dim in stale_dims]
    shown = ", ".join(shown_names[:3])
    if len(stale_dims) > 3:
        shown = f"{shown}, +{len(stale_dims) - 3} more"
    _print_subjective_reset_lines(stale_dims, shown)


def _render_uncommitted_block(uncommitted: list[str], just_resolved: list[str]) -> None:
    """Print the uncommitted issues section."""
    count = len(uncommitted)
    just_set = set(just_resolved)
    print(f"\n  Uncommitted work ({count} resolved issue{'s' if count != 1 else ''}):")
    for fid in uncommitted[:5]:
        marker = colorize("●", "green") if fid in just_set else "○"
        tag = "  (just now)" if fid in just_set else ""
        print(f"    {marker} {fid}{tag}")
    if count > 5:
        print(f"    ... and {count - 5} more")


def _render_committed_block(commit_log: list[dict]) -> None:
    """Print the already-committed section (last 3 commits)."""
    if not commit_log:
        return
    committed_count = sum(len(coerce_sequence(r.get("issue_ids"))) for r in commit_log)
    nc = len(commit_log)
    print(f"\n  Already committed ({nc} commit{'s' if nc != 1 else ''}, {committed_count} issue{'s' if committed_count != 1 else ''}):")
    for record in commit_log[-3:]:
        sha = record.get("sha", "?")[:7]
        note = record.get("note", "")
        fc = len(coerce_sequence(record.get("issue_ids")))
        note_str = f' — "{note}"' if note else ""
        print(f"    {sha}{note_str} ({fc} issue{'s' if fc != 1 else ''})")


def _render_commit_tracking(
    plan: dict,
    uncommitted: list[str],
    just_resolved: list[str],
    config: dict,
    git,
) -> None:
    pr_number = config.get("commit_pr", 0)
    print(colorize("\n  ── Commit Tracking ──────────────────────────", "dim"))
    print(f"  Branch: {git.branch or '?'}    HEAD: {git.head_sha or '?'}")
    if pr_number:
        print(f"  PR: #{pr_number}")

    _render_uncommitted_block(uncommitted, just_resolved)
    _render_committed_block(coerce_sequence(plan.get("commit_log")))

    template = config.get(
        "commit_message_template",
        "amussis: {status} {count} issue(s) — {summary}",
    )
    msg = suggest_commit_message(plan, template)
    if msg:
        print("\n  Suggested commit message:")
        print(colorize(f'    "{msg}"', "cyan"))

    print(colorize("\n  After committing → `amussis plan commit-log record`", "dim"))
    print(colorize("  ─────────────────────────────────────────────", "dim"))


def render_commit_guidance(
    state: dict,
    plan: dict | None,
    just_resolved: list[str],
    status: str,
) -> None:
    """Show commit tracking guidance after a resolve."""
    if status != Status.FIXED or plan is None:
        return

    try:
        config = load_config()
        if not config.get("commit_tracking_enabled", True):
            return

        git = detect_git_context()
        if not git.available:
            return

        uncommitted = get_uncommitted_issues(plan)
        if not uncommitted:
            return

        _render_commit_tracking(plan, uncommitted, just_resolved, config, git)

    except PLAN_LOAD_EXCEPTIONS:
        logging.getLogger(__name__).debug(
            "commit guidance rendering skipped", exc_info=True,
        )


def _print_next_command(state: dict, plan: dict | None = None) -> str:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    remaining = sum(
        1
        for issue in work_items.values()
        if issue["status"] == Status.OPEN
        and not issue.get("suppressed")
    )
    next_command = "amussis scan"
    if remaining > 0:
        suffix = "s" if remaining != 1 else ""
        print(
            colorize(
                f"\n  {remaining} issue{suffix} remaining — run `amussis next`",
                "dim",
            )
        )
        next_command = "amussis next"
    print_triage_state_line(plan=plan, state=state)
    print(colorize(f"  Next command: `{next_command}`", "dim"))
    print()
    return next_command
