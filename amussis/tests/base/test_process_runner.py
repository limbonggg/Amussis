"""Bounded runner: interrupt cleanup terminates the tree, timeout unchanged."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from amussis.base import process_runner as runner_mod
from amussis.base.process_runner import run_bounded
from amussis.base.runtime_state import RuntimeContext, runtime_scope

_FAKE_KILL_RETURN = -9


class _EofStream:
    """Pipe double already at EOF, so drain threads finish immediately."""

    def read1(self, _size: int = 65536) -> bytes:
        return b""

    def read(self, _size: int = 65536) -> bytes:
        return b""

    def close(self) -> None:
        pass

    def write(self, _data: bytes) -> None:
        pass

    def flush(self) -> None:
        pass


class _InterruptingWaitPopen:
    """Popen double whose first wait raises KeyboardInterrupt (drain mode)."""

    pid = 424242

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.stdout: object = _EofStream()
        self.stderr: object = _EofStream()
        self.stdin: object = None
        self.returncode: int | None = None
        self._wait_calls = 0

    def wait(self, timeout: float | None = None) -> int:
        self._wait_calls += 1
        if self._wait_calls == 1:
            raise KeyboardInterrupt
        self.returncode = 0
        return 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        return ("", "")

    def kill(self) -> None:
        self.returncode = _FAKE_KILL_RETURN


class _QuietPopen:
    """Popen double with EOF pipes whose wait succeeds immediately."""

    pid = 424245

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.stdout: object = _EofStream()
        self.stderr: object = _EofStream()
        self.stdin: object = None
        self.returncode: int | None = None

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        return ("", "")

    def kill(self) -> None:
        self.returncode = _FAKE_KILL_RETURN


class _InterruptingCommunicatePopen:
    """Popen double without pipes whose communicate raises KeyboardInterrupt."""

    pid = 424243
    stdout: object = None
    stderr: object = None
    stdin: object = None

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.returncode: int | None = None

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        raise KeyboardInterrupt

    def kill(self) -> None:
        self.returncode = _FAKE_KILL_RETURN


class _TimingOutCommunicatePopen:
    """Popen double that times out once, then yields partial output."""

    pid = 424244
    stdout: object = None
    stderr: object = None
    stdin: object = None

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.returncode: int | None = _FAKE_KILL_RETURN
        self._communicate_calls = 0

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        self._communicate_calls += 1
        if self._communicate_calls == 1:
            raise subprocess.TimeoutExpired(["tool"], timeout or 0)
        return ("partial", "")

    def kill(self) -> None:
        pass


def test_keyboard_interrupt_during_wait_terminates_tree_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminated: list[object] = []
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: terminated.append(scan_root),
    )
    joined: list[list[threading.Thread]] = []
    real_join = runner_mod._join_drains

    def _spy_join(
        streams: list[object], threads: list[threading.Thread]
    ) -> list[bool]:
        joined.append(list(threads))
        return real_join(streams, threads)  # type: ignore[arg-type]

    monkeypatch.setattr(runner_mod, "_join_drains", _spy_join)
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _InterruptingWaitPopen)

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")

    assert terminated == ["/scan-root"]
    assert joined and joined[0]
    assert not any(thread.is_alive() for thread in joined[0])


def test_keyboard_interrupt_during_communicate_terminates_tree_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminated: list[object] = []
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: terminated.append(scan_root),
    )
    monkeypatch.setattr(
        runner_mod.subprocess, "Popen", _InterruptingCommunicatePopen
    )

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")

    assert terminated == ["/scan-root"]


def test_interrupt_during_drain_thread_start_reraises_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIGINT during drain Thread.start must not become a join RuntimeError."""
    terminated: list[object] = []
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: terminated.append(scan_root),
    )
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _QuietPopen)
    real_start = threading.Thread.start

    def _flaky_start(self: threading.Thread) -> None:
        if getattr(self, "_target", None) is runner_mod._drain_stream:
            raise KeyboardInterrupt
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", _flaky_start)

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")

    assert terminated == ["/scan-root"]


def test_join_helpers_skip_never_started_threads() -> None:
    """Unstarted threads have nothing to join (start interrupted)."""
    drain = threading.Thread(target=lambda: None)
    writer = threading.Thread(target=lambda: None)
    assert runner_mod._join_drains([], [drain]) == [True]
    assert runner_mod._join_writer(writer, _EofStream()) is None
    assert drain.ident is None
    assert writer.ident is None


class _TrackedStream(_EofStream):
    def __init__(self, name: str, closed: list[str]) -> None:
        self.name = name
        self.closed = closed

    def close(self) -> None:
        if self.name not in self.closed:
            self.closed.append(self.name)


class _PartialStartPopen:
    """Popen double: stdin writer starts, then drain-thread start fails."""

    pid = 424250

    def __init__(self, closed: list[str]) -> None:
        self.stdout = _TrackedStream("stdout", closed)
        self.stderr = _TrackedStream("stderr", closed)
        self.stdin = _TrackedStream("stdin", closed)
        self.returncode: int | None = None

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.returncode = _FAKE_KILL_RETURN


def test_partial_io_start_failure_closes_streams_and_joins_started_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure after the stdin writer starts must still clean it up."""
    closed: list[str] = []
    cleaned: list[tuple[object, ...]] = []
    joined: list[tuple[threading.Thread, object]] = []
    popen = _PartialStartPopen(closed)
    real_cleanup = runner_mod._cleanup_after_interrupt
    real_join_writer = runner_mod._join_writer

    def _spy_cleanup(*args: object) -> None:
        cleaned.append(args)
        real_cleanup(*args)  # type: ignore[arg-type]

    def _spy_join_writer(writer: threading.Thread, stream: object) -> None:
        joined.append((writer, stream))
        real_join_writer(writer, stream)

    monkeypatch.setattr(runner_mod, "_cleanup_after_interrupt", _spy_cleanup)
    monkeypatch.setattr(runner_mod, "_join_writer", _spy_join_writer)
    monkeypatch.setattr(runner_mod, "terminate_process_tree", lambda proc, scan_root=None: None)
    monkeypatch.setattr(
        runner_mod.subprocess,
        "Popen",
        lambda *_args, **_kwargs: popen,
    )
    real_start = threading.Thread.start

    def _flaky_start(self: threading.Thread) -> None:
        if getattr(self, "_target", None) is runner_mod._drain_stream:
            raise KeyboardInterrupt
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", _flaky_start)

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], input=b"payload", scan_root="/scan-root")

    assert cleaned
    writer = cleaned[0][-1]
    assert writer is not None
    assert joined == [(writer, popen.stdin)]
    assert not writer.is_alive()
    assert "stdin" in closed
    assert "stdout" in closed
    assert "stderr" in closed


def test_timeout_still_terminates_once_with_partial_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminated: list[object] = []
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: terminated.append(scan_root),
    )
    monkeypatch.setattr(
        runner_mod.subprocess, "Popen", _TimingOutCommunicatePopen
    )

    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        run_bounded(["tool"], timeout=5, scan_root="/scan-root")

    assert terminated == ["/scan-root"]
    assert excinfo.value.output == "partial"


def _pid_dead(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            time.sleep(0.05)
            continue
        try:
            if stat.rsplit(")", 1)[-1].split()[0] == "Z":
                return True
        except IndexError:
            pass
        time.sleep(0.05)
    return False


def test_pid_dead_treats_missing_procfs_as_unknown(monkeypatch) -> None:
    calls: list[int] = []

    def _kill(pid: int, _sig: int) -> None:
        calls.append(pid)
        if len(calls) >= 3:
            raise ProcessLookupError

    def _missing(self: Path, *_args: object, **_kwargs: object) -> str:
        raise FileNotFoundError("no procfs")

    monkeypatch.setattr(os, "kill", _kill)
    monkeypatch.setattr(Path, "read_text", _missing)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)

    assert _pid_dead(123456) is True
    assert len(calls) == 3


_DETACHED_DESCENDANT_SCRIPT = (
    "import subprocess, sys, time\n"
    "descendant = subprocess.Popen(\n"
    "    [sys.executable, '-P', '-c', 'import time; time.sleep(3.5)'],\n"
    "    start_new_session=True,\n"
    "    stderr=subprocess.DEVNULL,\n"
    ")\n"
    "with open(sys.argv[1], 'w') as fh:\n"
    "    fh.write(str(descendant.pid))\n"
    "print('started', flush=True)\n"
    "if sys.argv[2] == 'wait':\n"
    "    time.sleep(10)\n"
)


def _kill_detached_descendant(pid_file: Path) -> None:
    try:
        pid = int(pid_file.read_text())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass



@pytest.mark.skipif(
    os.name == "nt", reason="POSIX process-group kill for detached descendant"
)
def test_timeout_with_detached_descendant_holding_stdout_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_mod, "_DRAIN_GRACE_SECONDS", 0.05)
    pid_file = tmp_path / "descendant.pid"
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            run_bounded(
                [
                    sys.executable,
                    "-P",
                    "-c",
                    _DETACHED_DESCENDANT_SCRIPT,
                    str(pid_file),
                    "wait",
                ],
                timeout=0.2,
                scan_root=tmp_path,
            )
    finally:
        _kill_detached_descendant(pid_file)

    assert time.monotonic() - started < 1.0
    assert excinfo.value.timeout == 0.2
    assert excinfo.value.output == "started\n"
    assert excinfo.value.output_truncated is True
    assert excinfo.value.stderr_truncated is False


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX process-group kill for detached descendant"
)
def test_immediate_exit_with_detached_descendant_holding_stdout_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_mod, "_DRAIN_GRACE_SECONDS", 0.05)
    pid_file = tmp_path / "descendant.pid"
    started = time.monotonic()
    try:
        result = run_bounded(
            [
                sys.executable,
                "-P",
                "-c",
                _DETACHED_DESCENDANT_SCRIPT,
                str(pid_file),
                "exit",
            ],
            timeout=0.2,
            scan_root=tmp_path,
        )
    finally:
        _kill_detached_descendant(pid_file)

    assert time.monotonic() - started < 1.0
    assert result.returncode == 0
    assert result.stdout == "started\n"
    assert result.output_truncated is True
    assert result.truncated is True
    assert result.stderr_truncated is False


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX process-group kill for detached descendant"
)
def test_deadline_with_detached_descendant_holding_stdout_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_mod, "_DRAIN_GRACE_SECONDS", 0.05)
    pid_file = tmp_path / "descendant.pid"
    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() + 0.3,
    )
    started = time.monotonic()
    try:
        with runtime_scope(runtime):
            with pytest.raises(subprocess.TimeoutExpired) as excinfo:
                run_bounded(
                    [
                        sys.executable,
                        "-P",
                        "-c",
                        _DETACHED_DESCENDANT_SCRIPT,
                        str(pid_file),
                        "wait",
                    ],
                    timeout=30,
                    scan_root=tmp_path,
                )
    finally:
        _kill_detached_descendant(pid_file)

    assert time.monotonic() - started < 1.0
    assert excinfo.value.timeout is not None
    assert excinfo.value.timeout <= 0.3
    assert excinfo.value.output == "started\n"
    assert excinfo.value.output_truncated is True
    assert excinfo.value.stderr_truncated is False


def test_sigint_terminates_child_and_grandchild(tmp_path: Path) -> None:
    """Real SIGINT during a wait kills the own-session child and grandchild."""
    if os.name == "nt":
        pytest.skip(
            "POSIX process-group SIGINT delivery only; Windows interrupt "
            "cleanup is covered by the fake-process tests"
        )
    child_pid_file = tmp_path / "child.pid"
    grandchild_pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-P', '-c', "
        "'import time; time.sleep(60)'])\n"
        "with open(sys.argv[1], 'w') as fh: fh.write(str(gc.pid))\n"
        "with open(sys.argv[2], 'w') as fh: fh.write(str(__import__('os').getpid()))\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )

    def _send_sigint_when_ready() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if child_pid_file.exists() and grandchild_pid_file.exists():
                time.sleep(0.2)
                os.kill(os.getpid(), signal.SIGINT)
                return
            time.sleep(0.05)

    timer = threading.Thread(target=_send_sigint_when_ready, daemon=True)
    timer.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            run_bounded(
                [
                    sys.executable,
                    "-P",
                    "-c",
                    script,
                    str(grandchild_pid_file),
                    str(child_pid_file),
                ],
                timeout=30,
                scan_root=tmp_path,
            )
    finally:
        timer.join(timeout=5)

    def _read_pid(pid_file: Path) -> int | None:
        try:
            return int(pid_file.read_text())
        except (OSError, ValueError):
            return None

    child_pid = _read_pid(child_pid_file)
    grandchild_pid = _read_pid(grandchild_pid_file)
    child_dead = child_pid is not None and _pid_dead(child_pid)
    grandchild_dead = grandchild_pid is not None and _pid_dead(grandchild_pid)
    # Cleanup only after the dead checks: the grandchild shares the
    # child's session group (pgid == child pid), so group-kill the
    # child and direct-kill both; a survivor fails below, unmasked.
    if child_pid is not None:
        try:
            os.killpg(child_pid, signal.SIGKILL)
        except OSError:
            pass
    for pid in (child_pid, grandchild_pid):
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    assert child_dead
    assert grandchild_dead


def test_cleanup_failure_does_not_mask_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raising tree-kill during interrupt cleanup must not replace
    the original ``KeyboardInterrupt`` with the cleanup error."""

    def _boom(proc: object, scan_root: object = None) -> None:
        raise RuntimeError("cleanup boom")

    monkeypatch.setattr(runner_mod, "terminate_process_tree", _boom)
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _InterruptingWaitPopen)

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")


class _WindowInterruptPopen:
    """Popen double whose ``stdout`` read interrupts (the Popen-to-try window)."""

    pid = 424246

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.stderr: object = _EofStream()
        self.stdin: object = None
        self.returncode: int | None = None

    @property
    def stdout(self) -> object:
        raise KeyboardInterrupt

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = _FAKE_KILL_RETURN


def test_interrupt_right_after_popen_terminates_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIGINT landing between ``Popen`` returning and the wait setup
    must still terminate the tree (the window is inside the guard)."""
    terminated: list[object] = []
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: terminated.append(scan_root),
    )
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _WindowInterruptPopen)

    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")

    assert terminated == ["/scan-root"]


def test_missing_executable_raises_file_not_found_not_cleanup_error() -> None:
    """Spawn failure surfaces as-is; cleanup over a never-created
    process must not mask it with an ``AttributeError`` on ``None``."""
    with pytest.raises(FileNotFoundError):
        run_bounded(["/nonexistent/amussis-missing-tool-xyz"], timeout=5)


@pytest.mark.skipif(
    os.name == "nt", reason="SIGTERM handler is POSIX-only by design"
)
def test_sigterm_handler_restored_after_success_and_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The previous ``SIGTERM`` handler is restored on every exit path."""
    previous = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(
        runner_mod,
        "terminate_process_tree",
        lambda proc, scan_root=None: None,
    )
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _QuietPopen)
    run_bounded(["tool"], scan_root="/scan-root")
    assert signal.getsignal(signal.SIGTERM) == previous

    monkeypatch.setattr(runner_mod.subprocess, "Popen", _InterruptingWaitPopen)
    with pytest.raises(KeyboardInterrupt):
        run_bounded(["tool"], scan_root="/scan-root")
    assert signal.getsignal(signal.SIGTERM) == previous


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX SIGTERM delivery to the waiting parent only"
)
def test_sigterm_terminates_child_and_grandchild(tmp_path: Path) -> None:
    """Real SIGTERM during a wait kills the own-session child+grandchild
    and exits ``128 + SIGTERM`` through the interrupt cleanup path."""
    child_pid_file = tmp_path / "child.pid"
    grandchild_pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-P', '-c', "
        "'import time; time.sleep(60)'])\n"
        "with open(sys.argv[1], 'w') as fh: fh.write(str(gc.pid))\n"
        "with open(sys.argv[2], 'w') as fh: fh.write(str(__import__('os').getpid()))\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )

    def _send_sigterm_when_ready() -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if child_pid_file.exists() and grandchild_pid_file.exists():
                time.sleep(0.2)
                os.kill(os.getpid(), signal.SIGTERM)
                return
            time.sleep(0.05)

    timer = threading.Thread(target=_send_sigterm_when_ready, daemon=True)
    timer.start()
    try:
        with pytest.raises(SystemExit) as excinfo:
            run_bounded(
                [
                    sys.executable,
                    "-P",
                    "-c",
                    script,
                    str(grandchild_pid_file),
                    str(child_pid_file),
                ],
                timeout=30,
                scan_root=tmp_path,
            )
    finally:
        timer.join(timeout=5)

    assert excinfo.value.code == 143

    def _read_pid(pid_file: Path) -> int | None:
        try:
            return int(pid_file.read_text())
        except (OSError, ValueError):
            return None

    child_pid = _read_pid(child_pid_file)
    grandchild_pid = _read_pid(grandchild_pid_file)
    child_dead = child_pid is not None and _pid_dead(child_pid)
    grandchild_dead = grandchild_pid is not None and _pid_dead(grandchild_pid)
    sigkill = getattr(signal, "SIGKILL", 9)
    if child_pid is not None:
        try:
            os.killpg(child_pid, sigkill)
        except OSError:
            pass
    for pid in (child_pid, grandchild_pid):
        if pid is not None:
            try:
                os.kill(pid, sigkill)
            except OSError:
                pass
    assert child_dead
    assert grandchild_dead
