"""Regression tests for the review runner's stdin/stdout pipe ordering.

The runner used to write the whole prompt to the child's stdin *before* the
stdout/stderr drain threads and the timeout monitor existed.  A child that
fills the OS pipe buffer with stdout before it reads its prompt then blocks on
write while the parent blocks on ``stdin.write``: a permanent deadlock that the
batch timeout cannot break, because the monitor loop had not started yet.

These tests pin the fixed ordering, the bounded-write contract, and the
cleanup of the threads the runner starts.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from amussis.app.commands.review.runner_process_impl import attempts as attempts_mod
from amussis.app.commands.review.runner_process_impl.attempts import (
    _write_runner_stdin,
    run_batch_attempt,
)
from amussis.app.commands.review.runner_process_impl.types import (
    CodexBatchRunnerDeps,
    _RunnerState,
)

# Comfortably larger than a Linux pipe buffer (64 KiB) so the write cannot be
# absorbed by the kernel unless the child actually reads it.
_PIPE_FILLING_SIZE = 200_000

# Hard ceiling for a run that must not deadlock.  A deadlocked run is killed and
# reported as a failure instead of hanging the suite (pytest-timeout is not a
# dependency here).
_DEADLINE_SECONDS = 20.0


def _deps(
    popen: Any,
    *,
    timeout_seconds: int = 30,
) -> CodexBatchRunnerDeps:
    return CodexBatchRunnerDeps(
        timeout_seconds=timeout_seconds,
        subprocess_run=subprocess.run,
        timeout_error=subprocess.TimeoutExpired,
        safe_write_text_fn=lambda path, text: Path(path).write_text(
            text, encoding="utf-8"
        ),
        use_popen_runner=True,
        subprocess_popen=popen,
        live_log_interval_seconds=0.05,
        stall_after_output_seconds=0,
        output_validation_grace_seconds=0.0,
        output_validation_poll_seconds=0.01,
    )


def _run_with_deadline(
    tmp_path: Path,
    child_script: str,
    *,
    stdin_text: str | None,
    timeout_seconds: int = 30,
    deadline: float = _DEADLINE_SECONDS,
) -> tuple[Any, float]:
    """Run one popen attempt, failing instead of hanging past *deadline*."""
    spawned: list[subprocess.Popen[str]] = []

    def _popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process = subprocess.Popen(*args, **kwargs)
        spawned.append(process)
        return process

    deps = _deps(_popen, timeout_seconds=timeout_seconds)
    outcome: dict[str, Any] = {}

    def _target() -> None:
        try:
            _header, outcome["value"] = run_batch_attempt(
                cmd=[sys.executable, "-c", child_script],
                deps=deps,
                output_file=tmp_path / "out.json",
                log_file=tmp_path / "batch.log",
                log_sections=[],
                attempt=1,
                max_attempts=1,
                use_popen=True,
                live_log_interval=0.05,
                stall_seconds=0,
                stdin_text=stdin_text,
            )
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test thread
            outcome["error"] = exc

    started = time.monotonic()
    worker = threading.Thread(target=_target, daemon=True, name="runner-attempt")
    worker.start()
    worker.join(deadline)
    elapsed = time.monotonic() - started

    if worker.is_alive():
        # Break the deadlock so the abandoned worker and child can go away, then
        # fail loudly: this is the pre-fix behaviour the tests exist to catch.
        for process in spawned:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        worker.join(5)
        pytest.fail(
            "runner deadlocked: the prompt write and the child's stdout write "
            f"never completed within {deadline:.0f}s"
        )

    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"], elapsed


def _assert_no_stdin_writer_thread() -> None:
    lingering = [
        thread
        for thread in threading.enumerate()
        if thread.name == "review-runner-stdin" and thread.is_alive()
    ]
    assert lingering == []


def test_child_filling_stdout_before_reading_stdin_completes(tmp_path: Path) -> None:
    """A child may fill its stdout pipe before it starts reading the prompt."""
    prompt = "p" * _PIPE_FILLING_SIZE
    child_script = (
        "import sys\n"
        "for _ in range(4000):\n"
        "    sys.stdout.write('o' * 63 + '\\n')\n"
        "sys.stdout.flush()\n"
        "data = sys.stdin.read()\n"
        "sys.stdout.write('READ:%d\\n' % len(data))\n"
        "sys.stdout.flush()\n"
    )

    result, elapsed = _run_with_deadline(tmp_path, child_script, stdin_text=prompt)

    assert result.code == 0
    assert f"READ:{len(prompt)}" in result.stdout_text
    assert result.stdout_text.count("\n") >= 4000
    assert result.timed_out is False
    assert result.stalled is False
    assert elapsed < _DEADLINE_SECONDS
    _assert_no_stdin_writer_thread()


def test_runner_that_never_reads_stdin_is_killed_by_timeout(tmp_path: Path) -> None:
    """The monitor keeps running while the prompt is still being written."""
    prompt = "p" * _PIPE_FILLING_SIZE
    child_script = "import time\ntime.sleep(60)\n"

    result, elapsed = _run_with_deadline(
        tmp_path,
        child_script,
        stdin_text=prompt,
        timeout_seconds=1,
    )

    assert result.timed_out is True
    assert elapsed < _DEADLINE_SECONDS
    _assert_no_stdin_writer_thread()


def test_child_closing_stdin_mid_prompt_does_not_crash(tmp_path: Path) -> None:
    """A child that closes stdin while the prompt is being written is tolerated."""
    prompt = "p" * _PIPE_FILLING_SIZE
    child_script = (
        "import sys\n"
        "import time\n"
        "sys.stdin.close()\n"
        "sys.stdout.write('STDIN-CLOSED\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(0.2)\n"
    )

    result, elapsed = _run_with_deadline(tmp_path, child_script, stdin_text=prompt)

    assert result.code == 0
    assert "STDIN-CLOSED" in result.stdout_text
    assert result.timed_out is False
    assert elapsed < _DEADLINE_SECONDS
    _assert_no_stdin_writer_thread()


def test_normal_operation_returns_same_execution_result(tmp_path: Path) -> None:
    """A child that consumes the whole prompt still reports the same fields."""
    prompt = "hello prompt\n" * 100
    child_script = (
        "import sys\n"
        "data = sys.stdin.read()\n"
        "sys.stdout.write('GOT:%d\\n' % len(data))\n"
        "sys.stderr.write('ERR-MARK\\n')\n"
        "sys.stderr.flush()\n"
    )

    result, _elapsed = _run_with_deadline(tmp_path, child_script, stdin_text=prompt)

    assert result.code == 0
    assert result.stdout_text == f"GOT:{len(prompt)}\n"
    assert "ERR-MARK" in result.stderr_text
    assert result.timed_out is False
    assert result.stalled is False
    assert result.recovered_from_stall is False
    assert result.early_return is None
    _assert_no_stdin_writer_thread()


class _FakeStdin:
    """Duck-typed stand-in for ``Popen.stdin``."""

    def __init__(
        self,
        *,
        accepted: int | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.accepted = accepted
        self.error = error
        self.received: list[str] = []
        self.closed = False

    def write(self, text: str) -> int:
        if self.error is not None:
            raise self.error
        take = len(text) if self.accepted is None else min(self.accepted, len(text))
        self.received.append(text[:take])
        return take

    def flush(self) -> None:
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.closed = True
        if self.error is not None:
            raise self.error


class _FakeProcess:
    def __init__(self, stdin: _FakeStdin) -> None:
        self.stdin = stdin


def test_write_runner_stdin_retries_short_writes() -> None:
    """A partial write is retried for the remainder instead of truncating."""
    stdin = _FakeStdin(accepted=3)

    assert _write_runner_stdin(_FakeProcess(stdin), "abcdefgh") is True  # type: ignore[arg-type]

    assert "".join(stdin.received) == "abcdefgh"
    assert stdin.closed is True


def test_write_runner_stdin_tolerates_closed_pipe() -> None:
    """A child that closes stdin mid-prompt yields ``False``, not an exception."""
    stdin = _FakeStdin(error=BrokenPipeError())

    assert _write_runner_stdin(_FakeProcess(stdin), "prompt") is False  # type: ignore[arg-type]

    assert stdin.closed is True


def test_write_runner_stdin_records_truncated_prompt() -> None:
    """A prompt the child never received must leave a trace in the log note."""
    stdin = _FakeStdin(error=BrokenPipeError())
    state = _RunnerState()

    assert (
        _write_runner_stdin(_FakeProcess(stdin), "prompt", state) is False  # type: ignore[arg-type]
    )

    assert "prompt write failed after 0/6 chars" in state.runner_note
    assert "BrokenPipeError" in state.runner_note


def test_write_runner_stdin_records_nothing_on_full_delivery() -> None:
    """A fully delivered prompt must not leave a note behind."""
    stdin = _FakeStdin()
    state = _RunnerState()

    assert (
        _write_runner_stdin(_FakeProcess(stdin), "prompt", state) is True  # type: ignore[arg-type]
    )

    assert state.runner_note == ""


def test_write_runner_stdin_is_a_noop_without_prompt() -> None:
    stdin = _FakeStdin()

    assert _write_runner_stdin(_FakeProcess(stdin), None) is True  # type: ignore[arg-type]

    assert stdin.received == []
    assert stdin.closed is False


def test_failure_to_start_stdin_writer_still_terminates_and_joins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exception between the start points must not leak threads or a child."""
    spawned: list[subprocess.Popen[str]] = []

    def _popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process = subprocess.Popen(*args, **kwargs)
        spawned.append(process)
        return process

    captured: dict[str, Any] = {}
    real_finalize = attempts_mod._finalize_runner_process

    def _spy_finalize(
        process: subprocess.Popen[str],
        stdout_thread: threading.Thread,
        stderr_thread: threading.Thread,
        stdin_thread: threading.Thread | None = None,
    ) -> None:
        captured["process"] = process
        captured["stdout_thread"] = stdout_thread
        captured["stderr_thread"] = stderr_thread
        captured["stdin_thread"] = stdin_thread
        real_finalize(process, stdout_thread, stderr_thread, stdin_thread)

    def _boom(
        process: subprocess.Popen[str],
        stdin_text: str | None,
        state: Any = None,
    ) -> None:
        raise RuntimeError("cannot start stdin writer")

    monkeypatch.setattr(attempts_mod, "_finalize_runner_process", _spy_finalize)
    monkeypatch.setattr(attempts_mod, "_start_stdin_writer", _boom)

    with pytest.raises(RuntimeError, match="cannot start stdin writer"):
        run_batch_attempt(
            cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
            deps=_deps(_popen),
            output_file=tmp_path / "out.json",
            log_file=tmp_path / "batch.log",
            log_sections=[],
            attempt=1,
            max_attempts=1,
            use_popen=True,
            live_log_interval=0.05,
            stall_seconds=0,
            stdin_text="prompt",
        )

    assert captured["stdin_thread"] is None
    assert captured["stdout_thread"].is_alive() is False
    assert captured["stderr_thread"].is_alive() is False
    assert captured["process"].poll() is not None
    assert spawned and spawned[0].poll() is not None


class _StartFailingThread:
    """Thread factory whose second ``start()`` fails, as on thread exhaustion."""

    starts = 0
    created: list["_StartFailingThread"] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._real = threading.Thread(*args, **kwargs)
        self.name = self._real.name
        type(self).created.append(self)

    def start(self) -> None:
        type(self).starts += 1
        if type(self).starts == 2:
            raise RuntimeError("can't start new thread")
        self._real.start()

    def join(self, timeout: float | None = None) -> None:
        self._real.join(timeout)

    def is_alive(self) -> bool:
        return self._real.is_alive()


def test_partial_drain_start_failure_stops_child_and_joins_started_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure starting the second drain must not strand the child or a thread."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    state = _RunnerState(last_stream_activity=time.monotonic())
    _StartFailingThread.starts = 0
    _StartFailingThread.created = []
    # Patch the module's threading handle, not the real ``threading`` module, so
    # the rest of the process keeps spawning real threads.
    monkeypatch.setattr(
        attempts_mod,
        "threading",
        SimpleNamespace(Thread=_StartFailingThread),
    )

    try:
        with pytest.raises(RuntimeError, match="can't start new thread"):
            attempts_mod._start_stream_threads(process, state)

        # Asserted *before* any test-side cleanup: the production code itself
        # must have stopped the child and waited for the drain it started.
        assert process.poll() is not None
        assert _StartFailingThread.created[0].is_alive() is False
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_finalize_tolerates_threads_that_never_started() -> None:
    """Cleanup between start points must accept unstarted (``None``) threads."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    attempts_mod._finalize_runner_process(process, None, None, None)

    assert process.poll() is not None
