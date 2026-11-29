"""next command: show next highest-priority queue items."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.guardrails import print_triage_guardrail_info
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.app.skill_docs import check_skill_version
from amussis.base.exception_sets import CommandError
from amussis.base.output.emit import emit_document, emit_warning
from amussis.base.tooling import check_config_staleness
from amussis.engine.plan_state import load_plan
from amussis.engine.planning.queue_policy import build_execution_queue

from .flow_helpers import resolve_cluster_focus
from .options import NextOptions
from .output import next_error_payload
from .queue_flow import EXECUTION_QUEUE_VIEW, QueueRenderDeps, build_and_render_queue
from .subjective import _low_subjective_dimensions

# Backward-compatible test seam: `next` now uses the execution queue wrapper.
build_work_queue = build_execution_queue


def cmd_next(args: argparse.Namespace) -> None:
    """Show next highest-priority queue items.

    A refusal in ``--format json`` mode writes a JSON error document to stdout
    *and* still raises, so the exit code and the prose remedy on stderr are
    unchanged. ``status`` already does this; ``next`` is the command the README
    puts in an agent's polling loop, and an empty stdout there is indistinguishable
    from a crash — the loop cannot tell "refused, run scan" from "the tool died".
    ``--format md`` keeps prose-only output because a markdown consumer reads
    stderr anyway.
    """
    try:
        _render_next(args)
    except CommandError as exc:
        if getattr(args, "format", "terminal") == "json":
            emit_document(next_error_payload(exc))
        raise


def _render_next(args: argparse.Namespace) -> None:
    """The queue render itself, with no error-document handling."""
    runtime = command_runtime(args)
    state = runtime.state
    config = runtime.config
    require_issue_inventory(state)

    skill_warning = check_skill_version()
    if skill_warning:
        emit_warning(skill_warning)
    config_warning = check_config_staleness(config)
    if config_warning:
        emit_warning(config_warning)

    # Validate an explicit ``--cluster`` before any stdout: a refused name is
    # bad input (exit 2) and must leave stdout empty, so it cannot come after
    # the triage banner.  The loaded plan is reused for the banner and the view.
    plan = load_plan()
    resolve_cluster_focus(
        plan,
        cluster_arg=getattr(args, "cluster", None),
        scope=getattr(args, "scope", None),
    )

    if getattr(args, "format", "terminal") == "terminal":
        print_triage_guardrail_info(plan=plan, state=state)
    build_and_render_queue(
        args,
        state,
        config,
        view=EXECUTION_QUEUE_VIEW,
        deps=QueueRenderDeps(
            resolve_lang_fn=resolve_lang,
            load_plan_fn=lambda: plan,
            build_work_queue_fn=build_work_queue,
            write_query_fn=write_query,
        ),
    )


__all__ = [
    "NextOptions",
    "_low_subjective_dimensions",
    "build_work_queue",
    "build_execution_queue",
    "build_and_render_queue",
    "cmd_next",
    "load_plan",
    "resolve_lang",
    "write_query",
]
