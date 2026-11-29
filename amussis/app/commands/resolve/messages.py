"""User-facing message helpers for resolve command."""

from __future__ import annotations

import argparse
import logging

from amussis.base.output.user_message import print_user_message

from .living_plan import ClusterContext

logger = logging.getLogger(__name__)

_NEXT_TASK_INSTRUCTIONS = (
    "A amussis task was just marked complete. Here's what to do next:\n"
    "\n"
    "1. Run `amussis next` to see the next task in the queue\n"
    "2. Read and understand the issue — explore the relevant files and scope\n"
    "3. Execute the fix thoroughly and verify it works\n"
    "4. Once you're happy with it, commit and push:\n"
    "   `git add -A && git commit -m '<describe the fix>' && git push`\n"
    "5. Record the commit: `amussis plan commit-log record`\n"
    "6. Mark it resolved: `amussis resolve <pattern> --fixed --attest '<what you did>'`"
)


def _hermes_reset_and_instruct(
    *,
    cluster_name: str | None = None,
    cluster_remaining: int = 0,
) -> None:
    """Reset Hermes context and inject next-task instructions via control API."""
    from amussis.app.commands.helpers.transition_messages import (
        _hermes_available,
        _hermes_send_message,
    )

    if not _hermes_available():
        return
    try:
        # Reset conversation to clear stale context from the previous task
        result = _hermes_send_message("/reset", mode="interrupt")
        if not result.get("success"):
            return

        # Build context-aware instructions
        if cluster_name and cluster_remaining > 0:
            instructions = (
                f"A amussis task was just marked complete. You're working through "
                f"cluster '{cluster_name}' — {cluster_remaining} item(s) remaining.\n"
                f"\n"
                f"1. Run `amussis next` to see the next task (focus is on '{cluster_name}')\n"
                f"2. Read the step detail shown under 'Your step(s):' — it has exact file paths and line numbers\n"
                f"3. Execute the fix and verify it works\n"
                f"4. Commit: `git add -A && git commit -m '<describe the fix>' && git push`\n"
                f"5. Record: `amussis plan commit-log record`\n"
                f"6. Resolve: `amussis resolve <pattern> --fixed --attest '<what you did>'`\n"
                f"\nKeep going until the cluster is finished."
            )
        else:
            instructions = _NEXT_TASK_INSTRUCTIONS

        _hermes_send_message(instructions, mode="queue")
    except Exception as exc:
        logger.debug("Hermes next-task injection skipped: %s", exc)


def no_match_message(args: argparse.Namespace) -> str:
    """The sentence shown when a resolve batch matched nothing.

    Returned rather than printed so the caller can raise it: a zero-match
    resolve used to print this and exit 0, which a wrapper checking ``== 0``
    cannot tell apart from a completed fix. ``plan skip`` fixed the same hole
    (#674) and an unknown pattern is filed under exit 2 (reference/cli.md#exit-codes).

    Every pattern is refused at the protected-id guard before this runs, so a
    batch that reaches here has no protected match left; naming the patterns
    that matched nothing is therefore accurate rather than the old "no open
    issues" claim about an existing, held item.
    """
    status_label = "resolved" if args.status == "open" else "open"
    return f"No {status_label} issues matching: {' '.join(args.patterns)}"


def print_fixed_next_user_message(
    *,
    args: argparse.Namespace,
    plan: dict | None,
    next_command: str,
    mid_cluster: bool,
    cluster_ctx: ClusterContext,
) -> None:
    if args.status != "fixed" or plan is None or next_command != "amussis next":
        return

    if mid_cluster:
        print_user_message(
            f"Hey — task done, {cluster_ctx.cluster_remaining} left in"
            f" cluster '{cluster_ctx.cluster_name}'. Run `amussis next`"
            " to pick up the next one. Keep going — don't stop until the"
            " cluster is finished."
        )
    elif cluster_ctx.cluster_completed and cluster_ctx.cluster_name:
        print_user_message(
            f"Hey — nice, you just finished cluster '{cluster_ctx.cluster_name}'."
            " Check the commit tracking above — this is a good time to"
            " commit and push your work. Then run `amussis next` to"
            " pick up your next task."
        )
    else:
        print_user_message(
            "Hey — nice, on to the next one. Run `amussis next`"
            " to pick up your next task. Before moving on, glance at the"
            " commit tracking above — if there's a decent chunk of"
            " uncommitted work, consider whether now's a good time"
            " to commit and push. Otherwise just keep going."
        )

    # Also inject via Hermes control API for a clean context switch
    _hermes_reset_and_instruct(
        cluster_name=cluster_ctx.cluster_name if mid_cluster else None,
        cluster_remaining=cluster_ctx.cluster_remaining if mid_cluster else 0,
    )


__all__ = ["no_match_message", "print_fixed_next_user_message"]
