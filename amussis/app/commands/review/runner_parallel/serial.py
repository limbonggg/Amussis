"""Serial task-loop helpers for review batch execution."""

from __future__ import annotations

from typing import Callable

from .types import BatchTask


def execute_serial_tasks(
    *,
    tasks: dict[int, BatchTask],
    indexes: list[int],
    progress_fn,
    error_log_fn,
    clock_fn,
    contract_cache: dict[int, str],
    emit_progress_fn: Callable[..., BaseException | None],
    record_execution_error_fn: Callable[..., None],
    record_progress_error_fn: Callable[..., None],
    runner_task_exceptions: tuple[type[BaseException], ...],
) -> list[int]:
    """Run tasks one at a time and collect failed indexes.

    A failing progress callback is a reporting fault, not a task outcome: it is
    forwarded to *error_log_fn* through *record_progress_error_fn* and never
    marks a task as failed, and it never erases a failure the task itself
    produced.  The parallel runner applies the same rule.
    """
    failures: set[int] = set()
    for idx in indexes:
        t0 = float(clock_fn())
        start_error = emit_progress_fn(
            progress_fn,
            idx,
            "start",
            None,
            details={"max_workers": 1},
            contract_cache=contract_cache,
        )
        if start_error is not None:
            record_progress_error_fn(
                idx=idx,
                err=start_error,
                error_log_fn=error_log_fn,
            )
        try:
            code = tasks[idx]()
        except runner_task_exceptions as exc:
            record_execution_error_fn(
                error_log_fn=error_log_fn,
                failures=failures,
                idx=idx,
                exc=exc,
            )
            code = 1
        if code != 0:
            failures.add(idx)
        done_error = emit_progress_fn(
            progress_fn,
            idx,
            "done",
            code,
            details={"elapsed_seconds": int(max(0.0, clock_fn() - t0))},
            contract_cache=contract_cache,
        )
        if done_error is not None:
            record_progress_error_fn(
                idx=idx,
                err=done_error,
                error_log_fn=error_log_fn,
            )
    return sorted(failures)

__all__ = ["execute_serial_tasks"]
