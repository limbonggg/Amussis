"""Parallel execution and progress-callback helpers for review batches."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.file_paths import safe_write_text

from .execution import (
    _drain_parallel_completions,
    _execute_serial,
    _queue_parallel_tasks,
    _resolve_parallel_runtime,
)
from .progress import _coerce_batch_execution_options
from .types import (
    BatchExecutionOptions,
    BatchProgressEvent,
    BatchResult,
    BatchTask,
)
from ..batch.execution import CollectBatchResultsRequest
from ..runner_process_impl.io import (
    extract_payload_from_log,
    terminate_active_runner_processes,
)

logger = logging.getLogger(__name__)

#: How long an interrupted parallel run waits for its in-flight workers.
#:
#: Ctrl-C escalates before it waits: queued batches are cancelled so they never
#: spawn a runner, and the runners already running are sent SIGTERM (to their
#: process group), so a healthy worker returns in milliseconds.  The grace
#: period only covers teardown slack (stream drains, log writes).  It exists so
#: that a wedged worker can never pin the terminal for ``batch_timeout_seconds``
#: (2 h by default) -- and it is a hard ceiling, because the workers are daemon
#: threads and are abandoned once it expires.
INTERRUPTED_SHUTDOWN_GRACE_SECONDS = 2.0


class _DaemonBatchPool:
    """Bounded task pool whose workers cannot outlive the process.

    ``ThreadPoolExecutor`` workers are non-daemon and its atexit hook joins
    them unconditionally, so even ``shutdown(wait=False)`` keeps the
    interpreter alive until every in-flight batch returns -- for an interrupt
    that is the batch timeout, up to two hours.  Daemon workers give the
    terminal back immediately; the interrupt path cancels queued work and
    terminates the runners first, so the only thing ever abandoned is a worker
    that ignored both.
    """

    def __init__(self, max_workers: int) -> None:
        self._max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._work: queue.SimpleQueue[
            tuple[Future, Callable[..., Any], dict[str, Any]] | None
        ] = queue.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._futures: list[Future] = []
        self._closed = False

    def submit(self, fn: Callable[..., Any], /, **kwargs: Any) -> Future:
        future: Future = Future()
        with self._lock:
            if self._closed:
                future.cancel()
                return future
            self._futures.append(future)
            self._work.put((future, fn, kwargs))
            if len(self._threads) < self._max_workers:
                thread = threading.Thread(
                    target=self._work_loop,
                    name=f"review-batch-{len(self._threads)}",
                    daemon=True,
                )
                self._threads.append(thread)
                thread.start()
        return future

    def futures(self) -> list[Future]:
        """Snapshot every future this pool ever accepted."""
        with self._lock:
            return list(self._futures)

    def _work_loop(self) -> None:
        while True:
            item = self._work.get()
            if item is None:
                return
            future, fn, kwargs = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = fn(**kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised by result()
                future.set_exception(exc)
            else:
                future.set_result(result)

    def shutdown(self, *, timeout: float | None = None) -> None:
        """Stop accepting work and join workers, waiting at most *timeout*."""
        with self._lock:
            self._closed = True
            threads = list(self._threads)
        for _ in threads:
            self._work.put(None)
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        for thread in threads:
            if deadline is None:
                thread.join()
                continue
            thread.join(max(0.0, deadline - time.monotonic()))


def _abandon_parallel_batches(*, pool: _DaemonBatchPool, futures: dict) -> None:
    """Stop a parallel run that is already unwinding (Ctrl-C), within a bound.

    Order matters.  Cancelling first keeps queued batches from ever spawning a
    runner; terminating the live runners next is what unblocks the workers
    (their monitor loop sees the runner exit); the bounded join is the last
    resort for a worker that ignores both.  Every step is best effort: the
    original exception is already propagating and must not be replaced.
    """
    cancelled = sum(1 for future in pool.futures() if future.cancel())
    terminated = terminate_active_runner_processes()
    if cancelled or terminated:
        logger.warning(
            "Interrupted review run: cancelled %d queued batch(es), "
            "terminated %d running runner(s)",
            cancelled,
            terminated,
        )
    pool.shutdown(timeout=INTERRUPTED_SHUTDOWN_GRACE_SECONDS)
    stragglers = sorted(
        futures[future]
        for future in pool.futures()
        if future in futures and not future.done()
    )
    if stragglers:
        logger.warning(
            "Interrupted review run: batch(es) %s did not stop within %.1fs; "
            "abandoning their worker threads",
            ", ".join(f"#{idx + 1}" for idx in stragglers),
            INTERRUPTED_SHUTDOWN_GRACE_SECONDS,
        )


def _execute_parallel(
    *,
    indexes: list[int],
    tasks: dict[int, BatchTask],
    resolved_options: BatchExecutionOptions,
    max_workers: int,
    heartbeat: float | None,
    progress_fn,
    error_log_fn,
    contract_cache: dict[int, str],
) -> list[int]:
    """Run *tasks* on a bounded daemon pool and return the failed indexes."""
    failures: set[int] = set()
    started_at: dict[int, float] = {}
    lock = threading.Lock()
    pool = _DaemonBatchPool(max_workers)
    futures: dict = {}
    try:
        # _queue_parallel_tasks only needs ``submit``; the pool is a drop-in
        # replacement for the executor it is annotated with.
        futures = _queue_parallel_tasks(
            executor=cast(ThreadPoolExecutor, pool),
            indexes=indexes,
            tasks=tasks,
            progress_fn=progress_fn,
            error_log_fn=error_log_fn,
            contract_cache=contract_cache,
            max_workers=max_workers,
            started_at=started_at,
            lock=lock,
            clock_fn=resolved_options.clock_fn,
        )
        _drain_parallel_completions(
            pending=set(futures.keys()),
            futures=futures,
            heartbeat=heartbeat,
            indexes=indexes,
            progress_fn=progress_fn,
            error_log_fn=error_log_fn,
            contract_cache=contract_cache,
            failures=failures,
            started_at=started_at,
            lock=lock,
            clock_fn=resolved_options.clock_fn,
        )
    except BaseException:
        _abandon_parallel_batches(pool=pool, futures=futures)
        raise
    else:
        pool.shutdown()
    return sorted(failures)


def _execute_serial_batches(
    *,
    indexes: list[int],
    tasks: dict[int, BatchTask],
    resolved_options: BatchExecutionOptions,
    progress_fn,
    error_log_fn,
    contract_cache: dict[int, str],
) -> list[int]:
    """Run *tasks* one at a time, stopping live runners if the run unwinds.

    The serial loop runs on the caller's thread, so an interrupt is raised
    inside the running batch and unwinds out of the runner monitor before its
    ``finally`` can terminate the child.  Without this guard that child (and
    its helpers) would keep running against a review the user already
    cancelled.  Bounded like the parallel path: the sweep is a single SIGTERM
    round with one shared grace period.
    """
    try:
        return _execute_serial(
            tasks=tasks,
            indexes=indexes,
            progress_fn=progress_fn,
            error_log_fn=error_log_fn,
            clock_fn=resolved_options.clock_fn,
            contract_cache=contract_cache,
        )
    except BaseException:
        terminate_active_runner_processes()
        raise


def execute_batches(
    *,
    tasks: dict[int, BatchTask],
    options: BatchExecutionOptions | None = None,
    progress_fn=None,
    error_log_fn=None,
) -> list[int]:
    """Run indexed tasks and return failed index list.

    Each value in *tasks* is a zero-arg callable returning an int exit code.
    All domain knowledge (files, prompts, etc.) is pre-bound by the caller.
    """
    resolved_options = _coerce_batch_execution_options(options)
    contract_cache: dict[int, str] = {}
    indexes = sorted(tasks)
    if resolved_options.run_parallel:
        max_workers, heartbeat = _resolve_parallel_runtime(
            indexes=indexes,
            max_parallel_workers=resolved_options.max_parallel_workers,
            heartbeat_seconds=resolved_options.heartbeat_seconds,
        )
        return _execute_parallel(
            indexes=indexes,
            tasks=tasks,
            resolved_options=resolved_options,
            max_workers=max_workers,
            heartbeat=heartbeat,
            progress_fn=progress_fn,
            error_log_fn=error_log_fn,
            contract_cache=contract_cache,
        )
    return _execute_serial_batches(
        indexes=indexes,
        tasks=tasks,
        resolved_options=resolved_options,
        progress_fn=progress_fn,
        error_log_fn=error_log_fn,
        contract_cache=contract_cache,
    )


def collect_batch_results(
    *,
    request: CollectBatchResultsRequest,
    extract_payload_fn,
    normalize_result_fn,
) -> tuple[list[BatchResult], list[int]]:
    """Parse and normalize batch outputs, preserving prior failures."""
    selected_indexes = request.selected_indexes
    output_files = request.output_files
    allowed_dims = request.allowed_dims
    batch_results: list[BatchResult] = []
    failure_set = set(request.failures)
    for idx in selected_indexes:
        had_execution_failure = idx in failure_set
        raw_path = output_files[idx]
        payload = None
        parsed_from_log = False
        if raw_path.exists():
            try:
                payload = extract_payload_fn(
                    raw_path.read_text(encoding="utf-8", errors="replace")
                )
            except OSError as exc:
                logger.warning("Failed reading batch payload %s: %s", raw_path, exc)
                payload = None
        if payload is None:
            payload = extract_payload_from_log(idx, raw_path, extract_payload_fn)
            parsed_from_log = payload is not None
        if payload is None:
            failure_set.add(idx)
            continue
        if parsed_from_log:
            try:
                safe_write_text(raw_path, json.dumps(payload, indent=2) + "\n")
            except OSError as exc:
                logger.warning("Failed writing normalized batch payload %s: %s", raw_path, exc)
        try:
            (
                assessments,
                issues,
                dimension_notes,
                dimension_judgment,
                quality,
                context_updates,
            ) = normalize_result_fn(payload, allowed_dims)
        except ValueError as exc:
            logger.debug("Invalid batch payload at index %s (%s): %s", idx, raw_path, exc)
            failure_set.add(idx)
            continue
        if had_execution_failure:
            failure_set.discard(idx)
            logger.info(
                "Batch #%d recovered: execution exited non-zero but raw payload parsed successfully",
                idx + 1,
            )
        batch_results.append(
            BatchResult(
                batch_index=idx + 1,
                assessments=assessments,
                dimension_notes=dimension_notes,
                dimension_judgment=dimension_judgment,
                issues=issues,
                quality=quality,
                context_updates=context_updates,
            )
        )
    return batch_results, sorted(failure_set)


__all__ = [
    "BatchResult",
    "BatchExecutionOptions",
    "BatchProgressEvent",
    "collect_batch_results",
    "execute_batches",
]
