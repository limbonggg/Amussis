"""Shared dependency bundle for triage command modules."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Protocol

from amussis.app.commands.helpers.command_runtime import (
    CommandRuntime,
    command_runtime,
)
from amussis.app.commands.plan.save_transaction import PlanSaveTransaction
from amussis.engine.plan_state import (
    PlanModel,
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import append_log_entry
from amussis.engine.plan_triage import (
    TriageInput,
    build_triage_prompt,
    collect_triage_input,
    detect_recurring_patterns,
    extract_issue_citations,
)
from amussis.state_io import Issue, StateModel

IssueMap = dict[str, Issue]
RecurringPatternMap = dict[str, dict[str, list[str]]]


class AppendLogEntryFn(Protocol):
    """Typed callable contract for plan execution-log mutation."""

    def __call__(
        self,
        plan: PlanModel,
        action: str,
        *,
        issue_ids: list[str] | None = None,
        cluster_name: str | None = None,
        actor: str = "user",
        note: str | None = None,
        detail: Mapping[str, object] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class TriageServices:
    """Callables shared across triage handler modules.

    ``plan_lock`` guards the whole load-mutate-save sequence of one stage
    command. It is non-reentrant, so it is taken exactly once at the command
    entry point and the helpers those commands call must assume it is held.
    ``save_plan`` rotates ``state.json.bak`` once per bundle: the default
    factory hands out a :class:`PlanSaveTransaction`, so the first save of
    the command owns the rotation and the stage-record/log-entry saves that
    follow cannot overwrite the pre-transaction backup.
    """

    command_runtime: Callable[[argparse.Namespace], CommandRuntime]
    load_plan: Callable[[], PlanModel]
    save_plan: Callable[[PlanModel], None]
    collect_triage_input: Callable[[PlanModel, StateModel], TriageInput]
    detect_recurring_patterns: Callable[[IssueMap, IssueMap], RecurringPatternMap]
    append_log_entry: AppendLogEntryFn
    extract_issue_citations: Callable[[str, set[str]], set[str]]
    build_triage_prompt: Callable[[TriageInput], str]
    plan_lock: Callable[[], AbstractContextManager[None]] = plan_lock


def plan_lock_scope(services: TriageServices) -> AbstractContextManager[None]:
    """Return the plan lock for one stage command's load-mutate-save sequence.

    Taken once at the command entry point; the helpers it calls assume the lock
    is already held. A bundle without a ``plan_lock`` (callers that pass a
    reduced set of callables) gets a no-op scope.
    """
    lock = getattr(services, "plan_lock", None)
    return lock() if lock is not None else nullcontext()


def save_plan_with_log(
    services: TriageServices,
    plan: PlanModel,
    action: str,
    *,
    detail: Mapping[str, object] | None = None,
) -> None:
    """Persist a stage record and its execution-log entry in one write."""
    services.append_log_entry(plan, action, actor="user", detail=detail)
    services.save_plan(plan)


def default_triage_services() -> TriageServices:
    """Return the default runtime triage service bundle."""
    save_once = PlanSaveTransaction(save_plan)
    return TriageServices(
        command_runtime=command_runtime,
        load_plan=load_plan,
        save_plan=save_once,
        collect_triage_input=collect_triage_input,
        detect_recurring_patterns=detect_recurring_patterns,
        append_log_entry=append_log_entry,
        extract_issue_citations=extract_issue_citations,
        build_triage_prompt=build_triage_prompt,
    )


__all__ = [
    "TriageServices",
    "default_triage_services",
    "plan_lock_scope",
    "save_plan_with_log",
]
