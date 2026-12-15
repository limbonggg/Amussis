"""Bounded synchronous child-process runner (split out of
:mod:`amussis.base.exec_resolution`): prepared spawn, scrubbed env,
output caps, timeout/interrupt tree-kill, truncation flags, deadline.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
import signal
import subprocess  # nosec B404
import threading
import time
from typing import Any, Literal, TypedDict, TypeVar, Unpack, overload

from amussis.base.exec_resolution import (
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.runtime_state import current_runtime_context

__all__ = [
    "BoundedCompletedProcess",
    "DEFAULT_MAX_INPUT_BYTES",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "LARGE_MAX_OUTPUT_BYTES",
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


def _drain_stream(stream: Any, limit: int, state: dict[str, Any]) -> None:
    """Drain one pipe to EOF keeping only its first *limit* bytes."""
    kept = bytearray()
    truncated = False
    read_once = getattr(stream, "read1", None) or stream.read
    try:
        while True:
            chunk = read_once(65536)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", "replace")
            room = limit - len(kept)
            if room > 0:
                kept.extend(chunk[:room])
            if len(chunk) > room:
                truncated = True
            # Publish per chunk so an unfinishable drain leaves its bytes.
            state["data"] = kept
            state["truncated"] = truncated
    except (OSError, ValueError):
        pass
    state["data"] = bytes(kept)


def _write_stdin(
    stream: Any, payload: bytes, limit: int, state: dict[str, Any],
) -> None:
    """Feed *payload* to the child's stdin beside the drains (a full
    pipe cannot deadlock against a producing child); overflow flags
    ``state["overflow"]`` so partial input never yields a result.
    """
    written = 0
    try:
        view = memoryview(payload)
        for offset in range(0, len(view), 65536):
            chunk = view[offset : offset + 65536]
            written += len(chunk)
            if written > limit:
                state["overflow"] = True
                return
            stream.write(chunk)
        flush = getattr(stream, "flush", None)
        if callable(flush):
            flush()
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except (AttributeError, OSError, ValueError):
            pass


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
            try:
                stream.close()
            except (AttributeError, OSError, ValueError):
                pass
        for thread in threads:
            if thread.ident is not None: thread.join(timeout=_DRAIN_GRACE_SECONDS)
    return [thread.is_alive() or thread.ident is None for thread in threads]


def _join_writer(writer: threading.Thread, stream: Any) -> None:
    """Join the stdin writer, closing the pipe a survivor still holds."""
    if writer.ident is None: return
    writer.join(timeout=_DRAIN_GRACE_SECONDS)
    if writer.is_alive():
        try:
            stream.close()
        except (AttributeError, OSError, ValueError):
            pass
        writer.join(timeout=_DRAIN_GRACE_SECONDS)


def _universal_newlines(text: str) -> str:
    """LF-only text: parsers assume universal newlines, but raw pipe
    bytes leak a Windows child's CRLF; restore the translation here.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sigterm_exit(signum: int, _frame: Any) -> None:
    raise SystemExit(128 + signum)


def _capped_stream_value(
    value: Any, limit: int, encoding: str, errors: str, text: bool,
) -> tuple[Any, bool]:
    """Cap one stream to its first *limit* bytes: binary untouched,
    text decoded with universal newlines (encode = injected doubles).
    """
    if value is None:
        return ("", False) if text else (b"", False)
    data = (
        value.encode(encoding, errors) if isinstance(value, str) else bytes(value)
    )
    truncated = len(data) > limit
    if not text:
        return data[:limit], truncated
    return _universal_newlines(data[:limit].decode(encoding, errors)), truncated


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

    *cmd* goes through :func:`prepare_spawn_command`; *env* is an overlay
    via :func:`build_child_env` (scrubbed last); ``shell=True`` refused.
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
    if max_output_bytes < 0:
        raise ValueError("max_output_bytes must be >= 0")
    if max_input_bytes < 0:
        raise ValueError("max_input_bytes must be >= 0")
    input_bytes: bytes | None = None
    if input is not None:
        if isinstance(input, bytes):
            if len(input) > max_input_bytes:
                raise ValueError(
                    f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
                )
            input_bytes = input
        elif isinstance(input, str):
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
        else:
            raise TypeError("run_bounded input must be str, bytes, or None")
    if shell:
        raise ValueError("run_bounded does not support shell=True")
    result_args: list[str] | str = cmd if isinstance(cmd, str) else list(cmd)
    effective_timeout = timeout
    deadline = current_runtime_context().child_process_deadline
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(result_args, timeout or 0)
        effective_timeout = (
            remaining if timeout is None else min(timeout, remaining)
        )
    spawn_cmd = cmd if isinstance(cmd, str) else prepare_spawn_command(list(cmd))
    child_env = build_child_env(env)
    kill_root = scan_root if scan_root is not None else cwd
    popen_kwargs: dict[str, Any] = (
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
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
    # POSIX main-thread SIGTERM handler (raises; cleanup below kills tree).
    prev_sigterm: Any = None
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        prev_sigterm = signal.signal(signal.SIGTERM, _sigterm_exit)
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
        out_stream = getattr(proc, "stdout", None)
        err_stream = getattr(proc, "stderr", None)
        in_stream = getattr(proc, "stdin", None)
        use_wait = callable(getattr(proc, "wait", None))
        drain_mode = bool(
            capture_output and out_stream is not None
            and err_stream is not None and use_wait
        )
        if (
            use_wait and (drain_mode or not capture_output)
            and input_bytes is not None and in_stream is not None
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
            for thread in threads:
                thread.start()
            try:
                proc.wait(timeout=effective_timeout)
            except subprocess.TimeoutExpired:
                expired = True
                terminate_process_tree(proc, scan_root=kill_root)
                proc.wait()
            unfinished = _join_drains([out_stream, err_stream], threads)
            if writer is not None:
                _join_writer(writer, in_stream)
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
        elif use_wait and not capture_output:
            # Inherited live streams: wait only; values stay None.
            try:
                proc.wait(timeout=effective_timeout)
            except subprocess.TimeoutExpired:
                expired = True
                terminate_process_tree(proc, scan_root=kill_root)
                proc.wait()
            if writer is not None:
                _join_writer(writer, in_stream)
        else:
            # Injected Popen doubles without pipes: communicate seam, capped.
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
                if capture_output:
                    stdout_value, out_truncated = _capped_stream_value(
                        raw_out, max_output_bytes, encoding, errors, text
                    )
                    stderr_value, err_truncated = _capped_stream_value(
                        raw_err, max_output_bytes, encoding, errors, text
                    )
                expired_exc = subprocess.TimeoutExpired(
                    result_args, effective_timeout or 0,
                    output=stdout_value, stderr=stderr_value
                )
                setattr(expired_exc, "output_truncated", out_truncated)
                setattr(expired_exc, "stderr_truncated", err_truncated)
                raise expired_exc from exc
            if capture_output:
                stdout_value, out_truncated = _capped_stream_value(
                    raw_out, max_output_bytes, encoding, errors, text
                )
                stderr_value, err_truncated = _capped_stream_value(
                    raw_err, max_output_bytes, encoding, errors, text
                )
    except subprocess.TimeoutExpired:
        raise
    except BaseException:
        # Cleanup must never mask the original interrupt: suppress each
        # step's failure, then re-raise the original error unchanged.
        if proc is not None:
            try: terminate_process_tree(proc, scan_root=kill_root)
            except BaseException: pass
            try: proc.wait(timeout=_DRAIN_GRACE_SECONDS)
            except BaseException: pass
        try:
            if threads: _join_drains([out_stream, err_stream], threads)
            if writer is not None: _join_writer(writer, in_stream)
        except BaseException: pass
        raise
    finally:
        try:
            if prev_sigterm is not None: signal.signal(signal.SIGTERM, prev_sigterm)
        except (OSError, ValueError):
            pass
    if expired:
        expired_exc = subprocess.TimeoutExpired(
            result_args, effective_timeout or 0,
            output=stdout_value, stderr=stderr_value
        )
        setattr(expired_exc, "output_truncated", out_truncated)
        setattr(expired_exc, "stderr_truncated", err_truncated)
        raise expired_exc
    if stdin_state.get("overflow"):
        raise ValueError(
            f"run_bounded input exceeds max_input_bytes ({max_input_bytes})"
        )
    returncode = proc.returncode if proc.returncode is not None else -1
    if check and returncode:
        check_exc = subprocess.CalledProcessError(
            returncode, result_args, output=stdout_value, stderr=stderr_value
        )
        setattr(check_exc, "output_truncated", out_truncated)
        setattr(check_exc, "stderr_truncated", err_truncated)
        raise check_exc
    return BoundedCompletedProcess(
        result_args,
        returncode,
        stdout_value,
        stderr_value,
        output_truncated=out_truncated,
        stderr_truncated=err_truncated,
    )
