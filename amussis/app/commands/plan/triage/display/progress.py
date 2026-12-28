"""Progress rendering helpers for triage command handlers."""

from __future__ import annotations

from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine.plan_triage import (
    dispositioned_skip_ids,
    triage_coverage,
)
from amussis.base.output.terminal import colorize
from amussis.base.coercions import coerce_mapping
from .primitives import unclustered_issue_ids
from .rows import active_cluster_row, print_unclustered_issue_rows


def _print_progress(plan: dict, open_issues: dict) -> None:
    """Show cluster state and unclustered issues."""
    clusters = coerce_mapping(plan.get("clusters"))
    _print_active_clusters(clusters)
    unclustered = unclustered_issue_ids(
        clusters, open_issues, dispositioned_skip_ids(plan)
    )
    _print_unclustered_issues(plan, open_issues, unclustered)


def _print_active_clusters(clusters: dict[str, dict]) -> None:
    """Print current clusters that contain issues."""
    active_clusters = {
        name: cluster for name, cluster in clusters.items() if cluster_issue_ids(cluster)
    }
    if not active_clusters:
        return
    print(colorize("\n  Current clusters:", "cyan"))
    for name, cluster in active_clusters.items():
        print(active_cluster_row(name, cluster, separator=" - ", include_manual=True))


def _print_unclustered_issues(
    plan: dict,
    open_issues: dict,
    unclustered: list[str],
) -> None:
    """Print unclustered issues summary or all-clustered confirmation."""
    if unclustered:
        print(colorize(f"\n  {len(unclustered)} issues not yet in a cluster:", "yellow"))
        print_unclustered_issue_rows(unclustered, open_issues)
        return
    if open_issues:
        organized, total, _ = triage_coverage(plan, open_review_ids=set(open_issues.keys()))
        print(colorize(f"\n  All {organized}/{total} issues are dispositioned.", "green"))
