"""Validation, lifecycle, and result-shaping steps for the bounded runner.

Kept separate from :mod:`amussis.base.process_runner` so the runner module
stays under the module-size ratchet; spawn and process-tree termination stay
in the runner.
"""

from __future__ import annotations

import logging
import math
import os
import signal
import subprocess
import threading
import time
from typing import Any

from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.process_result import (
    _capped_stream_value,
    _close_stream,
    _sigterm_exit,
    _universal_newlines,
)

logger = logging.getLogger(__name__)

__all__ = [
    "_cap_communicated_outputs",
    "_close_streams",
    "_decode_drained_outputs",
    "_expired_error",
    "_install_sigterm_handler",
    "_needs_stdin_writer",
    "_normalize_input",
    "_popen_platform_kwargs",
    "_raise_for_check",
    "_resolve_effective_timeout",
    "_restore_sigterm_handler",
    "_start_threads",
    "_validate_run_limits",
]


def _install_sigterm_handler() -> Any:
    """Install the POSIX main-thread SIGTERM handler; return the previous."""
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        return signal.signal(signal.SIGTERM, _sigterm_exit)
    return None


def _restore_sigterm_handler(prev_sigterm: Any) -> None:
    try:
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
    except (OSError, ValueError) as exc:
        log_best_effort_failure(logger, "restore the SIGTERM handler", exc)


def _close_streams(out_stream: Any, err_stream: Any, in_stream: Any) -> None:
    for stream in (out_stream, err_stream, in_stream):
        _close_stream(stream)


def _start_threads(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.start()


def _needs_stdin_writer(
    use_wait: bool,
    drain_mode: bool,
    capture_output: bool,
    input_bytes: bytes | None,
    in_stream: Any,
) -> bool:
    return bool(
        use_wait
        and (drain_mode or not capture_output)
        and input_bytes is not None
        and in_stream is not None
    )


def _validate_byte_limit(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0:
        raise ValueError(f"{name} must be >= 0")


def _validate_run_limits(
    max_output_bytes: int, max_input_bytes: int, timeout: float | None,
) -> None:
    _validate_byte_limit("max_output_bytes", max_output_bytes)
    _validate_byte_limit("max_input_bytes", max_input_bytes)
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a finite number or None")
        if not math.isfinite(timeout):
            raise ValueError("timeout must be finite")


def _normalize_input(
    input: str | bytes | None,
    max_input_bytes: int,
    encoding: str,
    errors: str,
) -> bytes | None:
    if input is None:
        return None
    if isinstance(input, bytes):
        if len(input) > max_input_bytes:
            raise ValueError(
                f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
            )
        return input
    if isinstance(input, str):
        # Gate on encoded length pre-Popen (char count understates it).
        if len(input) > max_input_bytes:
            raise ValueError(
                f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
            )
        input_bytes = input.encode(encoding, errors)
        if len(input_bytes) > max_input_bytes:
            raise ValueError(
                f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
            )
        return input_bytes
    raise TypeError("run_bounded input must be str, bytes, or None")


def _resolve_effective_timeout(
    result_args: list[str] | str,
    timeout: float | None,
    deadline: float | None,
) -> float | None:
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(result_args, timeout or 0)
    return remaining if timeout is None else min(timeout, remaining)


def _popen_platform_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        }
    return {"start_new_session": True}


def _decode_drained_outputs(
    stdout_state: dict[str, Any],
    stderr_state: dict[str, Any],
    unfinished: list[bool],
    *,
    text: bool,
    encoding: str,
    errors: str,
) -> tuple[Any, Any, bool, bool]:
    stdout_value: Any
    stderr_value: Any
    if text:
        stdout_value = _universal_newlines(
            bytes(stdout_state.get("data", b"")).decode(encoding, errors)
        )
        stderr_value = _universal_newlines(
            bytes(stderr_state.get("data", b"")).decode(encoding, errors)
        )
    else:
        stdout_value = bytes(stdout_state.get("data", b""))
        stderr_value = bytes(stderr_state.get("data", b""))
    out_truncated = bool(stdout_state.get("truncated", False)) or unfinished[0]
    err_truncated = bool(stderr_state.get("truncated", False)) or unfinished[1]
    return stdout_value, stderr_value, out_truncated, err_truncated


def _cap_communicated_outputs(
    raw_out: Any,
    raw_err: Any,
    *,
    max_output_bytes: int,
    encoding: str,
    errors: str,
    text: bool,
) -> tuple[Any, Any, bool, bool]:
    stdout_value, out_truncated = _capped_stream_value(
        raw_out, max_output_bytes, encoding, errors, text
    )
    stderr_value, err_truncated = _capped_stream_value(
        raw_err, max_output_bytes, encoding, errors, text
    )
    return stdout_value, stderr_value, out_truncated, err_truncated


def _expired_error(
    result_args: list[str] | str,
    timeout: float,
    stdout_value: Any,
    stderr_value: Any,
    out_truncated: bool,
    err_truncated: bool,
) -> subprocess.TimeoutExpired:
    expired_exc = subprocess.TimeoutExpired(
        result_args, timeout, output=stdout_value, stderr=stderr_value
    )
    setattr(expired_exc, "output_truncated", out_truncated)
    setattr(expired_exc, "stderr_truncated", err_truncated)
    return expired_exc


def _raise_for_check(
    check: bool,
    returncode: int,
    result_args: list[str] | str,
    stdout_value: Any,
    stderr_value: Any,
    out_truncated: bool,
    err_truncated: bool,
) -> None:
    if not (check and returncode):
        return
    check_exc = subprocess.CalledProcessError(
        returncode, result_args, output=stdout_value, stderr=stderr_value
    )
    setattr(check_exc, "output_truncated", out_truncated)
    setattr(check_exc, "stderr_truncated", err_truncated)
    raise check_exc
