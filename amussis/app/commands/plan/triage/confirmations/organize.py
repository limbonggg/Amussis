"""Organize-stage triage confirmation handler."""

from __future__ import annotations

import argparse

from amussis.base.output.terminal import colorize, safe_display
from amussis.base.output.agent_guidance import print_agent_guidance
from amussis.base.shell_quoting import quote_shell_arg

from amussis.app.commands.helpers.execution_log import count_log_activity_since
from ..display.dashboard import show_plan_summary
from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine.plan_triage import (
    triage_coverage,
    triage_open_review_ids_from_state,
)
from ..services import TriageServices, default_triage_services
from amussis.engine.plan_triage import (
    cluster_file_overlaps,
    clusters_with_directory_scatter,
    clusters_with_high_step_ratio,
)
from .basic import validate_attestation_diagnostic
from .shared import (
    StageConfirmationRequest,
    ensure_stage_is_confirmable,
    finalize_stage_confirmation,
)
from ..validation.refusals import refuse_blocked
from ..validation.organize_rendering import _reflect_window_start
from amussis.base.coercions import coerce_mapping


def _require_enriched_clusters(plan: dict, state: dict | None = None) -> bool:
    """Refuse confirmation while any cluster still lacks enrichment.

    The gap is in the plan state, not in the caller's argument, so it is a
    workflow gate (exit 3): enrich the clusters, then confirm again.
    """
    from amussis.engine.plan_triage import unenriched_clusters  # noqa: PLC0415

    gaps = unenriched_clusters(plan, state)
    if not gaps:
        return True
    rows = "\n".join(
        f"    {safe_display(name, limit=0)}: missing {', '.join(missing)}"
        for name, missing in gaps
    )
    raise refuse_blocked(
        f"Cannot confirm: {len(gaps)} cluster(s) still need enrichment.\n"
        f"{rows}\n"
        "  Consolidated steps in small clusters (<5 issues) must link every member with --issue-refs.\n"
        '  Fix: amussis plan cluster update <name> --steps "step1" "step2"'
    )


def _require_clustered_review_issues(plan: dict, state: dict) -> bool:
    """Refuse confirmation while any review issue has no action plan."""
    from amussis.engine.plan_triage import unclustered_review_issues  # noqa: PLC0415

    unclustered = unclustered_review_issues(plan, state)
    if not unclustered:
        return True
    rows = "\n".join(
        f"    {safe_display(fid.rsplit('::', 2)[-2] if '::' in fid else fid, limit=0)}"
        for fid in unclustered[:5]
    )
    overflow = f"\n    ... and {len(unclustered) - 5} more" if len(unclustered) > 5 else ""
    raise refuse_blocked(
        f"Cannot confirm: {len(unclustered)} review issue(s) have no action plan.\n"
        f"{rows}{overflow}\n"
        "  Add each to a cluster or wontfix it before confirming."
    )


def _print_reflect_activity_summary(plan: dict, stages: dict) -> None:
    reflect_ts = _reflect_window_start(stages)
    if not reflect_ts:
        return
    activity = count_log_activity_since(plan, reflect_ts)
    if activity:
        print("  Since reflect, you have:")
        for action, count in sorted(activity.items()):
            print(f"    {safe_display(action, limit=0)}: {count}")
        return
    print("  No logged plan operations since reflect.")


def _print_cluster_shape_warnings(plan: dict) -> None:
    scattered = clusters_with_directory_scatter(plan)
    if scattered:
        print(colorize(f"\n  Warning: {len(scattered)} cluster(s) span many unrelated directories:", "yellow"))
        for name, dir_count, sample_dirs in scattered:
            print(colorize(f"    {safe_display(name, limit=0)}: {dir_count} directories — likely grouped by theme, not area", "yellow"))
            for directory in sample_dirs[:3]:
                print(colorize(f"      {safe_display(directory, limit=0)}", "dim"))
        print(colorize("  Consider splitting into area-focused clusters (same files in same PR).", "dim"))

    high_ratio = clusters_with_high_step_ratio(plan)
    if high_ratio:
        print(colorize(f"\n  Warning: {len(high_ratio)} cluster(s) have more steps than issues:", "yellow"))
        for name, steps, issues, ratio in high_ratio:
            print(colorize(f"    {safe_display(name, limit=0)}: {steps} steps for {issues} issues ({ratio:.1f}x)", "yellow"))
        print(colorize("  Consolidate related changes; one step may cover several issues.", "dim"))

    _print_cluster_overlap_notes(plan, cluster_file_overlaps(plan))


def _print_cluster_overlap_notes(plan: dict, overlaps: list[tuple[str, str, list[str]]]) -> None:
    if not overlaps:
        return
    clusters_dict = coerce_mapping(plan.get("clusters"))
    print(colorize(f"\n  Note: {len(overlaps)} cluster pair(s) reference the same files:", "yellow"))
    for left, right, files in overlaps[:5]:
        print(colorize(f"    {safe_display(left, limit=0)} ↔ {safe_display(right, limit=0)}: {len(files)} shared file(s)", "yellow"))
    needs_dep = []
    for left, right, files in overlaps:
        left_deps = set(clusters_dict.get(left, {}).get("depends_on_clusters", []))
        right_deps = set(clusters_dict.get(right, {}).get("depends_on_clusters", []))
        if right not in left_deps and left not in right_deps:
            needs_dep.append((left, right, files))
    if not needs_dep:
        return
    print(colorize("  These pairs have no dependency relationship — add one to prevent merge conflicts:", "dim"))
    for left, right, _files in needs_dep[:5]:
        quoted_left = quote_shell_arg(safe_display(left, limit=0))
        quoted_right = quote_shell_arg(safe_display(right, limit=0))
        print(colorize(f"    amussis plan cluster update {quoted_right} --depends-on {quoted_left}", "dim"))
        print(colorize(f"    # or: amussis plan cluster update {quoted_left} --depends-on {quoted_right}", "dim"))


def _print_orphaned_cluster_notes(all_clusters: dict) -> None:
    for name, cluster in all_clusters.items():
        deps = cluster.get("depends_on_clusters", [])
        if name in deps:
            print(colorize(f"  Warning: {safe_display(name, limit=0)} depends on itself.", "yellow"))

    orphaned = [
        (name, len(cluster.get("action_steps", [])))
        for name, cluster in all_clusters.items()
        if not cluster.get("auto") and not cluster_issue_ids(cluster) and cluster.get("action_steps")
    ]
    if not orphaned:
        return
    print(colorize(f"\n  Note: {len(orphaned)} cluster(s) have steps but no issues:", "yellow"))
    for name, step_count in orphaned:
        print(colorize(f"    {safe_display(name, limit=0)}: {step_count} steps, 0 issues", "yellow"))
    print(colorize("  These may need issues added, or may be leftover from resolved work.", "dim"))


def confirm_organize(
    args: argparse.Namespace,
    plan: dict,
    stages: dict,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Show full plan summary and record confirmation if attestation is valid."""
    resolved_services = services or default_triage_services()
    if not ensure_stage_is_confirmable(stages, stage="organize"):
        return

    runtime = resolved_services.command_runtime(args)
    state = runtime.state

    print(colorize("  Stage: ORGANIZE — Defer contradictions, cluster, & prioritize", "bold"))
    print(colorize("  " + "─" * 63, "dim"))

    _print_reflect_activity_summary(plan, stages)

    print(colorize("\n  Plan:", "bold"))
    show_plan_summary(plan, state)

    organize_clusters = [
        name for name in coerce_mapping(plan.get("clusters")) if not plan["clusters"][name].get("auto")
    ]
    _require_enriched_clusters(plan, state)
    _require_clustered_review_issues(plan, state)

    _print_cluster_shape_warnings(plan)
    all_clusters = coerce_mapping(plan.get("clusters"))
    _print_orphaned_cluster_notes(all_clusters)

    organized, total, _ = triage_coverage(
        plan,
        open_review_ids=triage_open_review_ids_from_state(plan, state),
    )
    if not finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="organize",
            attestation=attestation,
            command_hint='amussis plan triage --confirm organize --attestation "This plan correctly organizes <cluster>..."',
            validation_stage="organize",
            validate_attestation_fn=validate_attestation_diagnostic,
            validation_kwargs={"cluster_names": organize_clusters},
            log_action="triage_confirm_organize",
            log_detail={"coverage": f"{organized}/{total}"},
            not_satisfied_hint="If not, adjust clusters, priorities, or queue order before completing.",
        ),
        services=resolved_services,
    ):
        return
    print_agent_guidance(
        "Hey — organize is confirmed. Next: enrich your steps"
        " with detail and issue_refs so they're executor-ready."
        " Run `amussis plan triage --stage enrich --report \"...\"`."
        " You can still reorganize (add/remove clusters, reorder)"
        " during the enrich stage."
    )


__all__ = ["confirm_organize"]
