"""Shared retry/stall/timeout loop for payload-recovering batch runners.

OpenCode and Rovo Dev batch runners share one attempt loop; they differ only
in how the command line is built (each runner builds ``cmd`` itself before
calling in, which also decides ``stdin_text``), and how a recoverable JSON
payload is captured from live stdout and restored after a failed run.  This
module owns the loop; each runner supplies its payload hooks and the attempt
helpers.

The attempt helpers are parameters (not module imports) so existing tests
that patch ``runner_opencode._run_batch_attempt`` /
``runner_rovodev._run_batch_attempt`` keep intercepting the real call path:
each runner passes its own module-level names, resolved at call time.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.app.commands.review.runner_process_impl.types import (
    CodexBatchRunnerDeps,
)


def run_payload_batch(
    *,
    cmd: list[str],
    output_file: Path,
    log_file: Path,
    deps: CodexBatchRunnerDeps,
    stdin_text: str | None,
    build_stdout_observer: Callable[..., Callable[[str], None]],
    capture_stdout_payload: Callable[..., str | None],
    restore_recoverable_payload: Callable[..., None],
    resolve_retry_config: Callable[..., Any],
    run_batch_attempt: Callable[..., Any],
    handle_early_attempt_return: Callable[..., int | None],
    handle_timeout_or_stall: Callable[..., int | None],
    handle_successful_attempt: Callable[..., int | None],
    handle_failed_attempt: Callable[..., int | None],
) -> int:
    """Execute one batch attempt loop and return a stable CLI-style status code."""
    config = resolve_retry_config(deps)
    log_sections: list[str] = []
    recoverable_output_text: str | None = None

    for attempt in range(1, config.max_attempts + 1):
        try:
            if output_file.exists():
                output_file.unlink()
        except OSError:
            pass

        stdout_text_observer = build_stdout_observer(
            output_file=output_file,
            deps=deps,
        )

        header, result = run_batch_attempt(
            cmd=cmd,
            deps=deps,
            output_file=output_file,
            log_file=log_file,
            log_sections=log_sections,
            attempt=attempt,
            max_attempts=config.max_attempts,
            use_popen=config.use_popen,
            live_log_interval=config.live_log_interval,
            stall_seconds=config.stall_seconds,
            stdin_text=stdin_text,
            stdout_text_observer=stdout_text_observer,
        )
        early_return = handle_early_attempt_return(result)
        if early_return is not None:
            return early_return

        current_payload_text = capture_stdout_payload(
            result=result,
            output_file=output_file,
            deps=deps,
        )
        if current_payload_text is not None:
            recoverable_output_text = current_payload_text

        timeout_or_stall = handle_timeout_or_stall(
            header=header,
            result=result,
            deps=deps,
            output_file=output_file,
            log_file=log_file,
            log_sections=log_sections,
            stall_seconds=config.stall_seconds,
        )
        if timeout_or_stall is not None:
            if timeout_or_stall == 0:
                return 0
            if attempt < config.max_attempts:
                delay = config.retry_backoff_seconds * (2 ** (attempt - 1))
                log_sections.append(
                    f"Timeout/stall on attempt {attempt}/{config.max_attempts}; "
                    f"retrying in {delay:.1f}s."
                )
                if delay > 0:
                    deps.sleep_fn(delay)
                continue
            restore_recoverable_payload(
                recoverable_text=recoverable_output_text,
                output_file=output_file,
                deps=deps,
            )
            return timeout_or_stall

        log_sections.append(
            f"{header}\n\nSTDOUT:\n{result.stdout_text}\n\nSTDERR:\n{result.stderr_text}\n"
        )

        success_code = handle_successful_attempt(
            result=result,
            output_file=output_file,
            log_file=log_file,
            deps=deps,
            log_sections=log_sections,
        )
        if success_code is not None:
            return success_code

        failure_code = handle_failed_attempt(
            result=result,
            deps=deps,
            attempt=attempt,
            max_attempts=config.max_attempts,
            retry_backoff_seconds=config.retry_backoff_seconds,
            log_file=log_file,
            log_sections=log_sections,
        )
        if failure_code is not None:
            restore_recoverable_payload(
                recoverable_text=recoverable_output_text,
                output_file=output_file,
                deps=deps,
            )
            return failure_code

    restore_recoverable_payload(
        recoverable_text=recoverable_output_text,
        output_file=output_file,
        deps=deps,
    )
    deps.safe_write_text_fn(log_file, "\n\n".join(log_sections))
    return 1


__all__ = ["run_payload_batch"]
