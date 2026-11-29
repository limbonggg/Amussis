"""Option model for the `next` command."""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from amussis.base.exception_sets import UsageError


@dataclass(frozen=True)
class NextOptions:
    """All user-facing options for the ``next`` command, extracted once."""

    count: int = 1
    scope: str | None = None
    status: str = "open"
    group: str = "item"
    explain: bool = False
    cluster: str | None = None
    include_skipped: bool = False
    output_file: str | None = None
    output_format: str = "terminal"

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> NextOptions:
        """Build from argparse args, applying defaults for missing attrs."""
        return cls(
            count=_validated_count(getattr(args, "count", None)),
            scope=getattr(args, "scope", None),
            status=getattr(args, "status", "open"),
            group=getattr(args, "group", "item"),
            explain=bool(getattr(args, "explain", False)),
            cluster=getattr(args, "cluster", None),
            include_skipped=bool(getattr(args, "include_skipped", False)),
            output_file=getattr(args, "output", None),
            output_format=getattr(args, "format", "terminal"),
        )


def _validated_count(raw: object) -> int:
    """Coerce ``--count`` to a positive page size, or refuse it.

    The old expression was ``getattr(args, "count", 1) or 1``, which conflated
    two very different inputs: ``0`` silently became ``1`` (asking for nothing
    rendered a full item), and a negative survived into
    ``visible[:opts.count]`` — a *suffix* slice. ``next --count -5`` on a queue
    of one therefore sliced the queue down to nothing and the renderer reported
    "Queue cleared!" with a finalize-your-score footer: exit 0, and a completion
    claim the queue never earned.

    A page size is a count, so it is bounded below by 1 — the same contract
    ``plan cluster show --limit`` and ``show --top`` enforce. Refusing here
    covers ``backlog`` too: it renders through the same
    ``build_and_render_queue`` and the same option model, so the flag it shares
    with ``next`` now behaves identically in both commands.
    """
    if raw is None:
        return 1
    count = int(raw)
    if count < 1:
        raise UsageError(
            f"--count must be at least 1 (got {count}).\n"
            "  Pass a positive number of items to show, or omit --count "
            "for the default of 1."
        )
    return count


__all__ = ["NextOptions"]
