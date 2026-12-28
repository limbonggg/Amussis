"""Layout-oriented triage dashboard rendering helpers."""

from __future__ import annotations

from collections import defaultdict

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.engine.plan_state import is_synthetic_id
from amussis.state_io import work_items_of
from amussis.engine.plan_triage import (
    TRIAGE_CMD_CLUSTER_ADD,
    TRIAGE_CMD_CLUSTER_CREATE,
    TRIAGE_CMD_CLUSTER_ENRICH_COMPACT,
    TRIAGE_CMD_CLUSTER_STEPS,
    TRIAGE_CMD_COMPLETE_VERBOSE,
    TRIAGE_CMD_CONFIRM_EXISTING,
    TRIAGE_CMD_ENRICH,
    TRIAGE_CMD_OBSERVE,
    TRIAGE_CMD_ORGANIZE,
    TRIAGE_CMD_REFLECT,
    TRIAGE_CMD_STRATEGIZE,
    TriageInput,
    TriageSnapshot,
)

from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine.plan_triage import (
    find_cluster_for,
    manual_clusters_with_issues,
    triage_coverage,
    triage_open_review_ids_from_state,
)
from amussis.engine.plan_triage import unenriched_clusters
from .primitives import print_stage_progress


def _print_stage_paths(
    *,
    only_stage: str | None = None,
    manual_fallback: str | None = None,
    intro: str = "  Next step:",
) -> None:
    print(colorize(intro, "yellow"))
    if only_stage:
        print(f"    Prompt:  amussis plan triage --stage-prompt {only_stage}")
    else:
        print("    Prompt:  amussis plan triage --stage-prompt <stage>")
    if manual_fallback:
        print(colorize(f"    Ingest:  {manual_fallback}", "dim"))


def _new_since_triage_ids(
    si: TriageInput, snapshot: TriageSnapshot | None
) -> set[str]:
    if snapshot is not None:
        return set(snapshot.new_since_triage_ids)
    return set(si.new_since_last)


def _print_new_issue_line(fid: str, issue: dict) -> None:
    dim = ""
    detail = issue.get("detail")
    if isinstance(detail, dict):
        dim = detail.get("dimension", "")
    dim_tag = f" ({safe_display(dim, limit=0)})" if dim else ""
    summary = safe_display(issue.get("summary", ""), limit=0)
    short = safe_display(short_issue_id(fid), limit=0)
    print(colorize(f"    * [{short}] {summary}{dim_tag}", "yellow"))


def _print_new_since_triage(
    new_since_last: set[str], review_issues: dict
) -> None:
    if not new_since_last:
        return
    print(colorize(f"  New since last triage: {len(new_since_last)}", "yellow"))
    for fid in sorted(new_since_last):
        _print_new_issue_line(fid, review_issues.get(fid, {}))


def print_dashboard_header(
    si: TriageInput,
    stages: dict,
    meta: dict,
    plan: dict,
    *,
    snapshot: TriageSnapshot | None = None,
    manual_cluster_count: int | None = None,
) -> None:
    """Print the header section: title, open issues count, stage progress, overall status."""
    review_issues = si.review_issues
    print(colorize("  Cluster triage", "bold"))
    print(colorize("  " + "─" * 60, "dim"))
    print(f"  Open review issues: {len(review_issues)}")
    print(colorize("  Goal: identify contradictions, resolve them, then group the coherent", "cyan"))
    print(colorize("  remainder into clusters by root cause with action steps and priorities.", "cyan"))
    print(colorize("  Staged workflow: run each stage prompt with your agent,", "cyan"))
    print(colorize("  then ingest the report and confirm (commands listed below).", "cyan"))
    existing_clusters = si.existing_clusters
    if existing_clusters:
        print(f"  Existing clusters: {len(existing_clusters)}")
    _print_new_since_triage(_new_since_triage_ids(si, snapshot), review_issues)
    if si.resolved_since_last:
        print(f"  Resolved since last triage: {len(si.resolved_since_last)}")

    print()
    print_stage_progress(stages, plan, manual_cluster_count=manual_cluster_count)
    if meta.get("stage_refresh_required"):
        print(
            colorize(
                "  Note: review issues changed since stage progress started; "
                "refresh stage reports before completion.",
                "yellow",
            )
        )


def _print_completed_guidance(si: TriageInput) -> None:
    """Triage completed, no new issues — point to execution."""
    print(colorize("  Triage complete. Executing current plan.", "green"))
    print(colorize("    amussis next", "dim"))
    if si.resolved_since_last:
        print(colorize(f"  {len(si.resolved_since_last)} issue(s) resolved since last triage.", "dim"))


def _print_retriage_guidance(si: TriageInput, meta: dict) -> None:
    """Triage completed but new issues arrived — offer re-triage paths."""
    has_only_additions = bool(si.new_since_last) and not si.resolved_since_last
    if has_only_additions and meta.get("strategy_summary"):
        print(colorize("  Two paths available:", "yellow"))
        print()
        print(colorize("  To reuse the existing enriched cluster plan (without rewriting clusters):", "cyan"))
        print('    amussis plan triage --confirm-existing --note "..." --strategy "same" --confirmed "I have reviewed..."')
        print()
        print(colorize("  To re-prioritize and restructure:", "cyan"))
        print(f"    Prompt:  amussis plan triage --stage-prompt strategize")
        print(colorize(f"    Manual stage command: {TRIAGE_CMD_STRATEGIZE}", "dim"))
    else:
        _print_stage_paths(
            only_stage="strategize",
            manual_fallback=TRIAGE_CMD_STRATEGIZE,
            intro="  Next step:",
        )
        print(colorize("    (cross-cycle history, rework loops, score churn, and strategic constraints)", "dim"))


def _at_or_before_stage(stages: dict, current_stage: str | None, stage: str) -> bool:
    return stage not in stages or current_stage == stage


def _print_blocked_guidance(progress) -> None:
    print(colorize(f"  {progress.blocked_reason}", "yellow"))
    if progress.next_command:
        print(colorize(f"    {progress.next_command}", "dim"))


def _print_reflect_guidance() -> None:
    _print_stage_paths(
        only_stage="reflect",
        manual_fallback=TRIAGE_CMD_REFLECT,
        intro="  Next step: use the completed work and patterns below to write your reflect report.",
    )
    print(colorize("    (Contradictions, recurring patterns, which direction to take, what to defer)", "dim"))


def _print_organize_manual_guidance() -> None:
    _print_stage_paths(
        only_stage="organize",
        manual_fallback=TRIAGE_CMD_ORGANIZE,
        intro="  Next steps:",
    )
    print("    0. Defer contradictory issues: `amussis plan skip <hash>`")
    print(f"    1. Create clusters:  {TRIAGE_CMD_CLUSTER_CREATE}")
    print(f"    2. Add issues:     {TRIAGE_CMD_CLUSTER_ADD}")
    print(f"    3. Enrich clusters:  {TRIAGE_CMD_CLUSTER_STEPS}")
    print(f"    4. Record stage:     {TRIAGE_CMD_ORGANIZE}")


def _print_organize_gaps_guidance(gaps: list) -> None:
    print(colorize("  Enrich these clusters before recording organize:", "yellow"))
    for name, missing in gaps:
        print(colorize(f"    {safe_display(name, limit=0)}: missing {', '.join(missing)}", "yellow"))
    print(colorize(f"    Fix: {TRIAGE_CMD_CLUSTER_ENRICH_COMPACT}", "dim"))
    print(colorize(f"    Then: {TRIAGE_CMD_ORGANIZE}", "dim"))


def _print_organize_fast_track(meta: dict) -> None:
    if not meta.get("strategy_summary"):
        return
    print()
    print(colorize("  Or fast-track by reusing the current enriched cluster plan:", "dim"))
    print(colorize("    (This confirms the existing manual clusters; it does not materialize a new reflect blueprint.)", "dim"))
    print(f"    {TRIAGE_CMD_CONFIRM_EXISTING}")


def _print_organize_guidance(meta: dict, plan: dict) -> None:
    gaps = unenriched_clusters(plan)
    manual = manual_clusters_with_issues(plan)
    if not manual:
        _print_organize_manual_guidance()
    elif gaps:
        _print_organize_gaps_guidance(gaps)
    else:
        print(colorize("  All clusters enriched! Record the organize stage:", "green"))
        _print_stage_paths(
            only_stage="organize",
            manual_fallback=TRIAGE_CMD_ORGANIZE,
            intro="  Next steps:",
        )
    _print_organize_fast_track(meta)


def _print_enrich_guidance(plan: dict) -> None:
    shallow = unenriched_clusters(plan)
    if shallow:
        print(colorize("  Next step: enrich steps with detail and issue_refs.", "yellow"))
        print(colorize('    amussis plan cluster update <name> --update-step N --detail "sub-details"', "dim"))
    else:
        print(colorize("  Steps look enriched. Record the enrich stage:", "green"))
    _print_stage_paths(
        only_stage="enrich",
        manual_fallback=TRIAGE_CMD_ENRICH,
        intro="  Next steps:",
    )
    print(colorize("  You can still reorganize: add/remove clusters, reorder items.", "dim"))


def _print_complete_guidance() -> None:
    print(colorize("  Ready to complete:", "green"))
    _print_stage_paths(
        manual_fallback=TRIAGE_CMD_COMPLETE_VERBOSE,
        intro="  Next steps:",
    )
    print(colorize('    (use --strategy "same" to keep existing strategy)', "dim"))


def _print_in_progress_guidance(
    stages: dict,
    meta: dict,
    plan: dict,
    *,
    snapshot: TriageSnapshot,
) -> None:
    """Triage stages are active — guide through the stage chain."""
    current_stage = snapshot.progress.current_stage
    if current_stage is None and snapshot.progress.blocked_reason:
        _print_blocked_guidance(snapshot.progress)
        return

    if _at_or_before_stage(stages, current_stage, "reflect"):
        _print_reflect_guidance()
    elif _at_or_before_stage(stages, current_stage, "organize"):
        _print_organize_guidance(meta, plan)
    elif _at_or_before_stage(stages, current_stage, "enrich"):
        _print_enrich_guidance(plan)
    else:
        _print_complete_guidance()


def print_action_guidance(
    stages: dict,
    meta: dict,
    si: TriageInput,
    plan: dict,
    *,
    snapshot: TriageSnapshot,
) -> None:
    """Print the 'What to do' action guidance section based on current stage.

    Three states, matching the engine's canonical triage lifecycle:
      1. Completed & current — triaged_ids present, no new issues
      2. Needs (re-)triage — observe not done yet (fresh start or new issues)
      3. In progress — observe done, working through remaining stages
    """
    print()
    triage_has_run = snapshot.triage_has_run
    has_new_issues = snapshot.is_triage_stale

    later_stage_present = any(
        name in stages for name in ("observe", "reflect", "organize", "enrich", "sense-check", "commit")
    )
    if "strategize" not in stages and not later_stage_present:
        if triage_has_run and not has_new_issues:
            _print_completed_guidance(si)
        else:
            _print_retriage_guidance(si, meta)
    elif "observe" not in stages:
        _print_stage_paths(
            only_stage="observe",
            manual_fallback=TRIAGE_CMD_OBSERVE,
            intro="  Next step:",
        )
        print(colorize("    (themes, root causes, contradictions between issues — NOT a list of IDs)", "dim"))
    else:
        _print_in_progress_guidance(stages, meta, plan, snapshot=snapshot)


def print_prior_stage_reports(stages: dict) -> None:
    """Print prior stage reports (observe/reflect) as context for current action."""
    if "strategize" in stages:
        strat_report = coerce_mapping(stages["strategize"]).get("report", "")
        if strat_report:
            report_lines = safe_block(strat_report).strip().splitlines()
            print(colorize("\n  Strategist briefing:", "dim"))
            for line in report_lines[:6]:
                print(colorize(f"    {line}", "dim"))
            if len(report_lines) > 6:
                print(colorize("    ...", "dim"))
    if "observe" in stages:
        obs_report = coerce_mapping(stages["observe"]).get("report", "")
        if obs_report:
            report_lines = safe_block(obs_report).strip().splitlines()
            print(colorize("\n  Your observe analysis:", "dim"))
            for line in report_lines[:8]:
                print(colorize(f"    {line}", "dim"))
            if len(report_lines) > 8:
                print(colorize("    ...", "dim"))
    if "reflect" in stages:
        ref_report = coerce_mapping(stages["reflect"]).get("report", "")
        if ref_report:
            report_lines = safe_block(ref_report).strip().splitlines()
            print(colorize("\n  Your reflect strategy:", "dim"))
            for line in report_lines[:8]:
                print(colorize(f"    {line}", "dim"))
            if len(report_lines) > 8:
                print(colorize("    ...", "dim"))


def _issue_detail(issue: dict) -> dict:
    detail = issue.get("detail")
    return coerce_mapping(detail) if isinstance(detail, dict) else {}


def _print_dimension_issue(fid: str, issue: dict) -> None:
    summary = safe_display(issue.get("summary", ""), limit=0)
    short = safe_display(short_issue_id(fid), limit=0)
    detail = _issue_detail(issue)
    suggestion = safe_display(detail.get("suggestion") or "", limit=0)[:120]
    print(f"      [{short}] {summary}")
    if suggestion:
        print(colorize(f"        → {suggestion}", "dim"))


def _print_dimension_items(dim: str, items: list, max_per_dim: int) -> None:
    print(colorize(f"\n    {safe_display(dim, limit=0)} ({len(items)}):", "bold"))
    for fid, issue in items[:max_per_dim]:
        _print_dimension_issue(fid, issue)
    if len(items) > max_per_dim:
        print(colorize(f"      ... and {len(items) - max_per_dim} more", "dim"))


def print_issues_by_dimension(open_issues: dict) -> None:
    """Print issues grouped by dimension with suggestions to surface contradictions."""
    by_dim: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for fid, issue in open_issues.items():
        dim = _issue_detail(issue).get("dimension", "unknown")
        by_dim[dim].append((fid, issue))

    print(colorize("\n  Review issues by dimension:", "cyan"))
    print(colorize("  (Look for contradictions: issues in the same dimension that", "dim"))
    print(colorize("  recommend opposite changes. These must be resolved before clustering.)", "dim"))
    max_per_dim = 5
    for dim in sorted(by_dim, key=lambda d: (-len(by_dim[d]), d)):
        _print_dimension_items(dim, by_dim[dim], max_per_dim)
    print(colorize("\n  Use hash in commands: amussis plan skip <hash>  |  amussis show <hash>", "dim"))


def _active_clusters(clusters: dict) -> dict:
    return {
        name: cluster
        for name, cluster in clusters.items()
        if cluster_issue_ids(cluster) and not cluster.get("auto")
    }


def _print_active_clusters(active: dict) -> None:
    if not active:
        return
    print(colorize(f"\n  Clusters ({len(active)}):", "bold"))
    for name, cluster in active.items():
        count = len(cluster_issue_ids(cluster))
        steps = len(coerce_sequence(cluster.get("action_steps")))
        desc = safe_display(cluster.get("description") or "", limit=0)[:60]
        print(f"    {safe_display(name, limit=0)}: {count} items, {steps} steps — {desc}")


def _queue_order(plan: dict) -> list[str]:
    return [
        fid
        for fid in coerce_sequence(plan.get("queue_order"))
        if not is_synthetic_id(fid)
    ]


def _format_queue_line(i: int, fid: str, issues: dict, active: dict) -> str:
    issue = issues.get(fid, {})
    summary = safe_display(issue.get("summary") or fid, limit=0)[:60]
    detector = issue.get("detector", "?")
    cluster_name = find_cluster_for(fid, active)
    cluster_suffix = f" ({safe_display(cluster_name, limit=0)})" if cluster_name else ""
    return f"    {i + 1}. [{detector}] {summary}{cluster_suffix}"


def _print_queue_order(queue_order: list[str], issues: dict, active: dict) -> None:
    if not queue_order:
        return
    show = min(15, len(queue_order))
    print(colorize(f"\n  Queue order (first {show} of {len(queue_order)}):", "bold"))
    for i, fid in enumerate(queue_order[:show]):
        print(_format_queue_line(i, fid, issues, active))


def _print_coverage_summary(plan: dict, state: dict) -> None:
    organized, total, _ = triage_coverage(
        plan,
        open_review_ids=triage_open_review_ids_from_state(plan, state),
    )
    pct = int(organized / total * 100) if total else 0
    print(colorize(f"\n  Coverage: {organized}/{total} dispositioned ({pct}%)", "bold"))


def show_plan_summary(plan: dict, state: dict) -> None:
    """Print a compact plan rendering: clusters + queue order + coverage."""
    clusters = coerce_mapping(plan.get("clusters"))
    active = _active_clusters(clusters)
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    _print_active_clusters(active)
    _print_queue_order(_queue_order(plan), issues, active)
    _print_coverage_summary(plan, state)


__all__ = [
    "print_action_guidance",
    "print_dashboard_header",
    "print_issues_by_dimension",
    "print_prior_stage_reports",
    "show_plan_summary",
]
