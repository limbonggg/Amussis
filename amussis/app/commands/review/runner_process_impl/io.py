"""I/O and log helpers for review batch process execution."""

from __future__ import annotations

import logging
import os
import signal
import subprocess  # nosec
import threading
import time
from collections.abc import Callable
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure

from .runner_streams import (
    OpencodeJsonStreamExtractor,
    RovodevJsonObjectScanner,
    _output_file_status_text,
    extract_payload_from_log,
    extract_text_from_opencode_json_stream,
    output_file_has_json_payload,
)
from .types import _AttemptContext, _RunnerState

logger = logging.getLogger(__name__)

_TERMINATE_GRACE_SECONDS = 3.0

_ACTIVE_RUNNER_PROCESSES: dict[int, subprocess.Popen[str]] = {}
_ACTIVE_RUNNER_PROCESSES_LOCK = threading.Lock()

_SIG_TERM = getattr(signal, "SIGTERM", None)
_SIG_KILL = getattr(signal, "SIGKILL", None)



def runner_spawn_kwargs() -> dict[str, object]:
    """Return the ``Popen`` kwargs that isolate a runner in its own group.

    A batch runner is an external CLI wrapper that spawns helpers of its own.
    Giving it a session of its own also gives it a process group of its own,
    which is what lets termination reach those grandchildren with ``killpg``.
    Without it they keep running -- and keep the stdout/stderr pipes open --
    after the review was cancelled, so the stream drains block until the batch
    timeout.  Windows has no process groups; the direct child is all that can
    be signalled there, so no extra kwargs are used.
    """
    if os.name != "posix":
        return {}
    return {"start_new_session": True}

def _register_runner_process(process: subprocess.Popen[str]) -> None:
    """Track *process* so an interrupted run can terminate it."""
    with _ACTIVE_RUNNER_PROCESSES_LOCK:
        _ACTIVE_RUNNER_PROCESSES[id(process)] = process

def _unregister_runner_process(process: subprocess.Popen[str]) -> None:
    """Stop tracking *process* (idempotent)."""
    with _ACTIVE_RUNNER_PROCESSES_LOCK:
        _ACTIVE_RUNNER_PROCESSES.pop(id(process), None)

def _runner_process_group(process: subprocess.Popen[str]) -> int | None:
    """Return the runner's own process group, when signalling it is safe.

    Only a process that leads its own group can be signalled as a group: for
    any other child ``killpg`` would reach whatever group it was born into,
    which is this process and its shell job.
    """
    getpgid = getattr(os, "getpgid", None)
    if getpgid is None:
        return None
    try:
        pgid = int(getpgid(process.pid))
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    return pgid if pgid == process.pid else None

def _signal_runner(
    process: subprocess.Popen[str],
    *,
    force: bool,
    pgid: int | None,
) -> None:
    """Send SIGTERM/SIGKILL to the runner's group, falling back to the runner."""
    if pgid is not None:
        signum = _SIG_KILL if force else _SIG_TERM
        if signum is not None:
            try:
                os.killpg(pgid, signum)
                return
            except (
                AttributeError,
                ProcessLookupError,
                PermissionError,
                OSError,
            ) as exc:
                log_best_effort_failure(
                    logger,
                    f"signal review runner process group {pgid}",
                    exc,
                )
    if force:
        process.kill()
    else:
        process.terminate()

def _kill_runner_group_remainder(pgid: int | None) -> None:
    """SIGKILL group members the runner left behind (wrapper grandchildren).

    The group id is the runner's pid and the runner has been reaped, so any
    member still in the group is an orphan the review no longer owns -- it is
    exactly the process that would otherwise keep burning tokens.
    """
    if pgid is None or _SIG_KILL is None:
        return
    try:
        os.killpg(pgid, _SIG_KILL)
    except ProcessLookupError:
        return
    except (AttributeError, PermissionError, OSError) as exc:
        log_best_effort_failure(logger, "kill leftover review runner processes", exc)

def _terminate_process(process: subprocess.Popen[str]) -> None:
    """Terminate (then kill) a subprocess and the grandchildren it spawned."""
    try:
        if process.poll() is not None:
            return
        pgid = _runner_process_group(process)
        try:
            _signal_runner(process, force=False, pgid=pgid)
            process.wait(timeout=_TERMINATE_GRACE_SECONDS)
            _kill_runner_group_remainder(pgid)
            return
        except (OSError, subprocess.SubprocessError) as exc:
            log_best_effort_failure(
                logger,
                "terminate review subprocess before kill fallback",
                exc,
            )
        try:
            _signal_runner(process, force=True, pgid=pgid)
            process.wait(timeout=_TERMINATE_GRACE_SECONDS)
        except (OSError, subprocess.SubprocessError):
            return
    finally:
        _unregister_runner_process(process)

def terminate_active_runner_processes(
    *,
    grace_seconds: float = _TERMINATE_GRACE_SECONDS,
) -> int:
    """Terminate every registered in-flight runner; return how many there were.

    Used when a parallel run is unwound (Ctrl-C): the queued batches have been
    cancelled, and the runners that did start must stop now instead of running
    on to ``batch_timeout_seconds``.  Signalling happens before waiting, so the
    whole sweep costs at most *grace_seconds* however many runners are live.
    """
    with _ACTIVE_RUNNER_PROCESSES_LOCK:
        registered = list(_ACTIVE_RUNNER_PROCESSES.values())
    processes: list[subprocess.Popen[str]] = []
    for process in registered:
        if process.poll() is None:
            processes.append(process)
        else:
            _unregister_runner_process(process)
    if not processes:
        return 0
    groups = [_runner_process_group(process) for process in processes]
    for process, pgid in zip(processes, groups, strict=True):
        try:
            _signal_runner(process, force=False, pgid=pgid)
        except (OSError, subprocess.SubprocessError) as exc:
            log_best_effort_failure(
                logger,
                "terminate interrupted review runner",
                exc,
            )
    deadline = time.monotonic() + max(0.0, grace_seconds)
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except (OSError, subprocess.SubprocessError):
            continue
    for process, pgid in zip(processes, groups, strict=True):
        try:
            _kill_runner_group_remainder(pgid)
            if process.poll() is None:
                _signal_runner(process, force=True, pgid=None)
                process.wait(timeout=1.0)
        except (OSError, subprocess.SubprocessError) as exc:
            log_best_effort_failure(
                logger,
                "kill interrupted review runner",
                exc,
            )
        finally:
            _unregister_runner_process(process)
    return len(processes)


def _drain_stream(
    stream,
    sink: list[str],
    state: _RunnerState,
    stdout_text_observer: Callable[[str], None] | None = None,
) -> None:
    """Read lines from *stream* into *sink*, updating activity timestamp.

    An observer is handed only the bytes that arrived since the previous line,
    never a re-join of the whole sink: the per-line cost is O(new bytes), not
    O(total).  A join of the full buffer is exactly what made a long-running
    runner quadratic in its output size.

    The observer is also handed exactly one empty chunk when the drain ends.
    That is the only EOF signal a streaming observer gets, and it is what lets
    a stateful parser consume a final line that arrived without a trailing
    newline (``stream.readline`` returns it, but no further chunk follows).
    """
    if stream is None:
        return
    cursor = state.stdout_observer_cursor

    try:
        for chunk in iter(stream.readline, ""):
            if not chunk:
                break
            with state.lock:
                sink.append(chunk)
                state.last_stream_activity = time.monotonic()
                seen = cursor
                cursor = len(sink)
                if stdout_text_observer is not None:
                    state.stdout_observer_cursor = cursor
            if stdout_text_observer is None or cursor <= seen:
                continue
            new_text = "".join(sink[seen:cursor])
            try:
                stdout_text_observer(new_text)
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                if not state.stdout_observer_error_logged:
                    state.stdout_observer_error_logged = True
                    log_best_effort_failure(
                        logger, "forward review runner stdout chunk to observer", exc
                    )
                continue
    except (OSError, ValueError) as exc:  # pragma: no cover - defensive boundary
        with state.lock:
            sink.append(f"\n[stream read error: {exc}]\n")
    finally:
        try:
            stream.close()
        except (OSError, ValueError) as exc:
            log_best_effort_failure(logger, "close review batch stream", exc)
        if stdout_text_observer is not None:
            try:
                stdout_text_observer("")
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                if not state.stdout_observer_error_logged:
                    state.stdout_observer_error_logged = True
                    log_best_effort_failure(
                        logger, "flush review runner stdout observer", exc
                    )


def _live_status_lines(ctx: _AttemptContext, note: str) -> list[str]:
    """Render the point-in-time status fields shared by every snapshot tick.

    Callers hold ``state.lock`` (or own the state); *note* is passed in so this
    helper never re-acquires it.
    """
    elapsed_seconds = int(max(0.0, time.monotonic() - ctx.started_monotonic))
    note_block = f"\nRUNNER NOTE: {note}" if note else ""
    return [
        "STATUS: running",
        f"STARTED AT: {ctx.started_at_iso}",
        f"ELAPSED: {elapsed_seconds}s",
        f"OUTPUT FILE: {_output_file_status_text(ctx.output_file)}",
    ] + ([note_block] if note_block else [])


def _live_snapshot_header(state: _RunnerState, ctx: _AttemptContext) -> str:
    """First write for one attempt: identity plus the first status block."""
    return "\n\n".join([ctx.header, *_live_status_lines(ctx, state.runner_note)]) + "\n\n"


def _append_live_text(log_file: Path, text: str) -> bool:
    """Append *text* to *log_file*; return False when the append was unsafe.

    ``write(2)`` may legally return short, so the bytes are written in a loop
    rather than assumed delivered by one call.
    """
    if not text:
        return True
    try:
        fd = os.open(log_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    except (OSError, TypeError, ValueError):
        return False
    try:
        payload = text.encode("utf-8")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def _ensure_live_log_file(ctx: _AttemptContext) -> None:
    """Create the live log (and its directory) before the first append.

    The directory is normally created by ``prepare_run_artifacts``; this keeps
    the append path safe for a caller that hands us a fresh path.
    """
    log_file = ctx.log_file
    try:
        parent = log_file.parent
    except (AttributeError, TypeError, ValueError):
        return
    if not parent.exists():
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except (OSError, TypeError, ValueError):
            return
    if log_file.exists():
        return
    try:
        ctx.safe_write_text_fn(log_file, "")
    except (OSError, RuntimeError, TypeError, ValueError):
        pass


def _truncate_live_log(log_file: Path) -> None:
    """Empty *log_file* in place, ignoring a file that does not exist yet."""
    try:
        fd = os.open(log_file, os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o644)
    except (OSError, TypeError, ValueError):
        return
    os.close(fd)


def _write_live_snapshot(state: _RunnerState, ctx: _AttemptContext) -> None:
    """Extend the live log by exactly the bytes that arrived since the last tick.

    The file is append-only while the runner is alive.  Rewriting the whole log
    every interval made the live-writer cost O(total output) per tick -- and
    therefore O(total^2) over a batch -- which is what this replaces.

    Each attempt truncates the log on its first snapshot: a retry must not
    append after the previous attempt's canonical ``STDOUT:`` section, or
    :func:`extract_payload_from_log` would rfind the older marker and never
    salvage the retry's payload.  A status block is written on *every* tick so
    ELAPSED keeps advancing while the runner is quiet, as it did before.
    """
    with state.lock:
        stdout_new = "".join(state.stdout_chunks[state.live_stdout_cursor :])
        stderr_new = "".join(state.stderr_chunks[state.live_stderr_cursor :])
        header_written = state.live_header_written
        note = state.runner_note
        _ensure_live_log_file(ctx)
        if not header_written:
            _truncate_live_log(ctx.log_file)
            if not _append_live_text(ctx.log_file, _live_snapshot_header(state, ctx)):
                return
            state.live_header_written = True
        parts = _live_status_lines(ctx, note)
        if stdout_new:
            parts.append(f"STDOUT (live):\n{stdout_new}")
        if stderr_new:
            parts.append(f"STDERR (live):\n{stderr_new}")
        block = "\n\n".join(parts) + "\n"
        if not _append_live_text(ctx.log_file, block):
            ctx.safe_write_text_fn(ctx.log_file, block)
            return
        state.live_stdout_cursor = len(state.stdout_chunks)
        state.live_stderr_cursor = len(state.stderr_chunks)


def _start_live_writer(
    state: _RunnerState,
    ctx: _AttemptContext,
    interval: float,
) -> threading.Thread:
    """Spawn a daemon thread that periodically writes live log snapshots."""

    def _loop() -> None:
        while not state.stop_event.wait(interval):
            _write_live_snapshot(state, ctx)

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread


def _check_stall(
    output_file: Path,
    prev_sig: tuple[int, int] | None,
    prev_stable: float | None,
    now: float,
    last_activity: float,
    threshold: int,
) -> tuple[bool, tuple[int, int] | None, float | None]:
    """Check for runner stall. Returns (stalled, new_sig, new_stable_since).

    When no output artifact exists yet the batch is still initialising — the
    stall detector must not declare a stall.  The caller already enforces the
    real timeout, so batches that never produce output will still be killed;
    they just won't be killed *early* by the stall heuristic.
    """
    try:
        stat = output_file.stat()
        current_signature: tuple[int, int] | None = (
            int(stat.st_size),
            int(stat.st_mtime),
        )
    except OSError:
        current_signature = None
    if current_signature is None:
        baseline = prev_stable if isinstance(prev_stable, int | float) else now
        return False, None, baseline
    if current_signature != prev_sig:
        return False, current_signature, now
    if prev_stable is None:
        return False, prev_sig, prev_stable
    output_age = now - prev_stable
    stream_idle = now - last_activity
    if output_age >= threshold and stream_idle >= threshold:
        return True, prev_sig, prev_stable
    return False, prev_sig, prev_stable



__all__ = [
    "OpencodeJsonStreamExtractor",
    "RovodevJsonObjectScanner",
    "_check_stall",
    "_drain_stream",
    "output_file_has_json_payload",
    "_output_file_status_text",
    "_register_runner_process",
    "_start_live_writer",
    "_terminate_process",
    "_unregister_runner_process",
    "_write_live_snapshot",
    "extract_payload_from_log",
    "extract_text_from_opencode_json_stream",
    "runner_spawn_kwargs",
    "terminate_active_runner_processes",
]
