"""Interrupt handling and runner process-group lifetime for review batches.

Two defects are pinned here.

1. ``execute_batches`` used to run its workers on a ``ThreadPoolExecutor``
   inside a ``with`` block, so a ``KeyboardInterrupt`` unwound through
   ``shutdown(wait=True)``: the user waited for every in-flight batch, up to
   ``batch_timeout_seconds`` (2 h by default).
2. ``_terminate_process`` signalled only the direct child.  A runner CLI that
   spawned helpers of its own left them running -- holding pipes and burning
   tokens -- after the review was cancelled.
"""

from __future__ import annotations

import os
import signal
import subprocess  # nosec
import sys
import threading
import time
from pathlib import Path

import pytest

import amussis.app.commands.review.runner_parallel as runner_parallel_mod
import amussis.app.commands.review.runner_process_impl.io as runner_io
from amussis.app.commands.review.runner_parallel import (
    BatchExecutionOptions,
    execute_batches,
)
from amussis.app.commands.review.runner_process_impl.attempts import (
    resolve_retry_config,
    run_batch_attempt,
)
from amussis.app.commands.review.runner_process_impl.types import (
    CodexBatchRunnerDeps,
)

#: Repository root, so the child interpreter imports this checkout.
REPO_ROOT = Path(__file__).resolve().parents[3]

#: Runs a batch on the real pool and blocks until released.  ``batch_timeout``
#: is not involved: the block stands in for a runner that would run to it.
_INTERRUPTED_CHILD = """
import threading
import time

from amussis.app.commands.review.runner_parallel import (
    BatchExecutionOptions,
    execute_batches,
)

release = threading.Event()


def blocking_batch():
    print("BATCH RUNNING", flush=True)
    release.wait(60)
    return 0


started_at = time.monotonic()
try:
    execute_batches(
        tasks={0: blocking_batch},
        options=BatchExecutionOptions(
            run_parallel=True,
            max_parallel_workers=1,
            heartbeat_seconds=0.05,
        ),
    )
except KeyboardInterrupt:
    print(f"INTERRUPTED {time.monotonic() - started_at:.2f}", flush=True)
    raise SystemExit(130) from None
print("BATCH COMPLETED", flush=True)
"""

#: A stand-in for an LLM CLI wrapper: it spawns a helper and waits forever.
_WRAPPER_CHILD = """
import subprocess
import sys
import time

grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
print(grandchild.pid, flush=True)
time.sleep(300)
"""


def _process_is_gone(pid: int) -> bool:
    """True when *pid* is neither running nor an unreaped zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1]
    except (OSError, IndexError):
        # No /proc (macOS): a reparented zombie is reaped by init, so a
        # successful signal probe is good enough there.
        return False
    return bool(fields.split()) and fields.split()[0] == "Z"


def _wait_for_exit(pid: int, *, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _process_is_gone(pid):
            return True
        time.sleep(0.05)
    return _process_is_gone(pid)


def _read_line(process: subprocess.Popen[str], *, timeout: float) -> str:
    """Read one stdout line from *process*, failing loudly on a timeout."""
    import select

    ready, _, _ = select.select([process.stdout], [], [], timeout)
    assert ready, "child produced no output"
    line = process.stdout.readline() if process.stdout is not None else ""
    assert line, "child closed stdout"
    return line.strip()


def _interrupt_from_heartbeat(predicate) -> None:
    """Build a progress callback that raises where Ctrl-C does.

    Heartbeats are emitted by the thread that called ``execute_batches``, so
    raising from one delivers ``KeyboardInterrupt`` in the main thread while
    the completion loop is waiting and a worker is still running -- the same
    unwind path as a real SIGINT, without depending on signal timing.
    """

    def _progress(event) -> None:
        if getattr(event, "event", "") == "heartbeat" and predicate():
            raise KeyboardInterrupt

    return _progress


def test_interrupted_parallel_run_returns_before_the_batch_timeout() -> None:
    """An interrupt must not wait for the batch it interrupts."""
    release = threading.Event()
    worker_started = threading.Event()

    def blocking_batch() -> int:
        worker_started.set()
        release.wait(30)
        return 0

    started_at = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            execute_batches(
                tasks={0: blocking_batch},
                options=BatchExecutionOptions(
                    run_parallel=True,
                    max_parallel_workers=1,
                    heartbeat_seconds=0.05,
                ),
                progress_fn=_interrupt_from_heartbeat(worker_started.is_set),
            )
        elapsed = time.monotonic() - started_at
    finally:
        release.set()

    assert worker_started.is_set()
    # Pre-fix this was the whole blocked batch (30 s here, 2 h with the
    # default batch timeout).  The bound is the interrupt grace period plus
    # generous slack for a loaded machine.
    assert elapsed < 5.0, f"interrupt took {elapsed:.2f}s"


def test_interrupted_parallel_run_cancels_queued_batches(monkeypatch) -> None:
    """A batch still queued when Ctrl-C arrives must never start."""
    release = threading.Event()
    worker_started = threading.Event()
    queued_ran: list[int] = []
    submitted: list = []

    def blocking_batch() -> int:
        worker_started.set()
        release.wait(30)
        return 0

    def queued_batch() -> int:
        queued_ran.append(1)
        return 0

    original_submit = runner_parallel_mod._DaemonBatchPool.submit

    def _recording_submit(self, fn, /, **kwargs):
        future = original_submit(self, fn, **kwargs)
        submitted.append(future)
        return future

    monkeypatch.setattr(
        runner_parallel_mod._DaemonBatchPool, "submit", _recording_submit
    )

    started_at = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            execute_batches(
                tasks={0: blocking_batch, 1: queued_batch},
                options=BatchExecutionOptions(
                    run_parallel=True,
                    max_parallel_workers=1,
                    heartbeat_seconds=0.05,
                ),
                progress_fn=_interrupt_from_heartbeat(worker_started.is_set),
            )
        elapsed = time.monotonic() - started_at
    finally:
        # Free the blocked worker *after* the interrupt returned, so it has the
        # opportunity to pick up the queued batch if cancellation failed.
        release.set()

    assert len(submitted) == 2
    queued_future = submitted[1]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not queued_future.done():
        time.sleep(0.01)
    assert queued_future.cancelled(), "queued batch was not cancelled"
    assert queued_ran == []
    assert elapsed < 5.0, f"interrupt took {elapsed:.2f}s"


def _spawn_registered_runner(tmp_path: Path) -> tuple[subprocess.Popen[str], int]:
    """Spawn a wrapper + grandchild the way a real runner is spawned."""
    wrapper = tmp_path / "runner_wrapper.py"
    wrapper.write_text(_WRAPPER_CHILD, encoding="utf-8")
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter, script in tmp_path
        [sys.executable, "-B", str(wrapper)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        **runner_io.runner_spawn_kwargs(),
    )
    runner_io._register_runner_process(process)
    grandchild_pid = int(_read_line(process, timeout=60))
    return process, grandchild_pid


def _kill_quietly(*pids: int) -> None:
    for pid in pids:
        if not pid:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, AttributeError):
            continue


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_interrupt_terminates_the_live_runners_of_a_parallel_batch(
    tmp_path: Path,
) -> None:
    """Ctrl-C must stop the runner that is already running, not just queue.

    The task stands in for a real batch: it spawns a wrapper that has a helper
    of its own, registers it exactly like ``_start_runner_process`` does, and
    then blocks in the monitor.  Pre-fix the interrupt left both running.
    """
    worker_started = threading.Event()
    spawned: list[tuple[subprocess.Popen[str], int]] = []

    def running_batch() -> int:
        process, grandchild_pid = _spawn_registered_runner(tmp_path)
        spawned.append((process, grandchild_pid))
        worker_started.set()
        process.wait(60)
        return 0

    started_at = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        execute_batches(
            tasks={0: running_batch},
            options=BatchExecutionOptions(
                run_parallel=True,
                max_parallel_workers=1,
                heartbeat_seconds=0.05,
            ),
            progress_fn=_interrupt_from_heartbeat(worker_started.is_set),
        )
    elapsed = time.monotonic() - started_at

    assert spawned, "the batch never started its runner"
    process, grandchild_pid = spawned[0]
    try:
        assert _wait_for_exit(grandchild_pid, timeout=10.0), (
            f"grandchild {grandchild_pid} survived the interrupt"
        )
        assert process.poll() is not None
        assert elapsed < 10.0, f"interrupt took {elapsed:.2f}s"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process.stdout is not None:
            process.stdout.close()
        _kill_quietly(grandchild_pid)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_interrupt_terminates_the_live_runner_of_a_serial_batch(
    tmp_path: Path,
) -> None:
    """The serial loop runs on the caller's thread; its runner must also stop.

    In a serial run there is no worker thread to cancel: the signal arrives
    inside the running batch itself, which is why the batch raises
    ``KeyboardInterrupt`` from the point where the runner is live and waiting.
    """
    spawned: list[tuple[subprocess.Popen[str], int]] = []

    def running_batch() -> int:
        process, grandchild_pid = _spawn_registered_runner(tmp_path)
        spawned.append((process, grandchild_pid))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute_batches(
            tasks={0: running_batch},
            options=BatchExecutionOptions(run_parallel=False),
        )

    assert spawned, "the batch never started its runner"
    process, grandchild_pid = spawned[0]
    try:
        assert _wait_for_exit(grandchild_pid, timeout=10.0), (
            f"grandchild {grandchild_pid} survived the interrupt"
        )
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process.stdout is not None:
            process.stdout.close()
        _kill_quietly(grandchild_pid)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_runner_registry_is_lock_safe_under_concurrent_batches(tmp_path: Path) -> None:
    """Parallel batches register from several threads; the sweep must not race.

    ``_execute_parallel`` runs up to ``max_parallel_batches`` batches at once
    (default 3), so the registry is written by several worker threads and read
    by the interrupt path.  This drives both concurrently and asserts the
    registry ends empty and every runner is gone.
    """
    processes = [
        _spawn_registered_runner(tmp_path) for _ in range(3)
    ]
    # A separate process for the churn threads: they register and unregister it
    # concurrently with the sweep, and it must never be one of the runners the
    # sweep is asserted to have terminated (its slot is legitimately empty at
    # the instant the sweep snapshots the registry).
    churn = subprocess.Popen(  # noqa: S603 - fixed interpreter
        [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with runner_io._ACTIVE_RUNNER_PROCESSES_LOCK:
            assert len(runner_io._ACTIVE_RUNNER_PROCESSES) >= 3

        errors: list[BaseException] = []

        def _register_more() -> None:
            try:
                for _ in range(200):
                    runner_io._register_runner_process(churn)
                    runner_io._unregister_runner_process(churn)
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        sweepers = [threading.Thread(target=_register_more) for _ in range(4)]
        for thread in sweepers:
            thread.start()
        terminated = runner_io.terminate_active_runner_processes()
        for thread in sweepers:
            thread.join(timeout=10)
        assert terminated >= 3
        assert errors == []
        with runner_io._ACTIVE_RUNNER_PROCESSES_LOCK:
            assert runner_io._ACTIVE_RUNNER_PROCESSES == {}
        for process, grandchild_pid in processes:
            assert process.poll() is not None
            assert _wait_for_exit(grandchild_pid, timeout=10.0)
    finally:
        if churn.poll() is None:
            churn.kill()
            churn.wait(timeout=10)
        with runner_io._ACTIVE_RUNNER_PROCESSES_LOCK:
            runner_io._ACTIVE_RUNNER_PROCESSES.clear()
        for process, grandchild_pid in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            if process.stdout is not None:
                process.stdout.close()
            _kill_quietly(grandchild_pid)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_sigint_returns_promptly_while_a_batch_worker_runs() -> None:
    """A real SIGINT gives the terminal back without waiting for the batch."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])]
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter, script is a constant
        [sys.executable, "-B", "-c", _INTERRUPTED_CHILD],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert _read_line(process, timeout=120) == "BATCH RUNNING"
        signalled_at = time.monotonic()
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail(
                "SIGINT did not return control: the child was still waiting for "
                "its batch after 20 s"
            )
        elapsed = time.monotonic() - signalled_at
        stderr = process.stderr.read() if process.stderr is not None else ""
        assert process.returncode == 130, stderr
        assert elapsed < 10.0, f"interrupt took {elapsed:.2f}s"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process.stderr is not None:
            process.stderr.close()
        if process.stdout is not None:
            process.stdout.close()


def test_terminate_process_never_signals_a_shared_process_group() -> None:
    """A child that did not get its own group must be signalled directly.

    ``killpg`` on such a child would reach the shell job (this test process),
    so the group path must be refused rather than attempted.
    """
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter
        [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert runner_io._runner_process_group(process) is None
        runner_io._terminate_process(process)
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_runner_timeout_kills_the_wrappers_grandchild_end_to_end(tmp_path: Path) -> None:
    """The production spawn path must put the runner in its own group.

    This drives ``run_batch_attempt`` -- the real ``Popen`` call site, not a
    test-owned one -- with a wrapper that spawns a helper and never exits.  A
    timeout terminates the runner; the helper must go with it.
    """
    wrapper = tmp_path / "runner_wrapper.py"
    wrapper.write_text(_WRAPPER_CHILD, encoding="utf-8")
    output_file = tmp_path / "batch-1.raw.txt"
    log_file = tmp_path / "batch-1.log"
    deps = CodexBatchRunnerDeps(
        timeout_seconds=2,
        subprocess_run=subprocess.run,
        timeout_error=subprocess.TimeoutExpired,
        safe_write_text_fn=lambda path, text: Path(path).write_text(
            text, encoding="utf-8"
        ),
        use_popen_runner=True,
        subprocess_popen=subprocess.Popen,
        live_log_interval_seconds=0.2,
        stall_after_output_seconds=0,
        sleep_fn=time.sleep,
    )
    config = resolve_retry_config(deps)
    grandchild_pid = 0
    try:
        _header, result = run_batch_attempt(
            cmd=[sys.executable, "-B", str(wrapper)],
            deps=deps,
            output_file=output_file,
            log_file=log_file,
            log_sections=["header"],
            attempt=1,
            max_attempts=config.max_attempts,
            use_popen=config.use_popen,
            live_log_interval=config.live_log_interval,
            stall_seconds=config.stall_seconds,
        )
        assert result.timed_out is True
        grandchild_pid = int(result.stdout_text.strip().splitlines()[0])
        assert _wait_for_exit(grandchild_pid, timeout=10.0), (
            f"grandchild {grandchild_pid} survived the runner timeout; "
            "the runner was not started in its own process group"
        )
    finally:
        if grandchild_pid:
            try:
                os.kill(grandchild_pid, signal.SIGKILL)
            except (OSError, AttributeError):
                pass


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process groups")
def test_terminate_process_kills_grandchild_in_runner_group(tmp_path: Path) -> None:
    """Terminating a runner must take the helper it spawned with it."""
    wrapper = tmp_path / "runner_wrapper.py"
    wrapper.write_text(_WRAPPER_CHILD, encoding="utf-8")
    process = subprocess.Popen(  # noqa: S603 - fixed interpreter, script in tmp_path
        [sys.executable, "-B", str(wrapper)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        **runner_io.runner_spawn_kwargs(),
    )
    grandchild_pid = 0
    try:
        grandchild_pid = int(_read_line(process, timeout=60))
        assert not _process_is_gone(grandchild_pid), "grandchild never started"
        assert runner_io._runner_process_group(process) == process.pid

        runner_io._terminate_process(process)

        assert process.poll() is not None
        assert _wait_for_exit(grandchild_pid, timeout=10.0), (
            f"grandchild {grandchild_pid} survived runner termination"
        )
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if process.stdout is not None:
            process.stdout.close()
        if grandchild_pid:
            try:
                os.kill(grandchild_pid, signal.SIGKILL)
            except (OSError, AttributeError):
                pass
