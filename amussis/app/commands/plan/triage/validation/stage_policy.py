"""Public triage stage-policy operations shared by commands and runners.

The gates in this module refuse by raising, never by printing and returning
``False``: a refusal on stdout with exit 0 is read as progress by the agent
driving ``plan triage``, and the caller then walks into the next stage with a
gate it believes it cleared. See ``validation.refusals`` for the taxonomy.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass

from amussis.app.commands.helpers.command_runtime import CommandRuntime, command_runtime
from amussis.base.output.terminal import colorize
from amussis.engine.plan_triage import StagePrerequisite, TriageInput
from amussis.engine.plan_state import save_plan
from amussis.engine.plan_triage import collect_triage_input, detect_recurring_patterns
from amussis.state_io import utc_now

from ..confirmations.basic import observe_min_citations, validate_attestation_diagnostic
from amussis.engine.plan_triage import observe_dimension_breakdown
from amussis.engine.plan_triage import reflect_accounting_ids
from amussis.engine.plan_triage import (
    AutoConfirmStageRequest,
    require_prerequisite as _engine_require_prerequisite,
)
from amussis.engine.plan_triage import DecisionMessage
from ..stages.rendering import validate_and_report_reflect_accounting
from amussis.base.coercions import coerce_count, coerce_mapping, coerce_sequence
from .refusals import captured_stdout, refuse_blocked, refuse_usage, refusal_from_lines


@dataclass(frozen=True)
class ReflectAutoConfirmDeps:
    """Dependency bundle for reflect auto-confirm flows."""

    triage_input: TriageInput | None = None
    command_runtime_fn: Callable[[argparse.Namespace], CommandRuntime] | None = None
    collect_triage_input_fn: Callable[..., TriageInput] = collect_triage_input
    detect_recurring_patterns_fn: Callable[[dict[str, dict], dict[str, dict]], dict[str, dict]] = detect_recurring_patterns
    save_plan_fn: object | None = None


def require_prerequisite(
    stages: dict,
    *,
    flow: str,
    messages: dict[str, tuple[str, str]],
) -> bool:
    """Refuse a triage flow whose prerequisites are not satisfied.

    The decision core emits the ``(blocked_heading, command_hint)`` pair it
    wants the operator to read; collecting those lines instead of rendering
    them keeps the refusal on the exception, where the CLI puts it on stderr.
    """
    emitted: list[DecisionMessage] = []
    ok = _engine_require_prerequisite(
        stages,
        flow=flow,
        messages=messages,
        emit=emitted.append,
    )
    if ok:
        return True
    raise refuse_blocked(
        refusal_from_lines(message.text for message in emitted)
        or f"Cannot {flow}: prerequisites are not satisfied."
    )


def _require_attestation(
    request: AutoConfirmStageRequest, attestation: str | None
) -> str:
    if not attestation or not attestation.strip():
        raise refuse_blocked(
            f"{request.blocked_heading}\n"
            f"  Run: {request.confirm_cmd}\n"
            f"  {request.inline_hint}"
        )
    return attestation.strip()


def _validate_stage_attestation(
    request: AutoConfirmStageRequest, confirmed_text: str
) -> None:
    validation_err = validate_attestation_diagnostic(
        confirmed_text,
        request.stage_name,
        dimensions=request.dimensions,
        cluster_names=request.cluster_names,
    )
    if validation_err:
        raise refuse_usage(validation_err.display)


def _validate_observe_citations(stage_record: dict) -> None:
    observe_count = coerce_count(stage_record.get("issue_count"))
    min_citations = observe_min_citations(observe_count or 0)
    cited = coerce_sequence(stage_record.get("cited_ids"))
    if len(cited) < min_citations:
        raise refuse_blocked(
            f"Cannot auto-confirm observe: only {len(cited)} issue ID(s) cited "
            f"in report (need {min_citations}+).\n"
            "  Cite at least 10% of issues or 5, whichever is smaller. "
            "Re-record observe with more issue citations, then confirm."
        )


def confirm_stage(
    *,
    plan: dict,
    stage_record: dict,
    attestation: str | None,
    request: AutoConfirmStageRequest,
    save_plan_fn=None,
    utc_now_fn=None,
) -> bool:
    """Auto-confirm one recorded stage with a validated attestation.

    The caller must hold the plan lock: this saves ``plan``, which was loaded
    by the caller before the confirmation was validated.

    An unconfirmed stage with no attestation is a workflow
    gate — exit ``3``, because re-running the same command cannot clear it.
    An attestation that fails content validation is the caller's input — exit
    ``2``, because rewriting the argument clears it.
    """
    resolved_save_plan = save_plan_fn or save_plan
    resolved_utc_now = utc_now_fn or utc_now
    if stage_record.get("confirmed_at"):
        return True
    confirmed_text = _require_attestation(request, attestation)
    _validate_stage_attestation(request, confirmed_text)
    if request.stage_name == "observe":
        _validate_observe_citations(stage_record)

    stage_record["confirmed_at"] = resolved_utc_now()
    stage_record["confirmed_text"] = confirmed_text
    resolved_save_plan(plan)
    print(colorize(f"  ✓ {request.stage_label} auto-confirmed via --attestation.", "green"))
    return True


def auto_confirm_observe_if_attested(
    *,
    plan: dict,
    stages: dict,
    attestation: str | None,
    triage_input,
    save_plan_fn=None,
    utc_now_fn=None,
) -> bool:
    """Auto-confirm observe inline when the report already exists."""
    observe_stage = stages.get("observe")
    if not isinstance(observe_stage, dict):
        raise refuse_blocked(
            "Cannot reflect: observe stage not recorded.\n"
            '  Run: amussis plan triage --stage observe --report "..."'
        )
    _by_dim, dim_names = observe_dimension_breakdown(triage_input)
    return confirm_stage(
        plan=plan,
        stage_record=observe_stage,
        attestation=attestation,
        request=AutoConfirmStageRequest(
            stage_name="observe",
            stage_label="Observe",
            blocked_heading="Cannot reflect: observe stage not confirmed.",
            confirm_cmd="amussis plan triage --confirm observe",
            inline_hint="Or pass --attestation to auto-confirm observe inline.",
            dimensions=dim_names,
        ),
        save_plan_fn=save_plan_fn,
        utc_now_fn=utc_now_fn,
    )


def _resolve_reflect_triage_input(
    args: argparse.Namespace,
    plan: dict,
    deps: ReflectAutoConfirmDeps,
) -> TriageInput:
    if deps.triage_input is not None:
        return deps.triage_input
    runtime_factory = deps.command_runtime_fn or command_runtime
    runtime = runtime_factory(args)
    return deps.collect_triage_input_fn(plan, runtime.state)


def _validate_reflect_accounting(
    *,
    plan: dict,
    reflect_stage: dict,
    triage_input: TriageInput,
) -> None:
    review_issues = triage_input.review_issues
    accounting_ids = reflect_accounting_ids(
        set(review_issues.keys()),
        coerce_mapping(
            coerce_mapping(plan.get("epic_triage_meta")).get("issue_dispositions")
        ),
    )
    (accounting_ok, cited_ids, missing_ids, duplicate_ids), accounting_report = captured_stdout(
        validate_and_report_reflect_accounting,
        report=str(reflect_stage.get("report", "")),
        valid_ids=accounting_ids,
    )
    if not accounting_ok:
        raise refuse_blocked(
            accounting_report
            or "Cannot organize: the recorded reflect report does not account for every open review issue."
        )
    reflect_stage["cited_ids"] = sorted(cited_ids)
    reflect_stage["missing_issue_ids"] = missing_ids
    reflect_stage["duplicate_issue_ids"] = duplicate_ids


def _reflect_dimensions(triage_input: TriageInput, recurring: dict | None) -> list[str]:
    _by_dim, observe_dims = observe_dimension_breakdown(triage_input)
    recurring_keys = list(recurring.keys()) if recurring else []
    return sorted(set(recurring_keys + observe_dims))


def _manual_cluster_names(plan: dict) -> list[str]:
    return [
        name
        for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if not cluster.get("auto")
    ]


def auto_confirm_reflect_for_organize(
    *,
    args: argparse.Namespace,
    plan: dict,
    stages: dict,
    attestation: str | None,
    deps: ReflectAutoConfirmDeps | None = None,
    utc_now_fn=None,
) -> bool:
    """Auto-confirm reflect after validating its issue accounting."""
    reflect_stage = stages.get("reflect")
    if not isinstance(reflect_stage, dict):
        raise refuse_blocked(
            "Cannot organize: reflect stage not recorded.\n"
            '  Run: amussis plan triage --stage reflect --report "..."'
        )

    resolved_deps = deps or ReflectAutoConfirmDeps()
    triage_input = _resolve_reflect_triage_input(args, plan, resolved_deps)
    _validate_reflect_accounting(
        plan=plan, reflect_stage=reflect_stage, triage_input=triage_input
    )
    recurring = resolved_deps.detect_recurring_patterns_fn(
        triage_input.review_issues,
        triage_input.resolved_issues,
    )
    return confirm_stage(
        plan=plan,
        stage_record=reflect_stage,
        attestation=attestation,
        request=AutoConfirmStageRequest(
            stage_name="reflect",
            stage_label="Reflect",
            blocked_heading="Cannot organize: reflect stage not confirmed.",
            confirm_cmd="amussis plan triage --confirm reflect",
            inline_hint="Or pass --attestation to auto-confirm reflect inline.",
            dimensions=_reflect_dimensions(triage_input, recurring),
            cluster_names=_manual_cluster_names(plan),
        ),
        save_plan_fn=resolved_deps.save_plan_fn,
        utc_now_fn=utc_now_fn,
    )


__all__ = [
    "AutoConfirmStageRequest",
    "ReflectAutoConfirmDeps",
    "StagePrerequisite",
    "auto_confirm_observe_if_attested",
    "auto_confirm_reflect_for_organize",
    "confirm_stage",
    "require_prerequisite",
]
