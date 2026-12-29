"""Pure setup helpers for :func:`amussis.base.process_runner.run_bounded`."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

from amussis.base.process_cancel import ProcessCancelError
from amussis.base.process_result import _write_stdin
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
) -> tuple[Any, Any, bool, bool, bool]:
    # Resolve the runner helpers through their defining module so callers can
    # patch them without this module holding a stale reference.
    from amussis.base import process_runner as runner_mod

    if drain_mode:
        expired = runner_mod._wait_with_termination(
            proc, effective_timeout, cancel_event, kill_root
        )
        unfinished = runner_mod._join_drains([out_stream, err_stream], threads)
        if writer is not None:
            runner_mod._join_writer(writer, in_stream)
        stdout_value, stderr_value, out_truncated, err_truncated = (
            _decode_drained_outputs(
                stdout_state, stderr_state, unfinished,
                text=text, encoding=encoding, errors=errors,
            )
        )
        return stdout_value, stderr_value, out_truncated, err_truncated, expired
    if use_wait and not capture_output:
        expired = runner_mod._wait_with_termination(
            proc, effective_timeout, cancel_event, kill_root
        )
        if writer is not None:
            runner_mod._join_writer(writer, in_stream)
        return None, None, False, False, expired
    stdout_value, stderr_value, out_truncated, err_truncated = (
        runner_mod._communicate_with_caps(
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
