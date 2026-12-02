"""Stage execution collaborators for the Codex triage pipeline."""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from amussis.engine.plan_triage import compute_triage_progress

from amussis.app.commands.plan.triage.services import TriageServices
from amussis.engine._plan.triage.validation.organize_policy import (
    validate_organize_against_reflect_ledger,
)
from amussis.engine._plan.triage.validation.reflect_accounting import (
    analyze_reflect_issue_accounting,
)
from amussis.app.commands.plan.triage.stages.rendering import validate_and_report_reflect_accounting
from .codex_runner import run_triage_stage
from .orchestrator_codex_observe import run_observe
from .orchestrator_codex_pipeline_context import StageRunContext
from .orchestrator_codex_pipeline_stage_run import (
    StageExecutionDependencies,
    StageExecutionResult,
    StageHandler,
    _build_subprocess_prompt,
    _execute_parallel_stage,
    _failure_result,
    _record_stage_report,
    _resolve_subprocess_artifacts,
    _run_subprocess_stage,
    build_reflect_repair_prompt,
    repair_reflect_report_if_needed,
)
from .orchestrator_codex_sense import run_sense_check
from .stage_prompts import build_stage_prompt
from .stage_prompts_instruction_shared import PromptMode
from amussis.base.coercions import coerce_mapping


def read_stage_output(output_file: Path) -> str:
    """Return stripped stage output text, or an empty string when unreadable."""
    try:
        return output_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _record_observe_report(
    report: str,
    args: argparse.Namespace,
    services: TriageServices,
) -> None:
    from amussis.app.commands.plan.triage.stages.commands import cmd_stage_observe

    record_args = argparse.Namespace(
        stage="observe",
        report=report,
        state=getattr(args, "state", None),
    )
    cmd_stage_observe(record_args, services=services)


def _record_strategize_report(
    report: str,
    args: argparse.Namespace,
    services: TriageServices,
) -> None:
    from amussis.app.commands.plan.triage.stages.commands import cmd_stage_strategize

    record_args = argparse.Namespace(
        stage="strategize",
        report=report,
        state=getattr(args, "state", None),
    )
    cmd_stage_strategize(record_args, services=services)


def _record_reflect_report(
    report: str,
    args: argparse.Namespace,
    services: TriageServices,
) -> None:
    from amussis.app.commands.plan.triage.stages.commands import cmd_stage_reflect

    record_args = argparse.Namespace(
        stage="reflect",
        report=report,
        state=getattr(args, "state", None),
    )
    cmd_stage_reflect(record_args, services=services)


def _record_sense_check_report(
    report: str,
    args: argparse.Namespace,
    services: TriageServices,
) -> None:
    from amussis.app.commands.plan.triage.stages.commands import cmd_stage_sense_check

    record_args = argparse.Namespace(
        stage="sense-check",
        report=report,
        state=getattr(args, "state", None),
        value_targets=getattr(args, "sense_check_value_targets", None),
    )
    cmd_stage_sense_check(record_args, services=services)


DEFAULT_STAGE_HANDLERS: dict[str, StageHandler] = {
    "strategize": StageHandler(
        record_report=_record_strategize_report,
        prompt_mode="output_only",
    ),
    "observe": StageHandler(
        run_parallel=lambda context: run_observe(
            si=context.triage_input,
            repo_root=context.repo_root,
            prompts_dir=context.prompts_dir,
            output_dir=context.output_dir,
            logs_dir=context.logs_dir,
            timeout_seconds=context.timeout_seconds,
            dry_run=context.dry_run,
            append_run_log=context.append_run_log,
            strategist_briefing=coerce_mapping(
                context.plan.get("epic_triage_meta")
            ).get("strategist_briefing", {}),
        ),
        record_report=_record_observe_report,
    ),
    "reflect": StageHandler(
        record_report=_record_reflect_report,
    ),
    "organize": StageHandler(
        prompt_mode="self_record",
    ),
    "enrich": StageHandler(
        prompt_mode="self_record",
    ),
    "sense-check": StageHandler(
        run_parallel=lambda context: run_sense_check(
            plan=dict(context.plan),
            repo_root=context.repo_root,
            prompts_dir=context.prompts_dir,
            output_dir=context.output_dir,
            logs_dir=context.logs_dir,
            timeout_seconds=context.timeout_seconds,
            dry_run=context.dry_run,
            cli_command=context.cli_command,
            apply_updates=True,
            reload_plan=context.services.load_plan,
            append_run_log=context.append_run_log,
            state=context.state,
        ),
        record_report=_record_sense_check_report,
    ),
}


def default_stage_execution_dependencies() -> StageExecutionDependencies:
    """Construct the default stage execution dependency set."""
    return StageExecutionDependencies(
        build_stage_prompt=build_stage_prompt,
        run_triage_stage=run_triage_stage,
        read_stage_output=read_stage_output,
        analyze_reflect_issue_accounting=analyze_reflect_issue_accounting,
        validate_reflect_issue_accounting=validate_and_report_reflect_accounting,
    )


def stage_report_recorded(plan: Mapping[str, Any], stage: str) -> bool:
    """True when the plan contains a persisted report for the given stage."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    return bool(
        coerce_mapping(stages.get(stage)).get("report", "")
    )


def preflight_stage(
    *,
    stage: str,
    prompt_mode: PromptMode = "output_only",
    plan: Mapping[str, Any],
    triage_input: Any,
    dry_run: bool,
    append_run_log: Callable[[str], None],
    validate_reflect_issue_accounting: Callable[
        ...,
        tuple[bool, set[str], list[str], list[str]],
    ],
) -> tuple[bool, str | None]:
    """Fail fast when a requested stage has invalid upstream prerequisites."""
    if dry_run and stage in {"organize", "sense-check"}:
        return True, None

    if stage == "sense-check":
        meta = coerce_mapping(plan.get("epic_triage_meta"))
        stages = coerce_mapping(meta.get("triage_stages"))
        progress = compute_triage_progress(stages)
        if "sense-check" in stages or progress.current_stage == "sense-check":
            return True, None
        reason = "enrich_not_confirmed"
        append_run_log(f"stage-preflight-failed stage={stage} reason={reason}")
        return False, reason

    if stage != "organize":
        return True, None
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    reflect_report = str(coerce_mapping(stages.get("reflect")).get("report") or "")
    accounting_ok, _cited, missing_ids, duplicate_ids = validate_reflect_issue_accounting(
        report=reflect_report,
        valid_ids=set(
            getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {})).keys()
        ),
    )
    if not accounting_ok:
        reason_parts: list[str] = []
        if missing_ids:
            reason_parts.append(f"missing={len(missing_ids)}")
        if duplicate_ids:
            reason_parts.append(f"duplicates={len(duplicate_ids)}")
        reason = "reflect_accounting_invalid"
        if reason_parts:
            reason = f"{reason}({' '.join(reason_parts)})"
        append_run_log(f"stage-preflight-failed stage={stage} reason={reason}")
        return False, reason

    if prompt_mode == "self_record":
        return True, None

    ledger_mismatches = validate_organize_against_reflect_ledger(
        plan=dict(plan), stages=stages,
    )
    if ledger_mismatches:
        mismatch_types = set()
        for m in ledger_mismatches:
            mismatch_types.add(m.expected_decision)
        reason = f"reflect_ledger_mismatch(count={len(ledger_mismatches)} types={','.join(sorted(mismatch_types))})"
        append_run_log(f"stage-preflight-failed stage={stage} reason={reason}")
        return False, reason

    return True, None


def _record_stage_report_if_needed(
    *,
    context: StageRunContext,
    stage: str,
    handler: StageHandler | None,
    dependencies: StageExecutionDependencies,
    output_file: Path,
    elapsed: int,
    stages_data: Mapping[str, Any],
) -> StageExecutionResult:
    """Record subprocess output for stages that require orchestrator persistence."""
    if handler is None or handler.record_report is None:
        return StageExecutionResult(status="ready", payload={})

    report = dependencies.read_stage_output(output_file)
    if not report:
        return _failure_result(
            stage=stage,
            elapsed=elapsed,
            error="empty_stage_output",
            append_run_log=context.append_run_log,
            printed_message=f"  Stage {stage}: output file was empty after subprocess.",
        )

    if stage == "reflect":
        report, repair_error = repair_reflect_report_if_needed(
            report=report,
            triage_input=context.triage_input,
            prior_reports=context.prior_reports,
            repo_root=context.repo_root,
            prompts_dir=context.prompts_dir,
            output_dir=context.output_dir,
            logs_dir=context.logs_dir,
            cli_command=context.cli_command,
            timeout_seconds=context.timeout_seconds,
            append_run_log=context.append_run_log,
            dependencies=dependencies,
            stages_data=stages_data,
        )
        if repair_error:
            return _failure_result(
                stage=stage,
                elapsed=elapsed,
                error=repair_error,
                append_run_log=context.append_run_log,
                printed_message=f"  Stage {stage}: repair failed ({repair_error}).",
            )
        if not report:
            return _failure_result(
                stage=stage,
                elapsed=elapsed,
                error="reflect_repair_no_report",
                append_run_log=context.append_run_log,
            )

    refused = _record_stage_report(
        handler=handler,
        report=report,
        context=context,
        stage=stage,
        elapsed=elapsed,
    )
    if refused is not None:
        return refused
    plan_after_record = context.services.load_plan()
    if not stage_report_recorded(plan_after_record, stage):
        return _failure_result(
            stage=stage,
            elapsed=elapsed,
            error="stage_not_recorded",
            append_run_log=context.append_run_log,
            log_event="stage-record-failed",
            printed_message=f"  Stage {stage}: handler completed but did not persist the stage.",
        )
    context.append_run_log(
        f"stage-recorded stage={stage} elapsed={elapsed}s mode=orchestrator"
    )
    return StageExecutionResult(status="ready", payload={})


def _run_stage_subprocess_path(
    *,
    context: StageRunContext,
    stage: str,
    handler: StageHandler | None,
    prompt_mode: PromptMode,
    dependencies: StageExecutionDependencies,
) -> StageExecutionResult:
    prompt, stages_data = _build_subprocess_prompt(
        context=context,
        stage=stage,
        prompt_mode=prompt_mode,
        dependencies=dependencies,
    )
    subprocess_result = _run_subprocess_stage(
        context=context,
        stage=stage,
        prompt=prompt,
        dependencies=dependencies,
    )
    if subprocess_result.status != "ready":
        return subprocess_result

    subprocess_artifacts = _resolve_subprocess_artifacts(subprocess_result)
    if subprocess_artifacts is None:
        return _failure_result(
            stage=stage,
            elapsed=None,
            error="subprocess_output_missing",
        )
    output_file, elapsed = subprocess_artifacts

    return _record_stage_report_if_needed(
        context=context,
        stage=stage,
        handler=handler,
        dependencies=dependencies,
        output_file=output_file,
        elapsed=elapsed,
        stages_data=stages_data,
    )


def execute_stage(
    context: StageRunContext,
    *,
    handlers: Mapping[str, StageHandler],
    dependencies: StageExecutionDependencies,
) -> StageExecutionResult:
    """Execute one stage and return an explicit stage outcome."""
    stage = context.stage
    handler = handlers.get(stage)
    prompt_mode = handler.prompt_mode if handler is not None else "output_only"

    preflight_ok, preflight_reason = preflight_stage(
        stage=stage,
        prompt_mode=prompt_mode,
        plan=context.plan,
        triage_input=context.triage_input,
        dry_run=context.dry_run,
        append_run_log=context.append_run_log,
        validate_reflect_issue_accounting=dependencies.validate_reflect_issue_accounting,
    )
    if not preflight_ok:
        elapsed = int(time.monotonic() - context.stage_start)
        return _failure_result(
            stage=stage,
            elapsed=elapsed,
            error=preflight_reason or "stage_preflight_failed",
            printed_message=f"  Stage {stage}: blocked before launch ({preflight_reason}).",
        )

    parallel_result = _execute_parallel_stage(
        context=context,
        stage=stage,
        handler=handler,
    )
    if parallel_result.status != "ready":
        return parallel_result
    if parallel_result.used_parallel:
        return StageExecutionResult(status="ready", payload={})
    return _run_stage_subprocess_path(
        context=context,
        stage=stage,
        handler=handler,
        prompt_mode=prompt_mode,
        dependencies=dependencies,
    )


__all__ = [
    "DEFAULT_STAGE_HANDLERS",
    "StageExecutionResult",
    "StageExecutionDependencies",
    "StageHandler",
    "build_reflect_repair_prompt",
    "default_stage_execution_dependencies",
    "execute_stage",
    "preflight_stage",
    "read_stage_output",
    "repair_reflect_report_if_needed",
    "stage_report_recorded",
]
