"""Bounded synchronous child-process runner (split out of
:mod:`amussis.base.exec_resolution`): prepared spawn, scrubbed env,
output caps, timeout/interrupt tree-kill, truncation flags, deadline.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import os
import signal
import subprocess  # nosec B404
import threading
from typing import Any, Literal, TypedDict, TypeVar, Unpack, overload

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.process_cancel import (
    ProcessCancelError,
    ProcessCancelToken,
    current_process_cancel_token,
)
from amussis.base.process_result import (
    _close_stream,
    _drain_stream,
    _write_stdin,
)
from amussis.base.process_runner_steps import (
    _cap_communicated_outputs,
    _close_streams,
    _decode_drained_outputs,
    _expired_error,
    _install_sigterm_handler,
    _needs_stdin_writer,
    _normalize_input,
    _popen_platform_kwargs,
    _raise_for_check,
    _resolve_effective_timeout,
    _restore_sigterm_handler,
    _start_threads,
    _validate_run_limits,
)
from amussis.base.runtime_state import current_runtime_context

__all__ = [
    "BoundedCompletedProcess",
    "DEFAULT_MAX_INPUT_BYTES",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "LARGE_MAX_OUTPUT_BYTES",
    "ProcessCancelError",
    "UnsafeToolInvocationError",
    "run_bounded",
    "terminate_process_tree",
]

#: Per-stream cap for :func:`run_bounded` (each stream; excess drained/dropped).
DEFAULT_MAX_OUTPUT_BYTES = 1_048_576

#: Raised per-stream cap for large outputs (``git ls-files``, bandit/knip JSON).
LARGE_MAX_OUTPUT_BYTES = 16 * 1_048_576

#: Cap for optional ``input`` payload fed to the child's stdin.
DEFAULT_MAX_INPUT_BYTES = 1_048_576

_TASKKILL_TIMEOUT_SECONDS = 10
_DRAIN_GRACE_SECONDS = 2.0

_OutputT = TypeVar("_OutputT")


class BoundedCompletedProcess(subprocess.CompletedProcess[_OutputT]):
    """Completed process flagged when a captured stream hit the cap:
    callers must not parse flagged output as complete (exit code is
    unaffected); streams are ``str``/``bytes``, or ``None`` uncaptured.
    """

    output_truncated: bool
    stderr_truncated: bool

    def __init__(
        self, args: list[str] | str, returncode: int,
        stdout: _OutputT | None = None, stderr: _OutputT | None = None, *,
        output_truncated: bool = False, stderr_truncated: bool = False,
    ) -> None:
        super().__init__(args, returncode, stdout, stderr)
        self.output_truncated = output_truncated
        self.stderr_truncated = stderr_truncated

    @property
    def truncated(self) -> bool:
        return self.output_truncated or self.stderr_truncated


def _join_drains(
    streams: list[Any], threads: list[threading.Thread],
) -> list[bool]:
    """Join drains, closing pipes a survivor still holds; per-thread
    still-alive flags (survivor state unpublished → flagged truncated).
    """
    for thread in threads:
        if thread.ident is not None: thread.join(timeout=_DRAIN_GRACE_SECONDS)
    if any(thread.is_alive() for thread in threads):
        for stream in streams:
            _close_stream(stream)
        for thread in threads:
            if thread.ident is not None: thread.join(timeout=_DRAIN_GRACE_SECONDS)
    return [thread.is_alive() or thread.ident is None for thread in threads]


def _join_writer(writer: threading.Thread, stream: Any) -> None:
    """Join the stdin writer, closing the pipe a survivor still holds."""
    if writer.ident is None: return
    writer.join(timeout=_DRAIN_GRACE_SECONDS)
    if writer.is_alive():
        _close_stream(stream)
        writer.join(timeout=_DRAIN_GRACE_SECONDS)


def terminate_process_tree(
    proc: subprocess.Popen[Any], *, scan_root: str | os.PathLike[str] | None = None
) -> None:
    """Best-effort kill of *proc* and descendants: POSIX ``killpg`` on the
    session group; Windows ``taskkill /T`` outside *scan_root*, else direct child.
    """
    if os.name == "nt":
        root = scan_root if scan_root is not None else os.getcwd()
        taskkill = resolve_tool_path("taskkill", root)
        if taskkill is not None:
            try:
                killer = subprocess.Popen(
                    [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=build_child_env(),
                )
                try:
                    killer.communicate(timeout=_TASKKILL_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    killer.kill()
                    killer.wait(timeout=_DRAIN_GRACE_SECONDS)
            except (AttributeError, OSError, subprocess.TimeoutExpired, TypeError):
                pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        return
    except (AttributeError, OSError, PermissionError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _wait_with_termination(
    proc: Any,
    effective_timeout: float | None,
    cancel_event: threading.Event,
    kill_root: str | os.PathLike[str] | None,
) -> bool:
    """Wait for *proc*; on timeout kill the tree and grace-wait, report expiry."""
    try:
        proc.wait(timeout=effective_timeout)
    except subprocess.TimeoutExpired:
        expired = not cancel_event.is_set()
        terminate_process_tree(proc, scan_root=kill_root)
        try:
            proc.wait(timeout=_DRAIN_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        return expired
    return False


def _register_cancel(
    cancel_token: ProcessCancelToken,
    cancel_event: threading.Event,
    proc: Any,
    kill_root: str | os.PathLike[str] | None,
) -> Callable[[], None]:
    """Register the cancellation callback that kills *proc* unless exited."""

    def _cancel_child() -> None:
        cancel_event.set()
        poll = getattr(proc, "poll", None)
        try:
            if callable(poll) and poll() is not None:
                return
            terminate_process_tree(proc, scan_root=kill_root)
        except Exception:
            pass

    return cancel_token.register(_cancel_child)


def _communicate_with_caps(
    proc: Any,
    input_bytes: bytes | None,
    effective_timeout: float | None,
    result_args: list[str] | str,
    *,
    capture_output: bool,
    max_output_bytes: int,
    encoding: str,
    errors: str,
    text: bool,
    cancel_event: threading.Event,
    kill_root: str | os.PathLike[str] | None,
) -> tuple[Any, Any, bool, bool]:
    """Communicate seam for injected Popen doubles without pipes, capped."""
    try:
        if input_bytes is not None:
            raw_out, raw_err = proc.communicate(
                input=input_bytes, timeout=effective_timeout
            )
        else:
            raw_out, raw_err = proc.communicate(timeout=effective_timeout)
    except subprocess.TimeoutExpired as exc:
        terminate_process_tree(proc, scan_root=kill_root)
        raw_out, raw_err = proc.communicate()
        if not cancel_event.is_set():
            if capture_output:
                stdout_value, stderr_value, out_truncated, err_truncated = (
                    _cap_communicated_outputs(
                        raw_out, raw_err,
                        max_output_bytes=max_output_bytes,
                        encoding=encoding, errors=errors, text=text,
                    )
                )
            else:
                stdout_value, stderr_value = None, None
                out_truncated = err_truncated = False
            expired_exc = _expired_error(
                result_args, effective_timeout or 0,
                stdout_value, stderr_value, out_truncated, err_truncated,
            )
            raise expired_exc from exc
    if capture_output:
        return _cap_communicated_outputs(
            raw_out, raw_err,
            max_output_bytes=max_output_bytes,
            encoding=encoding, errors=errors, text=text,
        )
    return None, None, False, False


def _cleanup_after_interrupt(
    proc: Any,
    kill_root: str | os.PathLike[str] | None,
    threads: list[threading.Thread],
    out_stream: Any,
    err_stream: Any,
    in_stream: Any,
    writer: threading.Thread | None,
) -> None:
    """Best-effort cleanup after an interrupt; never masks the original error."""
    if proc is not None:
        try:
            terminate_process_tree(proc, scan_root=kill_root)
        except BaseException:
            pass
        try:
            proc.wait(timeout=_DRAIN_GRACE_SECONDS)
        except BaseException:
            pass
    try:
        if threads:
            _join_drains([out_stream, err_stream], threads)
        if writer is not None:
            _join_writer(writer, in_stream)
    except BaseException:
        pass


class _RunBoundedKwargs(TypedDict, total=False):
    """Shared keyword options for the ``run_bounded`` overloads."""

    timeout: float | None
    env: Mapping[str, str | None] | None
    cwd: str | os.PathLike[str] | None
    max_output_bytes: int
    encoding: str
    errors: str
    check: bool
    scan_root: str | os.PathLike[str] | None
    shell: bool
    input: str | bytes | None
    max_input_bytes: int


@overload
def run_bounded(
    cmd: list[str] | tuple[str, ...] | str, *, text: Literal[True] = True,
    capture_output: Literal[True] = True, **kwargs: Unpack[_RunBoundedKwargs],
) -> BoundedCompletedProcess[str]: ...
@overload
def run_bounded(
    cmd: list[str] | tuple[str, ...] | str, *, text: Literal[False] = False,
    capture_output: Literal[True] = True, **kwargs: Unpack[_RunBoundedKwargs],
) -> BoundedCompletedProcess[bytes]: ...
@overload
def run_bounded(
    cmd: list[str] | tuple[str, ...] | str, *, text: bool = True,
    capture_output: Literal[False] = False, **kwargs: Unpack[_RunBoundedKwargs],
) -> BoundedCompletedProcess[None]: ...
@overload
def run_bounded(
    cmd: list[str] | tuple[str, ...] | str, *, text: bool = True,
    capture_output: bool = True, **kwargs: Unpack[_RunBoundedKwargs],
) -> BoundedCompletedProcess[Any]: ...


def run_bounded(
    cmd: list[str] | tuple[str, ...] | str, *, timeout: float | None = None,
    env: Mapping[str, str | None] | None = None, cwd: str | os.PathLike[str] | None = None,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES, encoding: str = "utf-8",
    errors: str = "replace",
    check: bool = False, text: bool = True, capture_output: bool = True,
    scan_root: str | os.PathLike[str] | None = None, shell: bool = False,
    input: str | bytes | None = None,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
) -> BoundedCompletedProcess[Any]:
    """Run *cmd* synchronously under a timeout and per-stream output caps.

    *cmd* goes through :func:`prepare_spawn_command`, so a ``.cmd``/``.bat``
    shim argv carrying cmd.exe metacharacters raises
    :class:`UnsafeToolInvocationError` before any process is created;
    *env* is an overlay via :func:`build_child_env` (scrubbed last);
    ``shell=True`` refused.
    Modes mirror ``subprocess.run``: text decodes universal-newline,
    binary retains raw capped bytes, ``capture_output=False`` inherits
    live streams (result ``None``). Streams drain concurrently keeping
    the first *max_output_bytes* each; timeout/ambient deadline bounds
    wall time (neither = unbounded). Timeout raises ``TimeoutExpired``
    with capped partial output + truncation attrs (also set on
    ``CalledProcessError``); truncation is flagged, never folded into
    the returncode, and an unfinishable drain flags its stream.
    *input* feeds from a writer thread (at most *max_input_bytes*);
    oversized raises ``ValueError`` pre-spawn when knowable. On
    interrupt the tree is terminated like timeout, threads joined,
    error re-raised — cleanup errors never mask it. POSIX main-thread
    callers also get a ``SIGTERM`` handler exiting ``128 + signum``
    through the same cleanup (threaded/Windows boundary: trust doc).
    Windows taskkill root: *scan_root*, else child *cwd*, else cwd.
    """
    _validate_run_limits(max_output_bytes, max_input_bytes, timeout)
    input_bytes = _normalize_input(input, max_input_bytes, encoding, errors)
    if shell:
        raise ValueError("run_bounded does not support shell=True")
    cancel_token = current_process_cancel_token()
    if cancel_token is not None:
        cancel_token.raise_if_cancelled()
    result_args: list[str] | str = cmd if isinstance(cmd, str) else list(cmd)
    deadline = current_runtime_context().child_process_deadline
    effective_timeout = _resolve_effective_timeout(result_args, timeout, deadline)
    spawn_cmd = cmd if isinstance(cmd, str) else prepare_spawn_command(list(cmd))
    child_env = build_child_env(env)
    kill_root = scan_root if scan_root is not None else cwd
    popen_kwargs = _popen_platform_kwargs()
    proc: Any = None
    stdout_value: Any = None
    stderr_value: Any = None
    out_truncated = err_truncated = False
    stdout_state: dict[str, Any] = {}
    stderr_state: dict[str, Any] = {}
    stdin_state: dict[str, Any] = {}
    out_stream: Any = None
    err_stream: Any = None
    in_stream: Any = None
    writer: threading.Thread | None = None
    expired = False
    threads: list[threading.Thread] = []
    cancel_event = threading.Event()
    cancel_unregister: Callable[[], None] | None = None
    # POSIX main-thread SIGTERM handler (raises; cleanup below kills tree).
    prev_sigterm = _install_sigterm_handler()
    try:
        proc = subprocess.Popen(
            spawn_cmd,
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None,
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            cwd=cwd,
            env=child_env,
            **popen_kwargs,
        )
        if cancel_token is not None:
            cancel_unregister = _register_cancel(
                cancel_token, cancel_event, proc, kill_root
            )
        out_stream = getattr(proc, "stdout", None)
        err_stream = getattr(proc, "stderr", None)
        in_stream = getattr(proc, "stdin", None)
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
            writer.start()
        if drain_mode:
            threads = [
                threading.Thread(target=_drain_stream, daemon=True,
                                 args=(out_stream, max_output_bytes, stdout_state)),
                threading.Thread(target=_drain_stream, daemon=True,
                                 args=(err_stream, max_output_bytes, stderr_state)),
            ]
            _start_threads(threads)
            expired = _wait_with_termination(
                proc, effective_timeout, cancel_event, kill_root
            )
            unfinished = _join_drains([out_stream, err_stream], threads)
            if writer is not None:
                _join_writer(writer, in_stream)
            stdout_value, stderr_value, out_truncated, err_truncated = (
                _decode_drained_outputs(
                    stdout_state, stderr_state, unfinished,
                    text=text, encoding=encoding, errors=errors,
                )
            )
        elif use_wait and not capture_output:
            # Inherited live streams: wait only; values stay None.
            expired = _wait_with_termination(
                proc, effective_timeout, cancel_event, kill_root
            )
            if writer is not None:
                _join_writer(writer, in_stream)
        else:
            # Injected Popen doubles without pipes: communicate seam, capped.
            stdout_value, stderr_value, out_truncated, err_truncated = (
                _communicate_with_caps(
                    proc, input_bytes, effective_timeout, result_args,
                    capture_output=capture_output,
                    max_output_bytes=max_output_bytes,
                    encoding=encoding, errors=errors, text=text,
                    cancel_event=cancel_event, kill_root=kill_root,
                )
            )
    except subprocess.TimeoutExpired:
        raise
    except BaseException:
        # Cleanup must never mask the original interrupt: suppress each
        # step's failure, then re-raise the original error unchanged.
        _cleanup_after_interrupt(
            proc, kill_root, threads, out_stream, err_stream, in_stream, writer
        )
        raise
    finally:
        if cancel_unregister is not None:
            cancel_unregister()
        _close_streams(out_stream, err_stream, in_stream)
        _restore_sigterm_handler(prev_sigterm)
    if cancel_event.is_set():
        raise ProcessCancelError("child process cancelled")
    if expired:
        raise _expired_error(
            result_args, effective_timeout or 0,
            stdout_value, stderr_value, out_truncated, err_truncated
        )
    if stdin_state.get("overflow"):
        raise ValueError(
            f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
        )
    returncode = proc.returncode if proc.returncode is not None else -1
    _raise_for_check(
        check, returncode, result_args,
        stdout_value, stderr_value, out_truncated, err_truncated,
    )
    return BoundedCompletedProcess(
        result_args, returncode, stdout_value, stderr_value,
        output_truncated=out_truncated, stderr_truncated=err_truncated,
    )
