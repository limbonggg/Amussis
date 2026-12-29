"""Plan cluster subcommand handlers grouped by cluster capability."""

from __future__ import annotations

import argparse
import re
import sys

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.engine.plan_state import cluster_issue_ids
from amussis.base.coercions import coerce_sequence
from amussis.state_io import work_items_of
from amussis.engine.plan_state import (
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    add_to_cluster,
    append_log_entry,
    remove_from_cluster,
)
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.base.exception_sets import EXIT_USAGE, CommandError
from amussis.base.output.terminal import colorize

from .ops_display import _cmd_cluster_list
from .ops_display import _cmd_cluster_show
from .ops_manage import _cmd_cluster_create
from .ops_manage import _cmd_cluster_delete
from .ops_manage import _cmd_cluster_export
from .ops_manage import _cmd_cluster_import
from .ops_manage import _cmd_cluster_merge
from .ops_reorder import _cmd_cluster_reorder
from .update import cmd_cluster_update as _cmd_cluster_update_impl
from amussis.base.coercions import coerce_mapping

_HEX8_RE = re.compile(r"^[0-9a-f]{8}$")
_HINT_TONE = "dim"
_VALID_PATTERN_HINTS = (
    "f41b3eb7              (8-char hash suffix from dashboard)",
    "review::path::name    (ID prefix)",
    "review                (all issues from detector)",
    "src/foo.py            (all issues in file)",
    "timing_attack         (issue name - last ::segment of ID)",
    "review::*naming*      (glob pattern)",
    "my-cluster            (cluster name - expands to members)",
)


def _all_known_issue_ids(state: dict, plan: dict | None) -> list[str]:
    all_ids: list[str] = list((work_items_of(state) or coerce_mapping(state.get("issues"))).keys())
    if plan is None:
        return all_ids
    seen_ids: set[str] = set(all_ids)
    for fid in coerce_sequence(plan.get("queue_order")):
        if fid not in seen_ids:
            seen_ids.add(fid)
            all_ids.append(fid)
    for cluster in coerce_mapping(plan.get("clusters")).values():
        for fid in cluster_issue_ids(cluster):
            if fid not in seen_ids:
                seen_ids.add(fid)
                all_ids.append(fid)
    return all_ids


def _matches_pattern_segment(fid: str, segment: str) -> bool:
    return f"::{segment}::" in fid or fid.endswith(f"::{segment}")


def _hash_pattern_suggestions(
    all_ids: list[str], suffix: str
) -> tuple[list[str], str]:
    suggestions = [
        fid
        for fid in all_ids
        if fid.endswith(f"::{suffix}") or fid == suffix
    ]
    return suggestions, f"match by hash suffix alone: {suffix}"


def _non_hash_pattern_suggestions(
    all_ids: list[str], last_seg: str, slug: str
) -> list[str]:
    suggestions: list[str] = []
    for fid in all_ids:
        if _matches_pattern_segment(fid, last_seg):
            suggestions.append(fid)
        elif slug and _matches_pattern_segment(fid, slug):
            suggestions.append(fid)
    return suggestions


def _pattern_suggestions(
    all_ids: list[str], pattern: str
) -> tuple[list[str], str | None]:
    segments = pattern.split("::")
    last_seg = segments[-1]
    if _HEX8_RE.match(last_seg):
        return _hash_pattern_suggestions(all_ids, last_seg)
    slug = segments[-2] if len(segments) >= 2 else ""
    return _non_hash_pattern_suggestions(all_ids, last_seg, slug), None


def _suggest_close_matches(state: dict, plan: dict | None, patterns: list[str]) -> None:
    """Print fuzzy match suggestions for patterns that resolved to zero issues.

    Diagnostics go to stderr, same as :func:`_print_pattern_hints` — the
    no-match is a refusal, and a refusal must leave stdout empty.
    """
    all_ids = _all_known_issue_ids(state, plan)

    for pattern in patterns:
        suggestions, tip = _pattern_suggestions(all_ids, pattern)
        if suggestions:
            print(colorize(f"  No match for: {pattern!r}", "yellow", stream=sys.stderr), file=sys.stderr)
            print(colorize("  Did you mean:", "dim", stream=sys.stderr), file=sys.stderr)
            for match in suggestions[:3]:
                print(colorize(f"    {match}", "dim", stream=sys.stderr), file=sys.stderr)
            if tip:
                print(colorize(f"  Tip: {tip}", "dim", stream=sys.stderr), file=sys.stderr)


def _print_pattern_hints() -> None:
    """Print valid pattern format hints after a no-match error.

    Diagnostics go to stderr: the no-match is a refusal, and a refusal must
    leave stdout empty.
    """
    print(colorize("  Valid patterns:", _HINT_TONE, stream=sys.stderr), file=sys.stderr)
    for hint in _VALID_PATTERN_HINTS:
        print(colorize(f"    {hint}", _HINT_TONE, stream=sys.stderr), file=sys.stderr)


def _print_cluster_dry_run(
    *,
    action: str,
    cluster_name: str,
    issue_ids: list[str],
) -> None:
    print(
        colorize(
            f"  [dry-run] Would {action} {len(issue_ids)} item(s) {cluster_name}:",
            "cyan",
        )
    )
    for fid in issue_ids:
        print(colorize(f"    {fid}", _HINT_TONE))


def _warn_cluster_overlap(
    plan: dict,
    *,
    cluster_name: str,
    issue_ids: list[str],
) -> None:
    member_set = set(issue_ids)
    for other_name, other_cluster in coerce_mapping(plan.get("clusters")).items():
        if other_name == cluster_name or other_cluster.get("auto"):
            continue
        other_ids = set(cluster_issue_ids(other_cluster))
        if not other_ids:
            continue
        overlap = member_set & other_ids
        if len(overlap) <= len(other_ids) * 0.5:
            continue
        percent = int(len(overlap) / len(other_ids) * 100)
        print(
            colorize(
                f"  Warning: {len(overlap)} issue(s) also in cluster '{other_name}' "
                f"({len(overlap)}/{len(other_ids)} = {percent}% overlap).",
                "yellow",
            )
        )


def _handle_no_match(state: dict, plan: dict, patterns: list[str]) -> None:
    """Refuse a pattern that matched nothing.

    It used to print and return, so ``plan cluster add`` with a typo'd pattern
    exited 0 with nothing added -- indistinguishable from success to a script.
    """
    _print_pattern_hints()
    _suggest_close_matches(state, plan, patterns)
    raise CommandError(
        "No matching issues found for pattern(s): "
        + ", ".join(patterns) + ". Nothing was changed.",
        exit_code=EXIT_USAGE,
    )


def _cmd_cluster_add(args: argparse.Namespace) -> None:
    state = command_runtime(args).state
    require_issue_inventory(state)

    cluster_name: str = getattr(args, "cluster_name", "")
    patterns: list[str] = getattr(args, "patterns", [])
    dry_run: bool = getattr(args, "dry_run", False)

    with plan_lock():
        plan = load_plan()
        issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
        if not issue_ids:
            _handle_no_match(state, plan, patterns)
            return

        if dry_run:
            _print_cluster_dry_run(
                action="add",
                cluster_name=f"to {cluster_name}:",
                issue_ids=issue_ids,
            )
            return

        try:
            count = add_to_cluster(plan, cluster_name, issue_ids)
        except ValueError as ex:
            raise CommandError(str(ex), exit_code=EXIT_USAGE) from ex

        _warn_cluster_overlap(plan, cluster_name=cluster_name, issue_ids=issue_ids)

        append_log_entry(plan, "cluster_add", issue_ids=issue_ids, cluster_name=cluster_name, actor="user")
        save_plan(plan)
    print(colorize(f"  Added {count} item(s) to cluster {cluster_name}.", "green"))


def _cmd_cluster_remove(args: argparse.Namespace) -> None:
    state = command_runtime(args).state
    require_issue_inventory(state)

    cluster_name: str = getattr(args, "cluster_name", "")
    patterns: list[str] = getattr(args, "patterns", [])
    dry_run: bool = getattr(args, "dry_run", False)

    with plan_lock():
        plan = load_plan()
        issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
        if not issue_ids:
            _handle_no_match(state, plan, patterns)
            return

        if dry_run:
            _print_cluster_dry_run(
                action="remove",
                cluster_name=f"from {cluster_name}:",
                issue_ids=issue_ids,
            )
            return

        try:
            count = remove_from_cluster(plan, cluster_name, issue_ids)
        except ValueError as ex:
            raise CommandError(str(ex), exit_code=EXIT_USAGE) from ex

        append_log_entry(plan, "cluster_remove", issue_ids=issue_ids, cluster_name=cluster_name, actor="user")
        save_plan(plan)
    print(colorize(f"  Removed {count} item(s) from cluster {cluster_name}.", "green"))


def _cmd_cluster_update(args: argparse.Namespace) -> None:
    """Update cluster description, steps, and/or priority."""
    _cmd_cluster_update_impl(args)


def cmd_cluster_dispatch(args: argparse.Namespace) -> None:
    """Route cluster subcommands."""
    cluster_action = getattr(args, "cluster_action", None)
    dispatch = {
        "create": _cmd_cluster_create,
        "add": _cmd_cluster_add,
        "remove": _cmd_cluster_remove,
        "delete": _cmd_cluster_delete,
        "reorder": _cmd_cluster_reorder,
        "show": _cmd_cluster_show,
        "list": _cmd_cluster_list,
        "update": _cmd_cluster_update,
        "merge": _cmd_cluster_merge,
        "export": _cmd_cluster_export,
        "import": _cmd_cluster_import,
    }
    handler = dispatch.get(cluster_action) if isinstance(cluster_action, str) else None
    if handler is None:
        _cmd_cluster_list(args)
        return
    handler(args)


__all__ = [
    "_cmd_cluster_add",
    "_cmd_cluster_remove",
    "_cmd_cluster_update",
    "cmd_cluster_dispatch",
]
