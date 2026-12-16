"""plan command: dispatcher for plan subcommands."""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import sys
from pathlib import Path

from amussis.engine.plan_state import PlanModel
from amussis.app.commands.helpers.queue_progress import (
    format_queue_headline,
    plan_aware_queue_breakdown,
)
from amussis.app.commands.helpers.rendering import print_agent_plan
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.app.commands.helpers.guardrails import print_triage_state_line
from amussis.app.commands.plan.apply import cmd_plan_apply, cmd_plan_schema
from amussis.app.commands.plan.cluster import cmd_cluster_dispatch
from amussis.app.commands.plan.commit_log import cmd_commit_log_dispatch
from amussis.app.commands.plan.override import (
    cmd_plan_backlog,
    cmd_plan_describe,
    cmd_plan_focus,
    cmd_plan_note,
    cmd_plan_reopen,
    cmd_plan_resolve,
    cmd_plan_scan_gate,
    cmd_plan_skip,
    cmd_plan_unskip,
)
from amussis.app.commands.plan.policy_cmd import cmd_policy_dispatch
from amussis.app.commands.plan.protect import (
    cmd_plan_protect,
    cmd_plan_unprotect,
)
from amussis.app.commands.plan.queue_render import (
    cmd_plan_queue,
    plan_queue_error_payload,
)
from amussis.app.commands.plan.repair_state import cmd_plan_repair_state
from amussis.app.commands.plan.reorder_handlers import cmd_plan_reorder
from amussis.app.commands.plan.reorder_handlers import cmd_plan_promote
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.plan.triage.cmd import cmd_plan_triage
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import UsageError
from amussis.engine.plan_state import (
    commit_tracking_summary,
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    USER_SKIP_KINDS,
    annotation_counts,
    append_log_entry,
    reset_plan,
)
from amussis.base.config import load_config
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS, CommandError
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine import planning as planning_mod

logger = logging.getLogger(__name__)


def _refuse_empty_output(output: str | None) -> None:
    """An empty ``--output`` is bad input, not "no output".

    ``--output "$OUT"`` with an unset shell variable used to be absorbed as if
    the flag had never been passed: the report went to stdout and the promised
    file was never written. The repo already refuses an empty ``--path`` /
    ``--state`` for the same reason.
    """
    if output is not None and not output.strip():
        raise UsageError(
            "--output must name a file; an empty value is not a path. "
            "Pass a real file, or omit --output to print to stdout."
        )


def _write_plan_artifact(output: str, content: str, *, what: str) -> None:
    """Write ``content`` to ``output``, converting an I/O failure once.

    Both ``plan --output`` paths used to open this door by hand; the caller
    owns the exists-refusal and the confirmation text, this helper owns the
    write. ``what`` is the noun in the error message ("plan", "plan output").
    """
    try:
        safe_write_text(output, content)
    except OSError as exc:
        raise CommandError(f"Could not write {what} to {output}: {exc}") from exc


def cmd_plan_output(args: argparse.Namespace) -> None:
    """Generate a prioritized markdown plan from state."""
    runtime = command_runtime(args)
    state = runtime.state

    require_issue_inventory(state)

    output = getattr(args, "output", None)
    _refuse_empty_output(output)
    output_path: Path | None = None
    if output:
        output_path = Path(output)
        if output_path.exists():
            raise UsageError(
                f"{output} already exists — refusing to overwrite. "
                f"Choose a different filename with `--output <file>`, or move "
                f"the existing file aside first (`mv {output} {output}.bak`)."
            )

    config_warning = check_config_staleness(runtime.config)
    if config_warning:
        warn_stream = sys.stderr if output_path is not None else None
        print(
            colorize(f"  {config_warning}", "yellow", stream=warn_stream),
            file=warn_stream,
        )

    plan_md = planning_mod.generate_plan_md(state)
    next_command = "amussis next --count 20"

    if output_path is not None:
        _write_plan_artifact(str(output), plan_md, what="plan")
        print(
            colorize(f"Plan written to {output}", "green", stream=sys.stderr),
            file=sys.stderr,
        )
        with contextlib.redirect_stdout(sys.stderr):
            print_agent_plan(
                ["Inspect and execute the generated plan."],
                next_command=next_command,
            )
            print_triage_state_line(state=state)
    else:
        print(plan_md)
        print()
        print_agent_plan(
            ["Start from the top-ranked action in this plan."],
            next_command=next_command,
        )
        print_triage_state_line(state=state)


def _cmd_plan_generate(args: argparse.Namespace) -> None:
    """Generate the prioritized markdown plan (existing behavior)."""
    cmd_plan_output(args)


def _plan_queue_line(state: dict, plan: PlanModel) -> str:
    """Build the queue headline with a resilient fallback."""
    try:
        breakdown = plan_aware_queue_breakdown(
            state, plan, focus=plan.get("active_cluster")
        )
        return format_queue_headline(breakdown)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.debug("Plan show fell back to raw queue counts.", exc_info=exc)
        ordered = len(coerce_sequence(plan.get("queue_order")))
        return f"Queue: {ordered} items prioritized"


def _skip_kind_counts(plan: PlanModel) -> tuple[int, int, int, int]:
    """Return total skipped plus temporary/permanent/false-positive counts."""
    skipped = coerce_mapping(plan.get("skipped"))
    total_skipped = len(skipped)
    kind_counts = {
        kind: sum(1 for entry in skipped.values() if entry.get("kind") == kind)
        for kind in USER_SKIP_KINDS
    }
    return (
        total_skipped,
        kind_counts["temporary"],
        kind_counts["permanent"],
        kind_counts["false_positive"],
    )


def _print_cluster_summary(plan: PlanModel, *, active: str | None) -> None:
    """Print cluster counts and focused cluster details."""
    clusters = coerce_mapping(plan.get("clusters"))
    print(f"  Clusters:         {len(clusters)}")
    if not clusters:
        return
    for name, cluster in clusters.items():
        desc = cluster.get("description") or ""
        member_count = len(cluster_issue_ids(cluster))
        marker = " (focused)" if name == active else ""
        desc_str = f" — {desc}" if desc else ""
        print(f"    {name}: {member_count} items{desc_str}{marker}")


def _print_commit_tracking(plan: PlanModel) -> None:
    """Print commit-tracking summary when enabled and populated."""
    cfg = load_config()
    if not cfg.get("commit_tracking_enabled", True):
        return
    ct = commit_tracking_summary(plan)
    if ct["total"] <= 0:
        return
    pr_num = cfg.get("commit_pr", 0)
    pr_str = f"  PR: #{pr_num}" if pr_num else ""
    print(
        f"  Commit tracking:  {ct['uncommitted']} uncommitted, "
        f"{ct['committed']} committed ({ct['total']} issues){pr_str}"
    )


def _cmd_plan_show(args: argparse.Namespace) -> None:
    """Show plan metadata summary."""
    plan = load_plan()
    runtime = command_runtime(args)

    queue_line = _plan_queue_line(runtime.state, plan)
    total_skipped, temp_count, perm_count, fp_count = _skip_kind_counts(plan)
    active = plan.get("active_cluster")
    superseded = len(coerce_mapping(plan.get("superseded")))

    described, noted = annotation_counts(plan)

    print(colorize("  Living Plan Status", "bold"))
    print(colorize("  " + "─" * 40, "dim"))
    print(f"  {queue_line}")
    if total_skipped:
        print(f"  Skipped:          {total_skipped} (temp: {temp_count}, wontfix: {perm_count}, fp: {fp_count})")
    else:
        print("  Skipped:          0")
    _print_cluster_summary(plan, active=active)
    if described or noted:
        print(f"  Annotations:      {described} described, {noted} noted")
    if active:
        print(f"  Focus:            {active}")
    if superseded:
        print(f"  Scan drift:       {superseded} (no longer actionable in current state)")

    _print_commit_tracking(plan)


def _cmd_plan_reset(args: argparse.Namespace) -> None:
    """Reset the plan to empty."""
    with plan_lock():
        plan = load_plan()
        queue_len = len(coerce_sequence(plan.get("queue_order")))
        cluster_count = len(coerce_mapping(plan.get("clusters")))
        reset_plan(plan)
        append_log_entry(
            plan, "reset", actor="user",
            detail={"previous_queue_size": queue_len, "previous_cluster_count": cluster_count},
        )
        save_plan(plan)
    print(colorize("  Plan reset to empty.", "green"))


_PLAN_ACTION_HANDLERS = {
    "show": _cmd_plan_show,
    "queue": cmd_plan_queue,
    "reset": _cmd_plan_reset,
    "reorder": cmd_plan_reorder,
    "promote": cmd_plan_promote,
    "describe": cmd_plan_describe,
    "resolve": cmd_plan_resolve,
    "note": cmd_plan_note,
    "focus": cmd_plan_focus,
    "skip": cmd_plan_skip,
    "unskip": cmd_plan_unskip,
    "protect": cmd_plan_protect,
    "unprotect": cmd_plan_unprotect,
    "backlog": cmd_plan_backlog,
    "reopen": cmd_plan_reopen,
    "cluster": cmd_cluster_dispatch,
    "triage": cmd_plan_triage,
    "scan-gate": cmd_plan_scan_gate,
    "commit-log": cmd_commit_log_dispatch,
    "policy": cmd_policy_dispatch,
    "repair-state": cmd_plan_repair_state,
    "apply": cmd_plan_apply,
    "schema": cmd_plan_schema,
}


# `schema` produces a machine-readable document, so `--output` can hold it.
# `apply` is deliberately absent: it mutates the plan, and even `--dry-run`
# emits its summary to stdout directly rather than through the artifact door.
_PLAN_OUTPUT_ACTIONS = frozenset({"queue", "show", "schema"})

_PLAN_OUTPUT_CLUSTER_ACTIONS = frozenset({"export"})

_PLAN_OUTPUT_INVOCATIONS = (
    "amussis plan --output FILE",
    "amussis plan --output FILE queue",
    "amussis plan --output FILE show",
    "amussis plan --output FILE schema",
    "amussis plan --output FILE cluster export NAME",
)


def _plan_output_capable(plan_action: str, args: argparse.Namespace) -> bool:
    """Whether this plan invocation produces a document ``--output`` can hold."""
    if plan_action in _PLAN_OUTPUT_ACTIONS:
        return True
    if plan_action == "cluster":
        return getattr(args, "cluster_action", None) in _PLAN_OUTPUT_CLUSTER_ACTIONS
    return False


def _plan_command_label(plan_action: str, args: argparse.Namespace) -> str:
    """The command as the user typed it, e.g. ``plan cluster export``."""
    if plan_action == "cluster":
        cluster_action = getattr(args, "cluster_action", None)
        if cluster_action:
            return f"{plan_action} {cluster_action}"
    return plan_action


def _write_report_to_file(
    handler, args: argparse.Namespace, output: str
) -> None:
    """Run a report handler and write its output to ``output`` instead of stdout.

    The report is captured, not printed: with ``--output`` the file is the
    artifact, so stdout stays empty and the confirmation goes to stderr — the
    convention ``next --output`` already follows. A refusal (existing file,
    failed write) leaves no file behind and no report on stdout.
    """
    output_path = Path(output)
    if output_path.exists():
        raise UsageError(
            f"{output} already exists — refusing to overwrite. "
            f"Delete it first (`rm {output}`), or choose a different filename."
        )
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        handler(args)
    _write_plan_artifact(output, buffer.getvalue(), what="plan output")
    print(
        colorize(f"  Plan output written to {output}", "green", stream=sys.stderr),
        file=sys.stderr,
    )


def _queue_json_mode(args: argparse.Namespace) -> bool:
    """Whether ``plan queue`` was asked for the machine document."""
    return bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )


def _emit_queue_json_error(
    plan_action: str | None, args: argparse.Namespace, exc: CommandError
) -> None:
    """Emit one queue refusal document after stdout capture unwinds."""
    if (
        plan_action == "queue"
        and _queue_json_mode(args)
        and not exc.document_emitted
    ):
        emit_document(plan_queue_error_payload(exc))
        exc.document_emitted = True


def cmd_plan(args: argparse.Namespace) -> None:
    """Dispatch plan subcommand or generate markdown output."""
    plan_action = getattr(args, "plan_action", None)
    if plan_action is None:
        _cmd_plan_generate(args)
        return

    handler = _PLAN_ACTION_HANDLERS.get(plan_action)
    if handler is None:
        raise UsageError(
            f"Unknown plan action: {plan_action}. "
            "Run `amussis plan --help` for the available actions."
        )

    output = getattr(args, "output", None)
    try:
        _refuse_empty_output(output)
        if not output:
            handler(args)
            return

        if not _plan_output_capable(plan_action, args):
            command = _plan_command_label(plan_action, args)
            raise UsageError(
                f"--output is not supported by `plan {command}`: that subcommand "
                f"produces no document to write. Supported invocations: "
                + ", ".join(_PLAN_OUTPUT_INVOCATIONS)
                + f". To keep the output of `plan {command}`, redirect stdout "
                f"instead: `amussis plan {command} > file.txt`."
            )

        _write_report_to_file(handler, args, output)
    except CommandError as exc:
        # Output capture can swallow the queue handler's own error document;
        # emit it after unwinding. Pre-dispatch output refusals take the same
        # path so JSON callers never get empty stdout.
        _emit_queue_json_error(plan_action, args, exc)
        raise

__all__ = ["cmd_plan", "cmd_plan_output"]
