"""Bounded setup/teardown helpers for :func:`amussis.base.process_runner.run_bounded`."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

from amussis.base.process_cancel import ProcessCancelError
from amussis.base.process_result import _close_stream_nonblocking, _write_stdin
from amussis.base.process_runner_steps import (
    _decode_drained_outputs,
    _expired_error,
    _needs_stdin_writer,
    _raise_for_check,
    _start_threads,
)


def _popen_capture_stream(capture_output: bool, pipe: Any) -> Any:
    return pipe if capture_output else None


def _popen_stdin_stream(input_value: object, pipe: Any, devnull: Any) -> Any:
    return pipe if input_value is not None else devnull


def _bounded_kill_root(
    scan_root: str | os.PathLike[str] | None,
    cwd: str | os.PathLike[str] | None,
) -> str | os.PathLike[str] | None:
    if scan_root is not None:
        return scan_root
    return cwd


def _start_bounded_io(
    proc: Any,
    *,
    input_bytes: bytes | None,
    capture_output: bool,
    max_input_bytes: int,
    max_output_bytes: int,
    stdout_state: dict[str, Any],
    stderr_state: dict[str, Any],
    stdin_state: dict[str, Any],
    out_stream: Any,
    err_stream: Any,
    in_stream: Any,
    writer_ref: list[threading.Thread | None],
    threads: list[threading.Thread],
    drain_stream: Callable[[Any, int, dict[str, Any]], None],
) -> tuple[bool, bool]:
    use_wait = callable(getattr(proc, "wait", None))
    drain_mode = bool(
        capture_output and out_stream is not None
        and err_stream is not None and use_wait
    )
    if _needs_stdin_writer(
        use_wait, drain_mode, capture_output, input_bytes, in_stream
    ):
        writer = threading.Thread(
            target=_write_stdin, daemon=True,
            args=(in_stream, input_bytes, max_input_bytes, stdin_state),
        )
        writer_ref[0] = writer
        writer.start()
    if drain_mode:
        threads.extend(
            [
                threading.Thread(
                    target=drain_stream, daemon=True,
                    args=(out_stream, max_output_bytes, stdout_state),
                ),
                threading.Thread(
                    target=drain_stream, daemon=True,
                    args=(err_stream, max_output_bytes, stderr_state),
                ),
            ]
        )
        _start_threads(threads)
    return drain_mode, use_wait


def _complete_bounded_io(
    proc: Any,
    *,
    drain_mode: bool,
    use_wait: bool,
    capture_output: bool,
    writer: threading.Thread | None,
    in_stream: Any,
    out_stream: Any,
    err_stream: Any,
    threads: list[threading.Thread],
    stdout_state: dict[str, Any],
    stderr_state: dict[str, Any],
    input_bytes: bytes | None,
    effective_timeout: float | None,
    cancel_event: threading.Event,
    kill_root: str | os.PathLike[str] | None,
    result_args: list[str] | str,
    max_output_bytes: int,
    encoding: str,
    errors: str,
    text: bool,
    wait_with_termination: Callable[..., bool],
    join_drains: Callable[[list[Any], list[threading.Thread]], list[bool]],
    join_writer: Callable[[threading.Thread, Any], None],
    communicate_with_caps: Callable[..., tuple[Any, Any, bool, bool]],
) -> tuple[Any, Any, bool, bool, bool]:
    if drain_mode:
        expired = wait_with_termination(
            proc, effective_timeout, cancel_event, kill_root
        )
        unfinished = join_drains([out_stream, err_stream], threads)
        if writer is not None:
            join_writer(writer, in_stream)
        stdout_value, stderr_value, out_truncated, err_truncated = (
            _decode_drained_outputs(
                stdout_state, stderr_state, unfinished,
                text=text, encoding=encoding, errors=errors,
            )
        )
        return stdout_value, stderr_value, out_truncated, err_truncated, expired
    if use_wait and not capture_output:
        expired = wait_with_termination(
            proc, effective_timeout, cancel_event, kill_root
        )
        if writer is not None:
            join_writer(writer, in_stream)
        return None, None, False, False, expired
    stdout_value, stderr_value, out_truncated, err_truncated = (
        communicate_with_caps(
            proc, input_bytes, effective_timeout, result_args,
            capture_output=capture_output,
            max_output_bytes=max_output_bytes,
            encoding=encoding, errors=errors, text=text,
            cancel_event=cancel_event, kill_root=kill_root,
        )
    )
    return stdout_value, stderr_value, out_truncated, err_truncated, False


def _finish_bounded_run(
    proc: Any,
    cancel_event: threading.Event,
    expired: bool,
    effective_timeout: float | None,
    result_args: list[str] | str,
    stdout_value: Any,
    stderr_value: Any,
    out_truncated: bool,
    err_truncated: bool,
    stdin_state: dict[str, Any],
    max_input_bytes: int,
    check: bool,
    result_factory: Callable[..., Any],
) -> Any:
    if cancel_event.is_set():
        raise ProcessCancelError("child process cancelled")
    if expired:
        raise _expired_error(
            result_args,
            effective_timeout or 0,
            stdout_value,
            stderr_value,
            out_truncated,
            err_truncated,
        )
    if stdin_state.get("overflow"):
        raise ValueError(
            f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
        )
    returncode = proc.returncode if proc.returncode is not None else -1
    _raise_for_check(
        check,
        returncode,
        result_args,
        stdout_value,
        stderr_value,
        out_truncated,
        err_truncated,
    )
    return result_factory(
        result_args,
        returncode,
        stdout_value,
        stderr_value,
        output_truncated=out_truncated,
        stderr_truncated=err_truncated,
    )


def _drain_threads_done(threads: list[threading.Thread], grace: float) -> None:
    """Wait at most *grace* seconds in total for every drain to finish.

    One shared deadline, not a per-thread timeout: a detached descendant can
    outlive the killed process group while still holding the inherited pipe,
    and two sequential grace waits multiplied the cleanup overrun. Every
    thread still alive after the deadline is abandoned (reported unfinished).
    """
    deadline = time.monotonic() + grace
    for thread in threads:
        if thread.ident is None:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        thread.join(timeout=remaining)


def _close_streams_bounded(streams: list[Any], grace: float) -> None:
    """Close every stream in *streams* within one shared *grace* deadline."""
    deadline = time.monotonic() + grace
    for stream in streams:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        _close_stream_nonblocking(stream, remaining)


def _close_owned_streams(
    out_stream: Any,
    err_stream: Any,
    in_stream: Any,
    drains: list[threading.Thread],
    writer: threading.Thread | None,
    *,
    grace: float,
) -> None:
    """Close captured streams whose drain/writer thread has finished.

    A stream still owned by a live daemon thread is skipped: closing it from
    the main thread would wait on the same read/write that thread is parked
    in, turning a bounded timeout into an unbounded one. The owner closes its
    own stream, or the process exits and the daemon dies with it. The
    remaining closes run on helper threads under one grace deadline, so a
    stream that looks free but whose close still stalls (a just-finished
    drain holding the buffer lock) can never extend wall time either.
    """
    free = [
        stream
        for stream, thread in (
            (out_stream, drains[0] if drains else None),
            (err_stream, drains[1] if len(drains) > 1 else None),
            (in_stream, writer),
        )
        if thread is None or not thread.is_alive()
    ]
    _close_streams_bounded(free, grace)
