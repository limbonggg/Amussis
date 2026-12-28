"""Pure setup helpers for :func:`amussis.base.process_runner.run_bounded`."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from amussis.base.process_cancel import ProcessCancelError
from amussis.base.process_result import (
    _drain_stream,
    _write_stdin,
)
from amussis.base.process_runner_steps import (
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
    input_bytes: bytes | None,
    capture_output: bool,
    max_input_bytes: int,
    max_output_bytes: int,
    stdout_state: dict[str, Any],
    stderr_state: dict[str, Any],
    stdin_state: dict[str, Any],
) -> tuple[
    Any,
    Any,
    Any,
    threading.Thread | None,
    list[threading.Thread],
    bool,
    bool,
]:
    out_stream = getattr(proc, "stdout", None)
    err_stream = getattr(proc, "stderr", None)
    in_stream = getattr(proc, "stdin", None)
    use_wait = callable(getattr(proc, "wait", None))
    drain_mode = bool(
        capture_output and out_stream is not None
        and err_stream is not None and use_wait
    )
    writer: threading.Thread | None = None
    if _needs_stdin_writer(
        use_wait, drain_mode, capture_output, input_bytes, in_stream
    ):
        writer = threading.Thread(
            target=_write_stdin, daemon=True,
            args=(in_stream, input_bytes, max_input_bytes, stdin_state),
        )
        writer.start()
    threads: list[threading.Thread] = []
    if drain_mode:
        threads = [
            threading.Thread(
                target=_drain_stream, daemon=True,
                args=(out_stream, max_output_bytes, stdout_state),
            ),
            threading.Thread(
                target=_drain_stream, daemon=True,
                args=(err_stream, max_output_bytes, stderr_state),
            ),
        ]
        _start_threads(threads)
    return out_stream, err_stream, in_stream, writer, threads, drain_mode, use_wait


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
