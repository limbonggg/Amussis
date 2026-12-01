"""Thin wrapper around the Rovo Dev batch runner for triage stage execution.

Mirrors :mod:`codex_runner` so the triage pipeline can swap the underlying
subprocess runner without changes to the stage orchestration logic.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.app.commands.review.runner_rovodev import (
    rovodev_batch_command,
    run_rovodev_batch,
)

from .codex_runner import TriageStageRunResult, _execute_triage_stage


def run_triage_stage_rovodev(
    *,
    prompt: str,
    repo_root: Path,
    output_file: Path,
    log_file: Path,
    timeout_seconds: int = 1800,
    validate_output_fn: Callable[[Path], bool] | None = None,
) -> TriageStageRunResult:
    """Execute one triage stage via ``acli rovodev run`` and return a typed result.

    Shape-compatible with :func:`codex_runner.run_triage_stage` so the
    surrounding pipeline can dispatch on a per-runner basis without any
    pipeline-side awareness of the runner backend.
    """
    return _execute_triage_stage(
        prompt=prompt,
        repo_root=repo_root,
        output_file=output_file,
        log_file=log_file,
        timeout_seconds=timeout_seconds,
        validate_output_fn=validate_output_fn,
        command_fn=lambda normalized_prompt: rovodev_batch_command(
            prompt=normalized_prompt,
            repo_root=repo_root,
        ),
        run_batch_fn=run_rovodev_batch,
    )


__all__ = ["run_triage_stage_rovodev"]
