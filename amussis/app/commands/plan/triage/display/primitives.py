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

from amussis.engine._plan.triage.review_coverage import manual_clusters_with_issues
from amussis.engine._plan.triage.stages.helpers import unenriched_clusters
from amussis.engine._plan.triage.stage_queue import STAGE_ORDER


def print_stage_progress(stages: dict, plan: dict | None = None) -> None:
    """Print the triage-stage progress indicator."""
    print(colorize("  Stages:", "dim"))
    progress = compute_triage_progress(stages)
    stage_labels = dict(TRIAGE_STAGE_LABELS)
    for stage in progress.stages:
        label = stage_labels.get(stage.name, stage.name)
        if stage.recorded and stage.confirmed:
            print(colorize(f"    ✓ {label} (confirmed)", "green"))
        elif stage.recorded:
            print(colorize(f"    ✓ {label} (needs confirm)", "yellow"))
        elif stage.name == progress.current_stage:
            print(colorize(f"    → {label} (current)", "yellow"))
        else:
            print(colorize(f"    ○ {label}", "dim"))

    if progress.blocked_reason:
        print(colorize(f"\n    {progress.blocked_reason}", "yellow"))
        if progress.next_command:
            print(colorize(f"      Next: {progress.next_command}", "dim"))

    if plan and "reflect" in stages and "organize" not in stages:
        gaps = unenriched_clusters(plan)
        manual = manual_clusters_with_issues(plan)
        if not manual:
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
        elif gaps:
            print(colorize(f"\n    {len(gaps)} cluster(s) need enrichment:", "yellow"))
            for name, missing in gaps:
                print(colorize(f"      {safe_display(name, limit=0)}: missing {', '.join(missing)}", "yellow"))
            print(colorize(f"      Fix: {TRIAGE_CMD_CLUSTER_ENRICH_COMPACT}", "dim"))
        else:
            print(colorize(f"\n    All {len(manual)} manual cluster(s) enriched.", "green"))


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

__all__ = ["print_cascade_clear_feedback", "print_stage_progress"]
