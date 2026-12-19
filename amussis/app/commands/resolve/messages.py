"""User-facing message helpers for resolve command."""

from __future__ import annotations

import argparse

from amussis.base.enums import Status
from amussis.base.output.agent_guidance import print_agent_guidance

from .living_plan import ClusterContext


def no_match_message(args: argparse.Namespace) -> str:
    """The sentence shown when a resolve batch matched nothing.

    Returned rather than printed so the caller can raise it: a zero-match
    resolve used to print this and exit 0, which a wrapper checking ``== 0``
    cannot tell apart from a completed fix. ``plan skip`` fixed the same hole
    (#674) and an unknown pattern is filed under exit 2 (docs/reference/cli.md#exit-codes).

    Every pattern is refused at the protected-id guard before this runs, so a
    batch that reaches here has no protected match left; naming the patterns
    that matched nothing is therefore accurate rather than the old "no open
    issues" claim about an existing, held item.
    """
    status_label = "resolved" if args.status == Status.OPEN else "open"
    return f"No {status_label} issues matching: {' '.join(args.patterns)}"


def print_fixed_next_user_message(
    *,
    args: argparse.Namespace,
    plan: dict | None,
    next_command: str,
    mid_cluster: bool,
    cluster_ctx: ClusterContext,
) -> None:
    if args.status != Status.FIXED or plan is None or next_command != "amussis next":
        return

    if mid_cluster:
        print_agent_guidance(
            f"Hey — task done, {cluster_ctx.cluster_remaining} left in"
            f" cluster '{cluster_ctx.cluster_name}'. Run `amussis next`"
            " to pick up the next one. Keep going — don't stop until the"
            " cluster is finished."
        )
    elif cluster_ctx.cluster_completed and cluster_ctx.cluster_name:
        print_agent_guidance(
            f"Hey — nice, you just finished cluster '{cluster_ctx.cluster_name}'."
            " Check the commit tracking above — this is a good time to"
            " commit and push your work. Then run `amussis next` to"
            " pick up your next task."
        )
    else:
        print_agent_guidance(
            "Hey — nice, on to the next one. Run `amussis next`"
            " to pick up your next task. Before moving on, glance at the"
            " commit tracking above — if there's a decent chunk of"
            " uncommitted work, consider whether now's a good time"
            " to commit and push. Otherwise just keep going."
        )


__all__ = ["no_match_message", "print_fixed_next_user_message"]
