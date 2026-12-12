"""backlog command: show open backlog items outside the execution queue."""

from __future__ import annotations

import argparse
import sys

from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.guardrails import (
    print_triage_guardrail_info,
    print_triage_state_line,
)
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.base.output.emit import emit_warning
from amussis.base.tooling import check_config_staleness
from amussis.engine.plan_state import load_plan
from amussis.engine.work_queue import build_backlog_queue

from amussis.app.commands.next.queue_flow import (
    BACKLOG_QUEUE_VIEW,
    QueueRenderDeps,
    build_and_render_queue,
)


def cmd_backlog(args: argparse.Namespace) -> None:
    """Show backlog items that are not currently part of the execution queue."""
    runtime = command_runtime(args)
    state = runtime.state
    settings = runtime.settings
    require_issue_inventory(state)

    config_warning = check_config_staleness(runtime.config)
    if config_warning:
        emit_warning(config_warning)

    plan = load_plan()
    if getattr(args, "format", "terminal") == "terminal":
        # Backlog hands out direct resolve commands outside the queue; while
        # triage is pending that bypasses the review gate ``next`` enforces,
        # so the guardrail banner + terse state line belong on this surface.
        advisory_stream = (
            sys.stderr if getattr(args, "output", None) else sys.stdout
        )
        print_triage_guardrail_info(
            plan=plan, state=state, stream=advisory_stream
        )
        print_triage_state_line(plan=plan, state=state, stream=advisory_stream)

    build_and_render_queue(
        args,
        state,
        settings,
        view=BACKLOG_QUEUE_VIEW,
        deps=QueueRenderDeps(
            resolve_lang_fn=resolve_lang,
            load_plan_fn=lambda: plan,
            build_work_queue_fn=build_backlog_queue,
            write_query_fn=write_query,
        ),
    )


__all__ = ["BACKLOG_QUEUE_VIEW", "QueueRenderDeps", "build_and_render_queue", "cmd_backlog"]
