"""Resolve command handler for plan overrides."""

from __future__ import annotations

import argparse

from amussis.engine.plan_state import PlanModel
from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    show_note_length_requirement,
    validate_attestation,
    validate_note_length,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.resolve.cmd import cmd_resolve
from amussis.base.exception_sets import (
    CommandError,
    EXIT_USAGE,
    PLAN_LOAD_EXCEPTIONS,
    PlanGateBlockedError,
)
from amussis.engine.plan_state import STRATEGY_PREFIX
from amussis.engine._work_queue.core import ATTEST_EXAMPLE
from amussis.engine.plan_state import load_plan

from amussis.engine.plan_ops import split_synthetic_patterns

from .resolve_helpers import (
    check_cluster_guard,
    refuse_protected_resolution,
)

from .resolve_workflow import resolve_workflow_patterns


def cmd_plan_resolve(args: argparse.Namespace) -> None:
    """Mark issues as fixed and delegate to resolve command UX."""
    patterns: list[str] = getattr(args, "patterns", [])
    attestation: str | None = getattr(args, "attest", None)
    note: str | None = getattr(args, "note", None)

    if getattr(args, "confirm", False):
        if not note:
            raise CommandError(
                "  --confirm requires --note to describe what you did.",
                exit_code=EXIT_USAGE,
            )
        attestation = f"I have actually {note} and I am not gaming the score."
        args.attest = attestation

    strategy_state = None
    if any(pattern.startswith(STRATEGY_PREFIX) for pattern in patterns):
        strategy_state = command_runtime(args).state
    synthetic_ids, real_patterns = split_synthetic_patterns(patterns, state=strategy_state)

    if real_patterns or not synthetic_ids:
        if not validate_note_length(note):
            show_note_length_requirement(note)
            raise CommandError(
                "Note does not meet the minimum length.",
                exit_code=EXIT_USAGE,
            )
        if not validate_attestation(attestation):
            show_attestation_requirement("Plan resolve", attestation, ATTEST_EXAMPLE)
            raise CommandError(
                "Attestation is missing required keyword(s).",
                exit_code=EXIT_USAGE,
            )

    save_once = None
    if synthetic_ids:
        workflow_state = strategy_state
        if real_patterns and workflow_state is None:
            workflow_state = command_runtime(args).state
        workflow_outcome = resolve_workflow_patterns(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            state=workflow_state,
        )
        if workflow_outcome.status == "blocked":
            raise PlanGateBlockedError(
                "Workflow resolution was blocked; nothing was resolved."
            )
        if workflow_outcome.status == "handled":
            return
        patterns = workflow_outcome.remaining_patterns
        save_once = workflow_outcome.save_transaction
        args.patterns = patterns

    plan: PlanModel | None = None
    try:
        runtime = command_runtime(args)
        state = runtime.state
        plan = load_plan()
        if check_cluster_guard(patterns, plan, state):
            raise PlanGateBlockedError(
                "Cluster guard refused the request; nothing was resolved."
            )
        refuse_protected_resolution(plan, patterns, state)
    except PLAN_LOAD_EXCEPTIONS:
        plan = None

    resolve_args = argparse.Namespace(
        status="fixed",
        patterns=patterns,
        note=note,
        attest=attestation,
        force_resolve=bool(getattr(args, "force_resolve", False)),
        state=getattr(args, "state", None),
        lang=getattr(args, "lang", None),
        path=getattr(args, "path", None),
        exclude=getattr(args, "exclude", None),
    )

    if save_once is not None:
        resolve_args.plan_save_transaction = save_once
    cmd_resolve(resolve_args)


__all__ = ["cmd_plan_resolve"]
