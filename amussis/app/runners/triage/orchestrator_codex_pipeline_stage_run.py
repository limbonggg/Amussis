"""Stage-run engine primitives for the Codex triage pipeline."""

from __future__ import annotations

import argparse
import inspect
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError
from amussis.base.output.emit import emit_error
from amussis.base.output.terminal import colorize
from amussis.base.prompt_text import fence_lines
from amussis.engine._plan.triage.validation.reflect_accounting import (
    display_reflect_issue_tokens,
)

from amussis.app.commands.plan.triage.services import TriageServices
from .codex_runner import TriageStageRunResult
from .orchestrator_codex_pipeline_context import StageRunContext
from .stage_prompts_instruction_shared import PromptMode


@dataclass(frozen=True)
class StageHandler:
    """Per-stage execution/record hooks for the codex triage pipeline."""

    run_parallel: Callable[[StageRunContext], TriageStageRunResult] | None = None
    record_report: Callable[[str, argparse.Namespace, TriageServices], None] | None = None
    prompt_mode: PromptMode = "output_only"


@dataclass(frozen=True)
class StageExecutionDependencies:
    """Dependency container for stage execution to support focused patching in tests."""

    build_stage_prompt: Callable[..., str]
    run_triage_stage: Callable[..., TriageStageRunResult]
    read_stage_output: Callable[[Path], str]
    analyze_reflect_issue_accounting: Callable[..., tuple[set[str], list[str], list[str]]]
    validate_reflect_issue_accounting: Callable[
        ...,
        tuple[bool, set[str], list[str], list[str]],
    ]


@dataclass(frozen=True)
class StageExecutionResult:
    """Explicit outcome model for one stage-execution step."""

    status: str
    payload: dict[str, Any]
    used_parallel: bool = False
    output_file: Path | None = None
    elapsed_seconds: int | None = None


def build_reflect_repair_prompt(
    *,
    triage_input: Any,
    prior_reports: Mapping[str, str],
    repo_root: Path,
    cli_command: str,
    original_report: str,
    missing_ids: list[str],
    duplicate_ids: list[str],
    build_stage_prompt_fn: Callable[..., str],
    stages_data: Mapping[str, Any] | None = None,
) -> str:
    """Build a targeted retry prompt for a reflect report that failed accounting.

    Three values here are repository-derived: the issue ids in
    ``missing_ids``/``duplicate_ids`` (they embed scanned file paths) and
    ``original_report`` (a previous model's output, quoting the same). The ids
    stay verbatim inside a fence so the ledger check can still match them; the
    report is fenced as data. ``base_prompt`` already carries its own notice and
    fences.
    """
    valid_ids = set(
        getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {})).keys()
    )
    missing_tokens = (
        ", ".join(display_reflect_issue_tokens(missing_ids, valid_ids=valid_ids)) or "none"
    )
    duplicate_tokens = (
        ", ".join(display_reflect_issue_tokens(duplicate_ids, valid_ids=valid_ids)) or "none"
    )
    base_prompt = build_stage_prompt_fn(
        "reflect",
        triage_input,
        dict(prior_reports),
        repo_root=repo_root,
        mode="output_only",
        cli_command=cli_command,
        stages_data=stages_data,
    )
    return "\n\n".join(
        [
            base_prompt,
            "## Repair Pass",
            "Your previous reflect report failed the exact-token accounting check.",
            fence_lines(
                [f"Missing tokens: {missing_tokens}"], origin="reflect_repair_tokens"
            ),
            fence_lines(
                [f"Duplicated tokens: {duplicate_tokens}"], origin="reflect_repair_tokens"
            ),
            "Rewrite the FULL reflect report so it passes validation.",
            "Requirements for this repair:",
            "- Start with a `## Coverage Ledger` section.",
            '- Use one ledger line per issue token: `- <token> -> cluster "name"` or `- <token> -> skip "reason"`.',
            "- Mention every required token exactly once in that ledger.",
            "- Do not mention those tokens anywhere else in the report.",
            "- Preserve the same strategy unless fixing the missing/duplicate tokens forces a small adjustment.",
            "- Output only the corrected reflect report.",
            "## Previous Reflect Report",
            fence_lines(original_report.splitlines(), origin="previous_reflect_report"),
        ]
    )


def repair_reflect_report_if_needed(
    *,
    report: str,
    triage_input: Any,
    prior_reports: Mapping[str, str],
    repo_root: Path,
    prompts_dir: Path,
    output_dir: Path,
    logs_dir: Path,
    cli_command: str,
    timeout_seconds: int,
    append_run_log: Callable[[str], None],
    dependencies: StageExecutionDependencies,
    stages_data: Mapping[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Retry reflect once with a targeted repair prompt when accounting is invalid."""
    _cited, missing_ids, duplicate_ids = dependencies.analyze_reflect_issue_accounting(
        report=report,
        valid_ids=set(
            getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {})).keys()
        ),
    )
    if not missing_ids and not duplicate_ids:
        return report, None

    print(colorize("  Reflect: repairing missing/duplicate token accounting...", "yellow"))
    append_run_log(
        "stage-reflect-repair-start "
        f"missing={len(missing_ids)} duplicates={len(duplicate_ids)}"
    )

    repair_prompt = build_reflect_repair_prompt(
        triage_input=triage_input,
        prior_reports=prior_reports,
        repo_root=repo_root,
        cli_command=cli_command,
        original_report=report,
        missing_ids=missing_ids,
        duplicate_ids=duplicate_ids,
        build_stage_prompt_fn=dependencies.build_stage_prompt,
        stages_data=stages_data,
    )
    repair_prompt_file = prompts_dir / "reflect.repair.md"
    repair_output_file = output_dir / "reflect.repair.raw.txt"
    repair_log_file = logs_dir / "reflect.repair.log"
    safe_write_text(repair_prompt_file, repair_prompt)
    stage_result = dependencies.run_triage_stage(
        prompt=repair_prompt,
        repo_root=repo_root,
        output_file=repair_output_file,
        log_file=repair_log_file,
        timeout_seconds=timeout_seconds,
    )
    append_run_log(f"stage-reflect-repair-done code={stage_result.exit_code}")
    if not stage_result.ok:
        return None, f"reflect_repair_failed_exit_{stage_result.exit_code}"

    repaired_report = dependencies.read_stage_output(repair_output_file)
    if not repaired_report:
        return None, "reflect_repair_empty_output"

    _cited, missing_after, duplicates_after = dependencies.analyze_reflect_issue_accounting(
        report=repaired_report,
        valid_ids=set(
            getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {})).keys()
        ),
    )
    if missing_after or duplicates_after:
        return None, "reflect_repair_invalid"

    print(colorize("  Reflect: repair pass fixed issue accounting.", "green"))
    append_run_log("stage-reflect-repair-success")
    return repaired_report, None


def _execute_parallel_stage(
    *,
    context: StageRunContext,
    stage: str,
    handler: StageHandler | None,
) -> StageExecutionResult:
    """Execute optional parallel stage path."""
    if handler is None or handler.run_parallel is None:
        return StageExecutionResult(status="ready", payload={})

    parallel_result = handler.run_parallel(context)
    if parallel_result.status == "dry_run":
        return StageExecutionResult(
            status="dry_run",
            payload={"status": "dry_run"},
            used_parallel=True,
        )

    if parallel_result.ok and parallel_result.merged_output:
        if handler.record_report is not None:
            refused = _record_stage_report(
                handler=handler,
                report=parallel_result.merged_output,
                context=context,
                stage=stage,
                elapsed=int(time.monotonic() - context.stage_start),
                used_parallel=True,
            )
            if refused is not None:
                return refused
            return StageExecutionResult(status="ready", payload={}, used_parallel=True)
        return StageExecutionResult(status="ready", payload={})

    if parallel_result.ok:
        return StageExecutionResult(status="ready", payload={})

    elapsed = int(time.monotonic() - context.stage_start)
    error_reason = parallel_result.reason or "parallel_execution_failed"
    print(colorize(f"  {stage.capitalize()}: parallel execution failed. Aborting.", "red"))
    context.append_run_log(
        f"stage-failed stage={stage} elapsed={elapsed}s reason={error_reason}"
    )
    return StageExecutionResult(
        status="failed",
        payload={
            "status": "failed",
            "elapsed_seconds": elapsed,
            "error": error_reason,
        },
        used_parallel=True,
        elapsed_seconds=elapsed,
    )


def _failure_result(
    *,
    stage: str,
    elapsed: int | None,
    error: str,
    append_run_log: Callable[[str], None] | None = None,
    log_event: str = "stage-failed",
    log_reason: str | None = None,
    printed_message: str | None = None,
    extra_payload: Mapping[str, Any] | None = None,
    used_parallel: bool = False,
) -> StageExecutionResult:
    if printed_message is not None:
        print(colorize(printed_message, "red"))
    if append_run_log is not None:
        log_parts = [f"{log_event} stage={stage}"]
        if elapsed is not None:
            log_parts.append(f"elapsed={elapsed}s")
        log_parts.append(f"reason={log_reason or error}")
        append_run_log(" ".join(log_parts))
    payload: dict[str, Any] = {
        "status": "failed",
        "error": error,
    }
    if elapsed is not None:
        payload["elapsed_seconds"] = elapsed
    if extra_payload:
        payload.update(extra_payload)
    return StageExecutionResult(
        status="failed",
        payload=payload,
        used_parallel=used_parallel,
        elapsed_seconds=elapsed,
    )


def _record_stage_report(
    *,
    handler: StageHandler,
    report: str,
    context: StageRunContext,
    stage: str,
    elapsed: int | None,
    used_parallel: bool = False,
) -> StageExecutionResult | None:
    """Run one stage's record hook, recording a gate refusal as a stage failure.

    Every record-time gate in the triage package raises a :class:`CommandError`
    subclass so the refusal reaches stderr with a non-zero exit.  The runner is not
    a CLI: letting that exception escape here would skip the run-summary
    bookkeeping in ``_fail_stage_and_write_summary``, so the run directory would no
    longer record which stage failed or why.  It would also report exit 2/3 --
    malformed operator input, or a workflow gate the operator chose to skip -- for
    a report the stage runner itself produced, which nobody typed.

    So the refusal is re-emitted on stderr, its text is kept in the stage payload,
    and the pipeline raises the single terminal ``CommandError`` with exit 1.
    Returns ``None`` once the report has been recorded.
    """
    recorder = handler.record_report
    if recorder is None:
        return None
    try:
        recorder(report, context.args, context.services)
    except CommandError as exc:
        emit_error(exc.message)
        return _failure_result(
            stage=stage,
            elapsed=elapsed,
            error="stage_record_refused",
            append_run_log=context.append_run_log,
            log_event="stage-record-failed",
            extra_payload={"refusal": exc.message},
            used_parallel=used_parallel,
        )
    return None


def _build_subprocess_prompt(
    *,
    context: StageRunContext,
    stage: str,
    prompt_mode: PromptMode,
    dependencies: StageExecutionDependencies,
) -> tuple[str, Mapping[str, Any]]:
    """Build and persist one stage prompt for subprocess execution."""
    meta = coerce_mapping(context.plan.get("epic_triage_meta"))
    stages_data = coerce_mapping(meta.get("triage_stages"))
    build_kwargs = {
        "repo_root": context.repo_root,
        "mode": prompt_mode,
        "cli_command": context.cli_command,
        "stages_data": stages_data,
    }
    try:
        signature = inspect.signature(dependencies.build_stage_prompt)
    except (TypeError, ValueError):
        signature = None
    if signature is None or "plan" in signature.parameters:
        build_kwargs["plan"] = context.plan
    if signature is None or "state" in signature.parameters:
        build_kwargs["state"] = context.state
    prompt = dependencies.build_stage_prompt(
        stage,
        context.triage_input,
        dict(context.prior_reports),
        **build_kwargs,
    )
    prompt_file = context.prompts_dir / f"{stage}.md"
    safe_write_text(prompt_file, prompt)
    return prompt, stages_data


def _run_subprocess_stage(
    *,
    context: StageRunContext,
    stage: str,
    prompt: str,
    dependencies: StageExecutionDependencies,
) -> StageExecutionResult:
    """Run codex subprocess for one stage (or emit dry-run status)."""
    prompt_file = context.prompts_dir / f"{stage}.md"
    if context.dry_run:
        print(colorize(f"  Stage {stage}: prompt written to {prompt_file}", "cyan"))
        print(colorize("  [dry-run] Would execute codex subprocess.", "dim"))
        return StageExecutionResult(
            status="dry_run",
            payload={"status": "dry_run"},
        )

    print(colorize(f"\n  Stage {stage}: launching codex subprocess...", "bold"))
    context.append_run_log(f"stage-subprocess-start stage={stage}")

    output_file = context.output_dir / f"{stage}.raw.txt"
    log_file = context.logs_dir / f"{stage}.log"
    stage_result = dependencies.run_triage_stage(
        prompt=prompt,
        repo_root=context.repo_root,
        output_file=output_file,
        log_file=log_file,
        timeout_seconds=context.timeout_seconds,
    )

    elapsed = int(time.monotonic() - context.stage_start)
    context.append_run_log(
        "stage-subprocess-done "
        f"stage={stage} code={stage_result.exit_code} elapsed={elapsed}s"
    )

    if stage_result.ok:
        return StageExecutionResult(
            status="ready",
            payload={},
            output_file=output_file,
            elapsed_seconds=elapsed,
        )

    print(
        colorize(
            "  Stage "
            f"{stage}: codex subprocess failed (exit {stage_result.exit_code}).",
            "red",
        )
    )
    print(colorize(f"  Check log: {log_file}", "dim"))
    print(colorize("  Re-run to resume (confirmed stages are skipped).", "dim"))
    context.append_run_log(
        "stage-failed "
        f"stage={stage} elapsed={elapsed}s code={stage_result.exit_code}"
    )
    return StageExecutionResult(
        status="failed",
        payload={
            "status": "failed",
            "exit_code": stage_result.exit_code,
            "elapsed_seconds": elapsed,
        },
        elapsed_seconds=elapsed,
    )


def _resolve_subprocess_artifacts(
    subprocess_result: StageExecutionResult,
) -> tuple[Path, int] | None:
    output_file = subprocess_result.output_file
    elapsed = subprocess_result.elapsed_seconds
    if output_file is None or elapsed is None:
        return None
    return output_file, elapsed
