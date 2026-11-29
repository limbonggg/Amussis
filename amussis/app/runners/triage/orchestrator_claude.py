"""Claude orchestrator mode instructions."""

from __future__ import annotations

import argparse

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import colorize

from amussis.engine._plan.triage.stage_queue import has_triage_in_queue, inject_triage_stages
from amussis.app.commands.plan.triage.lifecycle import TriageLifecycleDeps, ensure_triage_started
from amussis.app.commands.plan.triage.services import TriageServices, default_triage_services, plan_lock_scope
from .orchestrator_common import STAGES


def run_claude_orchestrator(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Print orchestrator instructions for Claude Code agent."""
    resolved_services = services or default_triage_services()
    _repo_root = get_project_root()
    state = None
    if hasattr(resolved_services, "command_runtime"):
        runtime = resolved_services.command_runtime(args)
        state = runtime.state
    # Auto-start writes the document loaded here, so the load and its saves are
    # one critical section; the reload below then sees what it wrote.
    with plan_lock_scope(resolved_services):
        plan = resolved_services.load_plan()
        start_outcome = ensure_triage_started(
            plan,
            services=resolved_services,
            state=state,
            attestation=getattr(args, "attestation", None),
            log_action="triage_auto_start",
            log_actor="system",
            log_detail={
                "source": "runner_auto_start",
                "runner": "claude",
                "injected_stage_ids": list(STAGES),
            },
            start_message="  Planning mode auto-started.",
            deps=TriageLifecycleDeps(
                has_triage_in_queue=has_triage_in_queue,
                inject_triage_stages=inject_triage_stages,
            ),
        )
    if getattr(start_outcome, "status", None) == "blocked":
        return
    plan = resolved_services.load_plan()

    print(colorize("\n  Claude triage orchestrator mode.", "bold"))
    print(colorize("  " + "─" * 60, "dim"))
    print(colorize("  You are the orchestrator. For each stage, launch a subagent.\n", "cyan"))
    print("  For each stage (strategize → observe → reflect → organize → enrich → sense-check):\n")
    print("    1. Get the prompt:")
    print("       amussis plan triage --stage-prompt <stage>\n")
    print("    2. Launch a subagent (Agent tool) with that prompt.\n")
    print("    3. Verify the stage was recorded:")
    print("       amussis plan triage\n")
    print("    4. Confirm:")
    print('       amussis plan triage --confirm <stage> --attestation "..."\n')
    print("    5. Proceed to the next stage.\n")
    print("  After all 6 stages:")
    print('    amussis plan triage --complete --strategy "..." --attestation "..."\n')
    print(colorize("  Key rules:", "yellow"))
    print("    - ONE subagent per stage. Don't combine stages.")
    print("    - Check the dashboard between stages.")
    print("    - Strategize runs first as a single agent; no parallelization needed.")
    print("    - Observe subagent should use sub-subagents (one per dimension group).")
    print("    - Enrich subagent should use sub-subagents (one per cluster).")
    print("    - Sense-check launches THREE subagents (content + structure + value).")
    print("    - If a stage fails validation, fix and re-record.")


__all__ = ["run_claude_orchestrator"]
