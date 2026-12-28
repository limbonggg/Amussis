"""Shared row formatting for plan triage display and confirmation output."""

from __future__ import annotations

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.plan_state import cluster_issue_ids


def recurring_pattern_lines(recurring: dict) -> list[str]:
    """Render one line per recurring dimension."""
    lines: list[str] = []
    for dim, info in sorted(recurring.items()):
        resolved_count = len(info["resolved"])
        open_count = len(info["open"])
        label = "potential loop" if open_count >= resolved_count else "root cause unaddressed"
        lines.append(f"    {dim}: {resolved_count} resolved, {open_count} still open — {label}")
    return lines


def cluster_tag_summary(cluster: dict, *, include_manual: bool) -> str:
    """Build display tags for one cluster row."""
    steps = cluster.get("action_steps", [])
    auto = cluster.get("auto", False)
    tags: list[str] = []
    if auto:
        tags.append("auto")
    elif include_manual:
        tags.append("manual")
    tags.append("desc" if cluster.get("description") else "no desc")
    if steps:
        tags.append(f"{len(steps)} steps")
    elif not auto:
        tags.append("no steps")
    return f" [{', '.join(tags)}]"


def active_cluster_row(
    name: str, cluster: dict, *, separator: str, include_manual: bool
) -> str:
    """Render one active cluster row with tags and optional description."""
    count = len(cluster_issue_ids(cluster))
    desc = cluster.get("description") or ""
    desc_str = f"{separator}{safe_display(desc, limit=0)}" if desc else ""
    tags = cluster_tag_summary(cluster, include_manual=include_manual)
    return f"    {safe_display(name, limit=0)}: {count} items{tags}{desc_str}"


def unclustered_issue_rows(
    unclustered: list[str], open_issues: dict
) -> tuple[list[str], str | None]:
    """Render up to ten unclustered issue rows plus an overflow line."""
    rows: list[str] = []
    for issue_id in unclustered[:10]:
        issue = open_issues[issue_id]
        detail = issue.get("detail")
        dim = coerce_mapping(detail).get("dimension", "") if isinstance(detail, dict) else ""
        short = safe_display(short_issue_id(issue_id), limit=0)
        rows.append(
            f"    [{short}] [{safe_display(dim, limit=0)}] "
            f"{safe_display(issue.get('summary', ''), limit=0)}"
        )
    more = f"    ... and {len(unclustered) - 10} more" if len(unclustered) > 10 else None
    return rows, more


def print_unclustered_issue_rows(unclustered: list[str], open_issues: dict) -> None:
    """Print the compact unclustered issue rows and overflow notice."""
    rows, more = unclustered_issue_rows(unclustered, open_issues)
    for row in rows:
        print(row)
    if more:
        print(colorize(more, "dim"))
