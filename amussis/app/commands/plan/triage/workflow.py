"""Triage workflow orchestration for command routing and stage dispatch."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize, safe_block
from amussis.engine.plan_triage import TRIAGE_CMD_STRATEGIZE

from .confirmations.router import cmd_confirm_stage
from .display.dashboard import cmd_triage_dashboard
from .lifecycle import ensure_triage_started
from amussis.engine._plan.triage.review_coverage import ensure_active_triage_issue_ids
from amussis.app.runners.triage.orchestrator_claude import run_claude_orchestrator
from amussis.app.runners.triage.orchestrator_codex_pipeline import run_codex_pipeline
from amussis.app.runners.triage.rovodev_pipeline import run_rovodev_pipeline
from amussis.app.runners.triage.orchestrator_common import parse_only_stages
from amussis.app.runners.triage.stage_prompts import cmd_stage_prompt
from amussis.app.runners.triage.stage_prompts_validation import render_validation_requirements
from .services import TriageServices, plan_lock_scope
from amussis.engine._plan.triage.stage_queue import has_triage_in_queue, inject_triage_stages
from .stages.completion import cmd_confirm_existing, cmd_triage_complete
from .stages.commands import run_stage_command
from amussis.base.coercions import coerce_mapping


def _cmd_triage_start(
    args: argparse.Namespace,
    *,
    state: dict,
    services: TriageServices,
) -> None:
    """Manually inject triage stage IDs into the queue and clear prior stages."""
    # The start path saves the document it loads inside (and triage auto-start
    # saves it again), so the load and every save are one critical section
    # against the scan's post-scan reconcile.
    with plan_lock_scope(services):
        _start_triage_locked(args, state=state, services=services)

def _start_triage_locked(
    args: argparse.Namespace,
    *,
    state: dict,
    services: TriageServices,
) -> None:
    plan = services.load_plan()

    if has_triage_in_queue(plan):
        print(colorize("  Planning mode stages are already in the queue.", "yellow"))
        meta = coerce_mapping(plan.get("epic_triage_meta"))
        stages = coerce_mapping(meta.get("triage_stages"))
        if stages:
            print(
                colorize(
                    f"  {len(stages)} stage(s) in progress - clearing to restart.",
                    "yellow",
                )
            )
            meta["triage_stages"] = {}
            ensure_active_triage_issue_ids(plan, state)
            inject_triage_stages(plan)
            services.save_plan(plan)
            services.append_log_entry(
                plan,
                "triage_start",
                actor="user",
                detail={"action": "restart", "cleared_stages": list(stages.keys())},
            )
            services.save_plan(plan)
            print(colorize("  Stages cleared. Begin with strategize:", "green"))
        else:
            ensure_active_triage_issue_ids(plan, state)
            inject_triage_stages(plan)
            services.save_plan(plan)
            print(colorize("  Begin with strategize:", "green"))
        print(colorize(f"    {TRIAGE_CMD_STRATEGIZE}", "dim"))
        return

    attestation: str | None = getattr(args, "attestation", None)
    start_outcome = ensure_triage_started(
        plan,
        services=services,
        state=state,
        attestation=attestation,
        log_action="triage_start",
        log_actor="user",
        log_detail={"action": "start"},
        start_message="  Planning mode started (7 stages queued).",
        start_message_style="green",
    )
    if start_outcome.status == "blocked":
        return

    si = services.collect_triage_input(plan, state)
    review_issues = getattr(si, "review_issues", getattr(si, "open_issues", {}))
    print(f"  Open review issues: {len(review_issues)}")
    print(colorize("  Begin with strategize:", "dim"))
    print(colorize(f"    {TRIAGE_CMD_STRATEGIZE}", "dim"))


def _run_staged_runner(
    args: argparse.Namespace,
    *,
    services: TriageServices,
) -> None:
    runner = str(getattr(args, "runner", "codex")).strip().lower()
    try:
        stages_to_run = parse_only_stages(getattr(args, "only_stages", None))
    except ValueError as exc:
        # An unknown --only-stages value is bad input: the operator named a
        # stage this workflow does not have, and the fix is a different flag
        # value.  Exit 2 (usage), not 1.
        raise UsageError(str(exc)) from exc
    if runner == "claude":
        run_claude_orchestrator(args, services=services)
        return
    if runner == "codex":
        run_codex_pipeline(
            args,
            stages_to_run=stages_to_run,
            services=services,
        )
        return
    if runner == "rovodev":
        run_rovodev_pipeline(
            args,
            stages_to_run=stages_to_run,
            services=services,
        )
        return
    raise UsageError(
        f"Unknown runner: {runner}. Use 'codex', 'claude', or 'rovodev'.",
    )


def _run_dry_run(
    *,
    services: TriageServices,
    state: dict,
) -> None:
    plan = services.load_plan()
    si = services.collect_triage_input(plan, state)
    prompt = services.build_triage_prompt(si)
    existing_clusters = si.existing_clusters
    print(colorize("  Cluster triage - dry run", "bold"))
    print(colorize("  " + "─" * 60, "dim"))
    review_issues = getattr(si, "review_issues", getattr(si, "open_issues", {}))
    print(f"  Open review issues: {len(review_issues)}")
    print(f"  Existing clusters: {len(existing_clusters)}")
    print(f"  New since last: {len(si.new_since_last)}")
    print(f"  Resolved since last: {len(si.resolved_since_last)}")
    print(colorize("\n  Prompt that would be sent to LLM:", "dim"))
    print()
    print(safe_block(prompt))


def _read_report_file(report_file: str) -> str:
    """Read report text from a file path or raise ``UsageError``."""
    path = Path(report_file)
    if not path.is_file():
        raise UsageError(f"--report-file not found: {report_file}")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"Cannot read --report-file: {exc}") from exc


def _show_stage_requirements(args: argparse.Namespace) -> None:
    """Print stage validation requirements without requiring live plan state."""
    print(render_validation_requirements(getattr(args, "stage", None)))


def run_triage_workflow(
    args: argparse.Namespace,
    *,
    services: TriageServices,
    require_issue_inventory_fn: Callable[[dict], None],
) -> None:
    """Route `plan triage` args through one orchestration seam."""
    if getattr(args, "show_requirements", False):
        _show_stage_requirements(args)
        return

    # Resolve --report-file to --report (--report takes precedence)
    if not getattr(args, "report", None):
        report_file = getattr(args, "report_file", None)
        if report_file:
            args.report = _read_report_file(report_file)

    runtime = services.command_runtime(args)
    state = runtime.state
    require_issue_inventory_fn(state)

    if getattr(args, "stage_prompt", None) or getattr(args, "stage_prompt_preview", None):
        cmd_stage_prompt(args, services=services)
        return
    if getattr(args, "run_stages", False):
        _run_staged_runner(args, services=services)
        return
    if getattr(args, "start", False):
        _cmd_triage_start(args, state=state, services=services)
        return
    if getattr(args, "confirm", None):
        cmd_confirm_stage(args, services=services)
        return
    if getattr(args, "complete", False):
        cmd_triage_complete(args, services=services)
        return
    if getattr(args, "confirm_existing", False):
        cmd_confirm_existing(args, services=services)
        return

    stage = getattr(args, "stage", None)
    if run_stage_command(stage, args, services=services):
        return

    if getattr(args, "dry_run", False):
        _run_dry_run(services=services, state=state)
        return

    cmd_triage_dashboard(args, services=services)


__all__ = ["run_triage_workflow"]
