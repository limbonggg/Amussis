"""Closed-pipe and interpreter-shutdown handling for CLI output streams."""

from __future__ import annotations

import logging
import os
import signal
import sys
from collections.abc import Callable
from typing import Any, TextIO

from amussis.base.exception_sets import EXIT_FAILURE
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.emit import emit_error

logger = logging.getLogger(__name__)

BROKEN_PIPE_EXIT = 128 + int(getattr(signal, "SIGPIPE", 13))
_DEVNULL_SINK: TextIO | None = None


def _silence_stream_after_broken_pipe(stream: Any) -> None:
    """Redirect *stream*'s fd to devnull so shutdown flush stays quiet.

    After a broken pipe (or a full device) the buffered remainder would
    otherwise flush at interpreter shutdown and raise a second, noisy
    ``BrokenPipeError``/``OSError`` (``Exception ignored`` … exit 120).
    Pointing the fd at devnull makes that final flush a no-op success.

    A stream object with no real fd (replaced/third-party) cannot be
    redirected that way, and the interpreter still flushes the object
    itself at shutdown — so such a stream is swapped for a devnull file
    object instead. ``stream`` is the caller's ``sys`` attribute, so the
    swap is by identity. The swap only happens on the dead-channel path
    where the caller already decided the stream is unusable; the
    replacement is anchored process-wide so it is never collected or
    closed under the interpreter during shutdown.
    """
    global _DEVNULL_SINK
    devnull_fd: int | None = None
    try:
        target_fd = stream.fileno()
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        if devnull_fd == target_fd:
            # The stream's fd was already closed, so os.open reused it: the
            # stream now points at devnull. dup2(n, n) is a no-op and closing
            # it here would leave the stream on a closed descriptor
            # (shutdown flush -> EBADF / rc 120).
            devnull_fd = None
        else:
            os.dup2(devnull_fd, target_fd)
        return
    except (OSError, ValueError, AttributeError) as exc:
        log_best_effort_failure(logger, "redirect a dead output stream to devnull", exc)
    finally:
        if devnull_fd is not None:
            try:
                os.close(devnull_fd)
            except OSError as exc:
                log_best_effort_failure(logger, "close the devnull descriptor", exc)
    try:
        replacement = open(os.devnull, "w", encoding="utf-8", errors="replace")
    except OSError as exc:
        log_best_effort_failure(logger, "open a devnull replacement stream", exc)
        return
    _DEVNULL_SINK = replacement
    if stream is sys.stdout:
        sys.stdout = replacement
    elif stream is sys.stderr:
        sys.stderr = replacement


def silence_stdout_after_broken_pipe() -> None:
    _silence_stream_after_broken_pipe(sys.stdout)


def silence_stderr_after_dead_channel() -> None:
    _silence_stream_after_broken_pipe(sys.stderr)


def write_error_message(exc: OSError) -> str:
    return (
        f"Could not write output: {exc}. "
        "The output destination is unavailable; redirect to a "
        "writable file or terminal and retry."
    )


def _exit_after_output_error(exc: OSError, exit_code: int) -> None:
    if exit_code == 0:
        exit_code = EXIT_FAILURE
    _silence_stream_after_broken_pipe(sys.stdout)
    emit_error(write_error_message(exc))
    sys.exit(exit_code)


def _exit_after_broken_pipe() -> None:
    # Preserve any payload buffered on the healthy channel before silencing
    # both streams for interpreter shutdown.
    try:
        sys.stdout.flush()
    except (BrokenPipeError, ValueError) as exc:
        log_best_effort_failure(logger, "flush stdout before a broken-pipe exit", exc)
    except OSError as exc:
        _exit_after_output_error(exc, EXIT_FAILURE)
    _silence_stream_after_broken_pipe(sys.stdout)
    _silence_stream_after_broken_pipe(sys.stderr)
    # Match the shell's conventional 128 + SIGPIPE status without relying on
    # platform signal delivery (and without a second flush failing at exit).
    sys.exit(BROKEN_PIPE_EXIT)


def _flush_stdout_for_exit(exit_code: int = EXIT_FAILURE) -> None:
    try:
        sys.stdout.flush()
    except BrokenPipeError:
        _exit_after_broken_pipe()
    except OSError as exc:
        _exit_after_output_error(exc, exit_code)


class _StderrPipeGuard:
    """Remember stderr EPIPE while allowing command cleanup to finish.

    A diagnostic writer can catch EPIPE and clear its buffer, leaving the
    final flush with nothing to report. The guard silences the dead stream
    immediately, remembers the failure, and lets the entrypoint exit 141
    after healthy stdout has been flushed.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self.failed = False

    def _mark_broken_pipe(self) -> None:
        self.failed = True
        _silence_stream_after_broken_pipe(sys.stderr)

    def write(self, text: str) -> int:
        if self.failed:
            return len(text)
        try:
            return self._stream.write(text)
        except BrokenPipeError:
            self._mark_broken_pipe()
            return len(text)

    def flush(self) -> None:
        if self.failed:
            return
        try:
            self._stream.flush()
        except BrokenPipeError:
            self._mark_broken_pipe()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _run_guarded_command(command: Callable[[], None]) -> None:
    try:
        command()
    except BrokenPipeError:
        _exit_after_broken_pipe()
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else EXIT_FAILURE
        _flush_stdout_for_exit(exit_code=exit_code or EXIT_FAILURE)
        raise
    _flush_stdout_for_exit()


def _flush_stderr_guard(stderr_guard: _StderrPipeGuard) -> None:
    try:
        stderr_guard.flush()
    except (OSError, ValueError):
        silence_stderr_after_dead_channel()


def _finalize_pipe_guard(
    stderr_guard: _StderrPipeGuard, original_stderr: Any
) -> None:
    if sys.stderr is stderr_guard:
        sys.stderr = original_stderr
    if not stderr_guard.failed:
        _flush_stderr_guard(stderr_guard)
    if stderr_guard.failed:
        _silence_stream_after_broken_pipe(sys.stderr)
        if sys.exc_info()[0] is None:
            _flush_stdout_for_exit(exit_code=BROKEN_PIPE_EXIT)
            sys.exit(BROKEN_PIPE_EXIT)


def run_with_pipe_guard(command: Callable[[], None]) -> None:
    """Run *command* with quiet, conventional broken-pipe termination."""
    original_stderr = sys.stderr
    stderr_guard = _StderrPipeGuard(original_stderr)
    sys.stderr = stderr_guard
    try:
        _run_guarded_command(command)
    finally:
        _finalize_pipe_guard(stderr_guard, original_stderr)


__all__ = [
    "BROKEN_PIPE_EXIT",
    "run_with_pipe_guard",
    "silence_stderr_after_dead_channel",
    "silence_stdout_after_broken_pipe",
    "write_error_message",
]
