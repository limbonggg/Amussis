"""Typed contracts for review batch process execution."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path

class RunnerStatus(IntEnum):
    """Sentinel codes in the runner-status namespace, distinct from CLI exit codes.

    The values follow the shell convention (``128 + signal``) because they are
    meant to read like a process status, but they are only ever consumed inside
    the review pipeline. ``OSError`` here means "the runner process could not be
    launched at all" -- which is the one case the user fixes by installing
    something, and the reason this is not a plain ``1``.
    """

    LAUNCH_FAILED = 127
    TIMEOUT = 124
    UNEXPECTED = 1


@dataclass(frozen=True)
class CodexBatchRunnerDeps:
    timeout_seconds: int
    subprocess_run: object
    timeout_error: type[BaseException]
    safe_write_text_fn: object
    use_popen_runner: bool = False
    subprocess_popen: object | None = None
    live_log_interval_seconds: float = 5.0
    stall_after_output_seconds: int = 90
    max_retries: int = 0
    retry_backoff_seconds: float = 0.0
    sleep_fn: object = time.sleep
    validate_output_fn: Callable[[Path], bool] | None = None
    output_validation_grace_seconds: float = 2.0
    output_validation_poll_seconds: float = 0.1


@dataclass(frozen=True)
class FollowupScanDeps:
    project_root: Path
    timeout_seconds: int
    python_executable: str
    subprocess_run: object
    timeout_error: type[BaseException]
    colorize_fn: object


@dataclass
class _RunnerState:
    """Mutable state shared between threads during a batch run.

    ``stdout_observer_cursor`` tracks how much of the stdout sink an observer
    has already seen, so per-line observation passes only the new bytes instead
    of re-joining the whole buffer.  ``live_*`` fields are the append-only
    live-log cursors: the live log is extended in place rather than rewritten,
    so each tick costs O(new bytes).
    """

    stdout_chunks: list[str] = field(default_factory=list)
    stderr_chunks: list[str] = field(default_factory=list)
    runner_note: str = ""
    last_stream_activity: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)
    stop_event: threading.Event = field(default_factory=threading.Event)
    stdout_observer_cursor: int = 0
    stdout_observer_error_logged: bool = False
    live_stdout_cursor: int = 0
    live_stderr_cursor: int = 0
    live_header_written: bool = False


@dataclass(frozen=True)
class _AttemptContext:
    """Immutable per-attempt context bundling values that closures captured."""

    header: str
    started_at_iso: str
    started_monotonic: float
    output_file: Path
    log_file: Path
    log_sections: list[str]
    safe_write_text_fn: object


@dataclass
class _ExecutionResult:
    """Unified return from both execution paths.

    ``code`` is a RUNNER STATUS, not a CLI exit code. These numbers share a
    namespace with the child's own returncode (``0`` success, arbitrary on
    crash) and never reach the process exit: ``_fail_stage_and_write_summary``
    replaces them with a ``CommandError`` before the CLI sees anything. Reading
    ``127`` here as ``EXIT_UNAVAILABLE`` from the CLI taxonomy was a category
    error -- the two vocabularies merely collide on the number.
    """

    code: int
    stdout_text: str
    stderr_text: str
    timed_out: bool = False
    stalled: bool = False
    recovered_from_stall: bool = False
    early_return: int | None = None


@dataclass(frozen=True)
class _RetryConfig:
    """Normalized retry/runtime policy for codex batch attempts."""

    max_attempts: int
    retry_backoff_seconds: float
    live_log_interval: float
    stall_seconds: int
    use_popen: bool


__all__ = [
    "CodexBatchRunnerDeps",
    "FollowupScanDeps",
    "RunnerStatus",
    "_AttemptContext",
    "_ExecutionResult",
    "_RetryConfig",
    "_RunnerState",
]
