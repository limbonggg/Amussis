"""Process cancellation primitives and bounded-runner cancellation."""

from __future__ import annotations

import contextvars
import subprocess  # nosec B404
import sys
import threading
from pathlib import Path

import pytest

from amussis.base.process_cancel import (
    ProcessCancelError,
    ProcessCancelToken,
    current_process_cancel_token,
    process_cancel_scope,
)
from amussis.base import process_runner


def test_token_cancel_notifies_registered_callbacks_once() -> None:
    token = ProcessCancelToken(name="test")
    calls: list[str] = []
    token.register(lambda: calls.append("first"))
    unregister = token.register(lambda: calls.append("second"))
    unregister()
    token.register(lambda: calls.append("third"))

    assert token.cancel() is True
    assert token.cancel() is False
    assert token.is_cancelled is True
    assert calls == ["first", "third"]


def test_register_after_cancel_invokes_immediately() -> None:
    token = ProcessCancelToken()
    token.cancel()
    called = threading.Event()
    token.register(called.set)
    assert called.wait(timeout=1)
    with pytest.raises(ProcessCancelError):
        token.raise_if_cancelled()


def test_callback_exception_does_not_block_other_callbacks() -> None:
    token = ProcessCancelToken()
    calls: list[str] = []

    def _boom() -> None:
        calls.append("boom")
        raise RuntimeError("callback failed")

    token.register(_boom)
    token.register(lambda: calls.append("after"))
    token.cancel()
    assert calls == ["boom", "after"]


@pytest.mark.parametrize("exc_type", [ValueError, TypeError])
def test_callback_unexpected_exception_does_not_block_fan_out(
    exc_type: type[Exception],
) -> None:
    token = ProcessCancelToken()
    calls: list[str] = []

    def _boom() -> None:
        calls.append("boom")
        raise exc_type("unexpected callback failure")

    token.register(_boom)
    token.register(lambda: calls.append("after"))
    assert token.cancel() is True
    assert calls == ["boom", "after"]


def test_cancel_child_poll_type_error_is_contained_and_fan_out_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = ProcessCancelToken()
    cancel_event = threading.Event()
    proc = type(
        "_BadPoll",
        (),
        {"pid": 1, "poll": lambda self: (_ for _ in ()).throw(TypeError("bad poll"))},
    )()
    terminated: list[object] = []
    monkeypatch.setattr(
        process_runner,
        "terminate_process_tree",
        lambda p, scan_root=None: terminated.append((p, scan_root)),
    )
    fan_out: list[str] = []
    token.register(lambda: fan_out.append("after"))

    process_runner._register_cancel(token, cancel_event, proc, "/scan-root")
    assert token.cancel() is True
    assert cancel_event.is_set() is True
    assert fan_out == ["after"]
    assert terminated == []


def test_child_token_inherits_parent_cancel_and_close_detaches() -> None:
    parent = ProcessCancelToken()
    child = ProcessCancelToken(parent=parent)
    detached = ProcessCancelToken(parent=parent)
    detached.close()
    calls: list[str] = []
    child.register(lambda: calls.append("child"))

    parent.cancel()
    assert child.is_cancelled is True
    assert detached.is_cancelled is False
    assert calls == ["child"]


def test_cancel_scope_binds_ambient_token_and_restores_context() -> None:
    token = ProcessCancelToken(name="scoped")
    assert current_process_cancel_token() is None
    with process_cancel_scope(token):
        assert current_process_cancel_token() is token
        with process_cancel_scope(None):
            assert current_process_cancel_token() is None
        assert current_process_cancel_token() is token
    assert current_process_cancel_token() is None


def test_cancel_scope_does_not_mutate_outer_or_copied_contexts() -> None:
    token = ProcessCancelToken()
    before_scope = contextvars.copy_context()
    with process_cancel_scope(token):
        inside = contextvars.copy_context()
    assert current_process_cancel_token() is None
    assert before_scope.run(current_process_cancel_token) is None
    assert inside.run(current_process_cancel_token) is token


def test_run_bounded_rejects_pre_cancelled_token_without_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = ProcessCancelToken(name="pre-cancelled")
    token.cancel()
    spawned: list[object] = []

    def _popen(*args: object, **kwargs: object) -> object:
        spawned.append(args)
        raise AssertionError("must not spawn after cancellation")

    monkeypatch.setattr(process_runner.subprocess, "Popen", _popen)
    with process_cancel_scope(token), pytest.raises(ProcessCancelError):
        process_runner.run_bounded(["tool"])
    assert spawned == []


def test_run_bounded_cancels_running_child_and_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = ProcessCancelToken(name="running")
    spawned = threading.Event()
    real_popen = subprocess.Popen

    def _popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)
        spawned.set()
        return proc

    monkeypatch.setattr(process_runner.subprocess, "Popen", _popen)
    outcome: list[BaseException] = []

    def _run() -> None:
        with process_cancel_scope(token):
            try:
                process_runner.run_bounded(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    timeout=30,
                    scan_root=tmp_path,
                )
            except BaseException as exc:  # noqa: BLE001 - captured for assertion
                outcome.append(exc)

    worker = threading.Thread(target=_run, name="cancel-test-worker")
    worker.start()
    try:
        assert spawned.wait(timeout=5)
        token.cancel()
        worker.join(timeout=10)
        assert not worker.is_alive(), "cancelled run_bounded did not exit"
    finally:
        token.cancel()
        worker.join(timeout=1)
    assert len(outcome) == 1
    assert isinstance(outcome[0], ProcessCancelError)
