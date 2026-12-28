"""Shared triage display primitives used by multiple rendering modules."""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.plan_triage import (
    TRIAGE_CMD_CLUSTER_ENRICH_COMPACT,
    TRIAGE_STAGE_LABELS,
    compute_triage_progress,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)

from amussis.engine.plan_triage import manual_clusters_with_issues
from amussis.engine.plan_triage import unenriched_clusters
from ..validation.organize_rendering import _cluster_ops_since_reflect
from amussis.engine.plan_triage import STAGE_ORDER
from amussis.engine.plan_state import cluster_issue_ids


def unclustered_issue_ids(
    clusters: dict[str, Any], open_issues: dict, skipped_ids: set[str]
) -> list[str]:
    """Return issue IDs neither attached to any cluster nor finally skipped."""
    all_clustered: set[str] = set()
    for cluster in clusters.values():
        all_clustered.update(cluster_issue_ids(cluster))
    return [
        issue_id
        for issue_id in open_issues
        if issue_id not in all_clustered and issue_id not in skipped_ids
    ]


def _print_stage_status(
    stage: Any, current_stage: str | None, labels: dict[str, str]
) -> None:
    label = labels.get(stage.name, stage.name)
    if stage.recorded and stage.confirmed:
        print(colorize(f"    ✓ {label} (confirmed)", "green"))
    elif stage.recorded:
        print(colorize(f"    ✓ {label} (needs confirm)", "yellow"))
    elif stage.name == current_stage:
        print(colorize(f"    → {label} (current)", "yellow"))
    else:
        print(colorize(f"    ○ {label}", "dim"))


def _print_blocked_reason(progress: Any) -> None:
    if not progress.blocked_reason:
        return
    print(colorize(f"\n    {progress.blocked_reason}", "yellow"))
    if progress.next_command:
        print(colorize(f"      Next: {progress.next_command}", "dim"))


def _print_organize_ops(logged: int, needed: int) -> None:
    if logged < needed:
        print(
            colorize(
                f"\n    Organize needs {needed - logged} more cluster op(s) since reflect "
                f"(have {logged}, need {needed}+): plan cluster create/add/update/remove",
                "yellow",
            )
        )
    else:
        print(
            colorize(
                f"\n    Cluster ops since reflect: {logged} (need {needed}+).",
                "green",
            )
        )


def _print_organize_prompt() -> None:
    print(colorize("\n    No manual clusters yet. Next step:", "yellow"))
    print(
        colorize(
            f"      Prompt:  {triage_stage_prompt_command('organize')}",
            "dim",
        )
    )
    print(
        colorize(
            f"      Manual stage command: {triage_manual_stage_command('organize')}",
            "dim",
        )
    )


def _print_organize_gaps(gaps: list[tuple[str, list[str]]]) -> None:
    print(colorize(f"\n    {len(gaps)} cluster(s) need enrichment:", "yellow"))
    for name, missing in gaps:
        print(
            colorize(
                f"      {safe_display(name, limit=0)}: missing {', '.join(missing)}",
                "yellow",
            )
        )
    print(colorize(f"      Fix: {TRIAGE_CMD_CLUSTER_ENRICH_COMPACT}", "dim"))


def _print_organize_progress(
    stages: dict,
    plan: dict,
    *,
    manual_cluster_count: int | None,
) -> None:
    gaps = unenriched_clusters(plan)
    manual = manual_clusters_with_issues(plan)
    # Gate parity: when the caller plumbed the scoped/open-filtered count
    # (the same count the organize gate enforces), use it instead of the
    # unscoped manual list. A plumbed 0 means the gate does not enforce
    # op counts (no open/scoped manuals), so no ops line is shown.
    ops_count = len(manual) if manual_cluster_count is None else manual_cluster_count
    ops = _cluster_ops_since_reflect(plan, stages, ops_count) if ops_count else None
    if ops is not None:
        logged, needed = ops
        _print_organize_ops(logged, needed)
    if not manual:
        _print_organize_prompt()
    elif gaps:
        _print_organize_gaps(gaps)
    else:
        print(colorize(f"\n    All {len(manual)} manual cluster(s) enriched.", "green"))


def print_stage_progress(
    stages: dict,
    plan: dict | None = None,
    *,
    manual_cluster_count: int | None = None,
) -> None:
    """Print the triage-stage progress indicator."""
    print(colorize("  Stages:", "dim"))
    progress = compute_triage_progress(stages)
    stage_labels = dict(TRIAGE_STAGE_LABELS)
    for stage in progress.stages:
        _print_stage_status(stage, progress.current_stage, stage_labels)
    _print_blocked_reason(progress)
    if plan and "reflect" in stages and "organize" not in stages:
        _print_organize_progress(
            stages, plan, manual_cluster_count=manual_cluster_count
        )


def print_cascade_clear_feedback(
    cleared: list[str],
    stages: dict[str, dict[str, Any]],
) -> None:
    """Render confirmation-clearing feedback after stage rewrites."""
    if not cleared:
        return
    print(colorize(f"  Cleared confirmations on: {', '.join(cleared)}", "yellow"))
    next_unconfirmed = next(
        (
            stage
            for stage in STAGE_ORDER
            if stage in stages and not coerce_mapping(stages[stage]).get("confirmed_at")
        ),
        None,
    )
    if next_unconfirmed:
        print(
            colorize(
                f"  Re-confirm with: amussis plan triage --confirm {next_unconfirmed}",
                "dim",
            )
        )

__all__ = [
    "print_cascade_clear_feedback",
    "print_stage_progress",
    "unclustered_issue_ids",
]
