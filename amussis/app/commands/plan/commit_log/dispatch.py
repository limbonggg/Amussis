"""CLI handlers for `plan commit-log` grouped by commit-log capability."""

from __future__ import annotations

import argparse
import sys

from amussis.engine.plan_state import PlanModel
from amussis.engine.plan_state import (
    commit_tracking_summary,
    filter_issue_ids_by_pattern,
    generate_pr_body,
    get_uncommitted_issues,
    load_plan,
    plan_lock,
    record_commit,
    save_plan,
)
from amussis.engine.plan_ops import append_log_entry
from amussis.base.config import load_config
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.base.git_context import detect_git_context, update_pr_body
from amussis.base.tool_execution_policy import NETWORK, tool_execution_refusal
from amussis.base.output.terminal import colorize
from amussis.state_io import load_state
from amussis.base.coercions import coerce_sequence
from amussis.app.commands.helpers.command_runtime import apply_tool_consent


def _print_commit_git_context(git) -> None:
    if git.available:
        print(f"  Branch:  {git.branch or '(detached)'}")
        print(f"  HEAD:    {git.head_sha or '?'}")
        if git.has_uncommitted:
            print(colorize("  Working tree has uncommitted changes", "yellow"))
        elif git.has_uncommitted is None:
            # ``None`` = not measured (Amussis never runs ``git status``;
            # it can execute a repo-defined clean filter). It must not
            # read as a clean working tree.
            print(colorize("  Working-tree cleanliness: not measured", "dim"))
    else:
        print(colorize("  Git: not available", "dim"))


def _print_uncommitted_issues(uncommitted: list[str], summary_count: object) -> None:
    print(f"\n  Uncommitted:  {summary_count} issue(s)")
    for fid in uncommitted[:10]:
        print(f"    {fid}")
    if len(uncommitted) > 10:
        print(f"    ... and {len(uncommitted) - 10} more")


def _print_commit_totals(plan: PlanModel, uncommitted: list[str]) -> None:
    commit_log = coerce_sequence(plan.get("commit_log"))
    committed_count = sum(len(r.get("issue_ids", [])) for r in commit_log)
    print(f"  Committed:    {committed_count} issue(s) in {len(commit_log)} commit(s)")

    if not uncommitted and not commit_log:
        print(colorize("\n  No commit tracking data yet.", "dim"))
        print(
            colorize(
                "  Resolve issues with `amussis plan resolve` to start.",
                "dim",
            )
        )


def _cmd_commit_log_status(plan: PlanModel) -> None:
    """Show full commit-log status: uncommitted, committed, git context."""
    git = detect_git_context()
    summary = commit_tracking_summary(plan)

    print(colorize("  Commit Tracking Status", "bold"))
    print(colorize("  " + "─" * 40, "dim"))
    _print_commit_git_context(git)

    config = load_config()
    pr = config.get("commit_pr", 0)
    if pr:
        print(f"  PR:      #{pr}")

    uncommitted = get_uncommitted_issues(plan)
    _print_uncommitted_issues(uncommitted, summary["uncommitted"])
    _print_commit_totals(plan, uncommitted)


def _resolve_commit_identity(
    *,
    sha: str | None,
    branch: str | None,
) -> tuple[str, str | None]:
    """Resolve commit SHA/branch from args or git context.

    Refuses when no SHA can be determined: recording a commit against a
    guessed identity is worse than recording nothing.
    """
    if sha and branch:
        return sha, branch

    git = detect_git_context()
    resolved_sha = sha or (git.head_sha if git.available else None)
    if not resolved_sha:
        raise UsageError("Cannot detect HEAD. Use --sha to specify.")
    return resolved_sha, branch or (git.branch if git.available else None)


def _open_queue_count(plan: PlanModel) -> int:
    """Count ids still queued (the work an agent can still take)."""
    return len(coerce_sequence(plan.get("queue_order")))


def _empty_record_refusal(plan: PlanModel) -> PlanGateBlockedError:
    """Nothing to record while queue work remains is a gate refusal.

    Exit 3 (not 0): exit 0 read as "commits recorded" and the agent
    pushed believing work was done. Always names the remedy order:
    resolve items first, then commit, then record.
    """
    open_count = _open_queue_count(plan)
    if open_count:
        detail = (
            f"  {open_count} queue item(s) are still open. "
            "Resolve items first (amussis next), then commit, then record."
        )
    else:
        detail = (
            "  The queue is clear and nothing is uncommitted. "
            "Run `amussis next` to confirm there is no remaining work."
        )
    return PlanGateBlockedError(
        "Nothing to record: no resolved issues are waiting to be committed.\n"
        + detail
    )


def _select_commit_issue_ids(
    plan: PlanModel,
    *,
    only_patterns: list[str] | None,
) -> list[str] | None:
    """Select which uncommitted issues to record, or None for all.

    An empty selection raises :class:`PlanGateBlockedError` (exit 3)
    before HEAD detection ever runs — "nothing to record" is knowable
    without git, and silently reporting it as exit 0 would hide that state.
    """
    uncommitted = get_uncommitted_issues(plan)
    if not uncommitted:
        raise _empty_record_refusal(plan)

    if not only_patterns:
        return None

    issue_ids = filter_issue_ids_by_pattern(uncommitted, only_patterns)
    if issue_ids:
        return issue_ids
    raise UsageError(
        "No uncommitted issues match --only patterns: "
        + ", ".join(only_patterns)
        + "."
    )


def _maybe_update_pr_body(plan: PlanModel) -> None:
    """Update the configured PR description, only on an explicit request."""
    config = load_config()
    pr_number = config.get("commit_pr", 0)
    if not pr_number:
        return
    refusal = tool_execution_refusal((NETWORK,))
    if refusal is not None:
        print(colorize(f"  PR update skipped: {refusal}", "yellow"), file=sys.stderr)
        return
    try:
        state = load_state()
        body = generate_pr_body(plan, state)
        ok = update_pr_body(pr_number, body)
        if ok:
            print(colorize(f"  PR #{pr_number} description updated.", "green"))
        else:
            print(
                colorize(
                    f"  Could not update PR #{pr_number} (gh may not be available).",
                    "yellow",
                )
            )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(
            colorize(f"  Warning: PR update skipped ({exc}).", "yellow"),
            file=sys.stderr,
        )


def _cmd_commit_log_record(args: argparse.Namespace, plan: PlanModel) -> None:
    """Record a commit: capture HEAD, move uncommitted -> committed.

    The caller must hold the plan lock: this writes the ``plan`` it was
    handed, which was loaded earlier. Failures raise before anything is
    recorded.
    """
    sha = getattr(args, "sha", None)
    branch = getattr(args, "branch", None)
    note = getattr(args, "note", None)
    only_patterns: list[str] | None = getattr(args, "only", None)

    # Emptiness is checked (and refused) before HEAD detection, so a
    # non-git directory reports "nothing to record", never a HEAD error.
    issue_ids = _select_commit_issue_ids(plan, only_patterns=only_patterns)
    sha, branch = _resolve_commit_identity(sha=sha, branch=branch)

    record = record_commit(
        plan,
        sha=sha,
        branch=branch,
        issue_ids=issue_ids,
        note=note,
    )
    append_log_entry(
        plan,
        "commit_record",
        issue_ids=record["issue_ids"],
        actor="user",
        note=note,
        detail={"sha": sha, "branch": branch},
    )
    save_plan(plan)

    recorded = len(record["issue_ids"])
    print(colorize(f"  Recorded commit {sha} with {recorded} issue(s).", "green"))
    if note:
        print(colorize(f"  Note: {note}", "dim"))


def _cmd_commit_log_history(args: argparse.Namespace, plan: PlanModel) -> None:
    """Show commit records."""
    top = getattr(args, "top", 10)
    commit_log = coerce_sequence(plan.get("commit_log"))

    if not commit_log:
        print(colorize("  No commits recorded yet.", "dim"))
        return

    print(colorize("  Commit History", "bold"))
    print(colorize("  " + "─" * 40, "dim"))

    shown = commit_log[-top:] if top else commit_log
    for record in reversed(shown):
        sha = record.get("sha", "?")[:7]
        branch = record.get("branch", "")
        issue_ids = coerce_sequence(record.get("issue_ids"))
        note = record.get("note", "")
        recorded_at = record.get("recorded_at", "")

        header = f"  {sha}"
        if branch:
            header += f" ({branch})"
        header += f" — {len(issue_ids)} issue(s)"
        if recorded_at:
            header += f"  [{recorded_at[:16]}]"
        print(header)
        if note:
            print(colorize(f"    Note: {note}", "dim"))
        for fid in issue_ids[:5]:
            print(f"    - {fid}")
        if len(issue_ids) > 5:
            print(f"    ... and {len(issue_ids) - 5} more")


def _cmd_commit_log_pr(plan: PlanModel) -> None:
    """Print PR body markdown to stdout (dry run)."""
    try:
        state = load_state()
    except (OSError, ValueError, KeyError, TypeError):
        state = {"issues": {}}

    body = generate_pr_body(plan, state)
    print(body)


_COMMIT_LOG_HANDLERS = {
    "history": _cmd_commit_log_history,
    "pr": lambda _args, plan: _cmd_commit_log_pr(plan),
}


def cmd_commit_log_dispatch(args: argparse.Namespace) -> None:
    """Route commit-log subcommands."""
    # This family never builds a CommandRuntime, so nothing else would
    # establish the operator's tool consent before the gh write below.
    apply_tool_consent(args)
    config = load_config()
    if not config.get("commit_tracking_enabled", True):
        print(
            colorize(
                "  Commit tracking is disabled. Enable with: amussis config set commit_tracking_enabled true",
                "yellow",
            )
        )
        return

    action = getattr(args, "commit_log_action", None)
    if action == "record":
        with plan_lock():
            plan = load_plan()
            _cmd_commit_log_record(args, plan)
        if getattr(args, "update_pr", False):
            _maybe_update_pr_body(plan)
        elif config.get("commit_pr", 0):
            print(
                colorize(
                    "  PR description not updated; pass --update-pr to rewrite it.",
                    "dim",
                )
            )
        return

    plan = load_plan()
    handler = _COMMIT_LOG_HANDLERS.get(action) if isinstance(action, str) else None
    if handler is None:
        _cmd_commit_log_status(plan)
        return
    handler(args, plan)


__all__ = ["cmd_commit_log_dispatch"]
