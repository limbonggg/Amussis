"""Cluster show/list display handlers."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.engine.plan_state import cluster_issue_ids
from amussis.base.coercions import coerce_line_numbers, coerce_mapping, coerce_sequence
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.shell_quoting import quote_shell_arg
from amussis.state_io import work_items_of
from amussis.engine.plan_state import load_plan

from .steps import print_step


def _print_cluster_member(idx: int, fid: str, issue: dict | None) -> None:
    """Print a single cluster member line with optional issue details."""
    print(f"    {idx}. {safe_display(fid, limit=0)}")
    if not issue:
        return
    file = issue.get("file", "")
    lines = coerce_line_numbers(coerce_mapping(issue.get("detail")).get("lines"))
    line_str = f" at lines: {', '.join(str(ln) for ln in lines)}" if lines else ""
    if file:
        file_display = safe_display(f"{file}{line_str}", limit=0)
        print(colorize(f"       File: {file_display}", "dim"))
    summary = issue.get("summary", "")
    if summary:
        print(colorize(f"       {safe_display(summary, limit=0)}", "dim"))
    suggestion = coerce_mapping(issue.get("detail")).get("suggestion", "") if isinstance(issue.get("detail"), dict) else ""
    if suggestion:
        suggestion_display = safe_display(suggestion, limit=0)[:200]
        print(colorize(f"       Suggestion: {suggestion_display}", "dim"))


def _load_issues_best_effort(args: argparse.Namespace) -> dict:
    """Load issues from state, returning empty dict on failure."""
    rt = command_runtime(args)
    return work_items_of(rt.state) or coerce_mapping(rt.state.get("issues"))


def _load_cluster_or_raise(cluster_name: str) -> dict:
    plan = load_plan()
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name)
    if cluster is None:
        raise UsageError(f"Cluster {cluster_name!r} does not exist.")
    return cluster


def _print_cluster_present_field(cluster: dict, key: str, label: str) -> None:
    value = cluster.get(key)
    if value is not None:
        print(colorize(f"  {label}: {value}", "dim"))


def _print_cluster_text_field(cluster: dict, key: str, label: str) -> None:
    text = cluster.get(key) or ""
    if text:
        print(colorize(f"  {label}: {text}", "dim"))


def _print_cluster_metadata(cluster_name: str, cluster: dict) -> None:
    auto_tag = "Auto-generated" if cluster.get("auto") else "Manual"
    cluster_key = cluster.get("cluster_key", "")
    key_type = f" ({cluster_key.split('::', 1)[0]})" if cluster_key else ""
    print(colorize(f"  Cluster: {cluster_name}", "bold"))
    print(colorize(f"  Type: {auto_tag}{key_type}", "dim"))
    _print_cluster_present_field(cluster, "priority", "Priority")
    _print_cluster_present_field(cluster, "dependency_order", "Dependency order")
    _print_cluster_text_field(cluster, "description", "Description")
    _print_cluster_text_field(cluster, "action", "Action")


def _print_cluster_steps(steps: list[dict | str]) -> None:
    if not steps:
        return
    done_count = sum(1 for s in steps if isinstance(s, dict) and s.get("done", False))
    print()
    suffix = f" — {done_count}/{len(steps)} done" if done_count else ""
    print(colorize(f"  Steps ({len(steps)}){suffix}:", "dim"))
    for i, step in enumerate(steps, 1):
        print_step(i, step, colorize_fn=colorize)


def _short_member_id(fid: str) -> str:
    """Shorten an issue ID to its last segment for compact display."""
    return fid.rsplit("::", 1)[-1]


def _wrap_member_ids(issue_ids: list[str], label: str) -> list[str]:
    lines: list[str] = []
    current = label
    for i, sid in enumerate(_short_member_id(fid) for fid in issue_ids):
        sep = ", " if i > 0 else ""
        if len(current) + len(sep) + len(sid) > 100 and current != label:
            lines.append(current)
            current = "    " + sid
        else:
            current += sep + sid
    lines.append(current)
    return lines


def _print_compact_members(issue_ids: list[str]) -> None:
    label = f"  Members ({len(issue_ids)}): "
    for line in _wrap_member_ids(issue_ids, label):
        print(colorize(line, "dim"))
    print(colorize("  Full detail: amussis show <member-id> --no-budget", "dim"))


def _print_detailed_members(args: argparse.Namespace, issue_ids: list[str]) -> None:
    issues = _load_issues_best_effort(args)
    print(colorize(f"  Members ({len(issue_ids)}):", "dim"))
    for idx, fid in enumerate(issue_ids, 1):
        _print_cluster_member(idx, fid, issues.get(fid))


def _print_cluster_members(args: argparse.Namespace, issue_ids: list[str], *, has_steps: bool) -> None:
    print()
    if not issue_ids:
        print(colorize("  Members: (none)", "dim"))
        return
    if has_steps:
        _print_compact_members(issue_ids)
        return
    _print_detailed_members(args, issue_ids)


def _print_cluster_commands(cluster_name: str) -> None:
    quoted_name = quote_shell_arg(cluster_name)
    print()
    print(colorize("  Commands:", "dim"))
    print(colorize(f'    Resolve all:  amussis plan resolve {quoted_name} --note "<what you did>" --attest "..."', "dim"))
    print(colorize(f"    Drill in:     amussis next --cluster {quoted_name} --count 10", "dim"))
    print(colorize(f"    Skip:         amussis plan skip {quoted_name}", "dim"))


def _cmd_cluster_show(args: argparse.Namespace) -> None:
    cluster_name: str = getattr(args, "cluster_name", "")
    cluster = _load_cluster_or_raise(cluster_name)

    _print_cluster_metadata(cluster_name, cluster)
    steps = coerce_sequence(cluster.get("action_steps"))
    issue_ids = cluster_issue_ids(cluster)
    _print_cluster_steps(steps)
    _print_cluster_members(args, issue_ids, has_steps=bool(steps))
    _print_cluster_commands(cluster_name)


def _sorted_clusters_by_queue_pos(
    clusters: dict,
    queue_order: list[str],
) -> tuple[list[tuple[str, dict]], dict[str, int]]:
    """Sort clusters by (priority, earliest queue position)."""
    pos_map = {fid: i for i, fid in enumerate(queue_order)}

    def _min_pos(cluster_data: dict) -> int:
        positions = [pos_map[fid] for fid in cluster_issue_ids(cluster_data) if fid in pos_map]
        return min(positions) if positions else 999_999

    min_pos_cache = {name: _min_pos(c) for name, c in clusters.items()}
    sorted_clusters = sorted(
        clusters.items(),
        key=lambda kv: (kv[1].get("priority", 999), min_pos_cache[kv[0]]),
    )
    return sorted_clusters, min_pos_cache


def _print_cluster_list_verbose(
    sorted_clusters: list[tuple[str, dict]],
    min_pos_cache: dict[str, int],
    active: str | None,
) -> None:
    """Print the verbose table view of the cluster list."""
    visible = [
        (name, cluster) for name, cluster in sorted_clusters
        if len(cluster_issue_ids(cluster)) > 0 or not cluster.get("auto")
    ]
    if not visible:
        print("  No clusters with items.")
        return

    empty_auto = len(sorted_clusters) - len(visible)
    name_width = max(20, min(35, max(len(name) for name, _ in visible)))
    total_items = sum(len(cluster_issue_ids(c)) for _, c in visible)
    total_steps = sum(len(coerce_sequence(c.get("action_steps"))) for _, c in visible)
    print(colorize(
        f"  {len(visible)} clusters ({total_items} issues, {total_steps} steps):",
        "bold",
    ))
    if empty_auto:
        print(colorize(f"  ({empty_auto} empty auto-clusters hidden)", "dim"))
    print()
    header = f"  {'Name':<{name_width}}  {'Issues':>6}  {'Steps':>5}  {'Effort':<10}"
    sep = f"  {'─'*name_width}  {'─'*6}  {'─'*5}  {'─'*10}"
    print(colorize(header, "dim"))
    print(colorize(sep, "dim"))
    for name, cluster in visible:
        print(
            _cluster_list_verbose_row(
                name,
                cluster,
                min_pos_cache[name],
                name_width=name_width,
                active=active,
            )
        )
    print()


def _effort_summary(steps: list[dict]) -> str:
    """Summarize step effort tags into a compact string like '3T 1S'."""
    if not steps:
        return "—"
    from collections import Counter
    counts: Counter[str] = Counter()
    for s in steps:
        if isinstance(s, dict):
            effort = s.get("effort", "")
            if effort:
                counts[effort] += 1
    if not counts:
        return "—"
    order = {"trivial": 0, "small": 1, "medium": 2, "large": 3}
    abbrev = {"trivial": "T", "small": "S", "medium": "M", "large": "L"}
    parts = []
    for effort, _ in sorted(counts.items(), key=lambda kv: order.get(kv[0], 9)):
        parts.append(f"{counts[effort]}{abbrev.get(effort, effort[0].upper())}")
    return " ".join(parts)


def _cluster_list_verbose_row(
    name: str,
    cluster: dict,
    min_pos: int,
    *,
    name_width: int,
    active: str | None,
) -> str:
    member_count = len(cluster_issue_ids(cluster))
    steps = coerce_sequence(cluster.get("action_steps"))
    steps_str = str(len(steps)) if steps else "—"
    effort_str = _effort_summary(steps)
    name_display = (name[: name_width - 1] + "…") if len(name) > name_width else name
    focused = " *" if name == active else ""
    return (
        f"  {name_display:<{name_width}}"
        f"  {member_count:>6}  {steps_str:>5}  {effort_str:<10}{focused}"
    )


def _print_missing_steps(gaps: list[tuple[str, list[str]]]) -> None:
    print(colorize(f"  {len(gaps)} cluster(s) need action steps:", "bold"))
    for name, missing in gaps:
        print(colorize(f"    {name}: missing {', '.join(missing)}", "yellow"))
    print()
    print(colorize("  Fix with:", "dim"))
    print(colorize('    amussis plan cluster update <name> --description "..." --steps "step1" "step2"', "dim"))
    print(colorize('    amussis plan cluster update <name> --add-step "step title" --detail "sub-details"', "dim"))


def _print_cluster_list_summary(
    sorted_clusters: list[tuple[str, dict]],
    min_pos_cache: dict[str, int],
    active: str | None,
) -> None:
    print(colorize("  Clusters (ordered by priority/queue position):", "bold"))
    for name, cluster in sorted_clusters:
        min_p = min_pos_cache[name]
        pos_str = f"#{min_p}" if min_p < 999_999 else "—"
        priority = cluster.get("priority")
        pri_tag = f" [P{priority}]" if priority is not None else ""
        member_count = len(cluster_issue_ids(cluster))
        desc = cluster.get("description") or ""
        marker = " (focused)" if name == active else ""
        desc_str = f" — {desc}" if desc else ""
        auto_tag = " [auto]" if cluster.get("auto") else ""
        print(f"    {pos_str:>5} {pri_tag} {name}: {member_count} items{auto_tag}{desc_str}{marker}")


def _cmd_cluster_list(args: argparse.Namespace) -> None:
    plan = load_plan()
    clusters = coerce_mapping(plan.get("clusters"))
    active = plan.get("active_cluster")
    verbose: bool = getattr(args, "verbose", False)
    missing_steps: bool = getattr(args, "missing_steps", False)

    if not clusters:
        print("  No clusters defined.")
        return

    queue_order: list[str] = coerce_sequence(plan.get("queue_order"))
    sorted_clusters, min_pos_cache = _sorted_clusters_by_queue_pos(clusters, queue_order)

    if missing_steps:
        from amussis.engine.plan_triage import unenriched_clusters

        gaps = unenriched_clusters(plan)
        if not gaps:
            print(colorize("  All clusters have action steps.", "green"))
            return
        _print_missing_steps(gaps)
        return

    if verbose:
        _print_cluster_list_verbose(sorted_clusters, min_pos_cache, active)
        return

    _print_cluster_list_summary(sorted_clusters, min_pos_cache, active)


__all__ = ["_cmd_cluster_list", "_cmd_cluster_show"]
