"""D1: the post-scan plan reconcile must hold the plan lock (scan).

The scan reaches ``reconcile_plan_post_scan`` holding the *state* lock, and it
loads plan.json, mutates it, and writes it back. Without the plan lock a
concurrent ``skip`` / ``exclude`` / ``mutate_plan`` interleaves between those
two calls and one of the two writes is silently dropped.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.plan_reconcile as reconcile_mod
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.engine._plan.persistence import plan_lock, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.tests.commands.scan.test_plan_reconcile import _make_state


def _runtime(tmp_path: Path) -> SimpleNamespace:
    """A scan runtime whose state/plan live in ``tmp_path``."""
    return SimpleNamespace(
        state=_make_state(),
        state_path=tmp_path / "state.json",
        config={},
    )


def test_reconcile_cannot_run_while_another_holder_has_the_plan_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reconcile must contend for the real lock, not race past it."""
    plan_path = tmp_path / "plan.json"
    save_plan(empty_plan(), plan_path)
    monkeypatch.setattr(reconcile_mod, "_PLAN_LOCK_TIMEOUT", 0.2)
    monkeypatch.setattr(
        "amussis.engine._state.progression.progression_path",
        lambda: tmp_path / "progression.jsonl",
    )

    with plan_lock(plan_path, timeout=5.0):
        with pytest.raises(CommandError, match="Could not acquire plan lock") as excinfo:
            reconcile_mod.reconcile_plan_post_scan(_runtime(tmp_path))
    assert excinfo.value.exit_code == EXIT_FAILURE

    # A failed acquisition must not strand the lock for the next invocation.
    with plan_lock(plan_path, timeout=1.0):
        pass


def test_the_plan_lock_wraps_the_whole_read_modify_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock -> load/mutate/save -> unlock, not load, save, and hope."""
    events: list[tuple[str, Path | None]] = []

    @contextlib.contextmanager
    def _fake_plan_lock(path=None, *, timeout=30.0):
        events.append(("lock_enter", path))
        try:
            yield
        finally:
            events.append(("lock_exit", path))

    def _fake_body(runtime, *, plan_path, persist_state) -> None:
        events.append(("body", plan_path))

    monkeypatch.setattr(reconcile_mod, "plan_lock", _fake_plan_lock)
    monkeypatch.setattr(reconcile_mod, "_reconcile_plan_post_scan_locked", _fake_body)

    reconcile_mod.reconcile_plan_post_scan(_runtime(tmp_path))

    expected_plan = tmp_path / "plan.json"
    assert events == [
        ("lock_enter", expected_plan),
        ("body", expected_plan),
        ("lock_exit", expected_plan),
    ]


def test_the_lock_path_follows_the_state_file(tmp_path: Path) -> None:
    """A scan of another tree must lock *that* tree's plan, not the default."""
    nested = tmp_path / "repo" / ".amussis"
    expected = nested / "plan.json"
    assert reconcile_mod._plan_path_for_runtime(_runtime(nested)) == expected
    assert reconcile_mod._plan_path_for_runtime(SimpleNamespace(state_path=None)) is None

# ---------------------------------------------------------------------------
# An unusable lock file is a CLI error, not a traceback
# ---------------------------------------------------------------------------

def test_an_unopenable_plan_lock_fails_the_reconcile_with_the_lock_path(
    tmp_path: Path,
) -> None:
    """``plan.lock`` left behind as a *directory* must not crash the reconcile.

    ``cli.main`` catches ``CommandError`` and nothing else, so the bare
    ``os.open`` ``OSError`` (``IsADirectoryError`` on POSIX, ``PermissionError``
    on Windows) escaped as a traceback and the plan was silently never
    reconciled.
    """
    plan_path = tmp_path / "plan.json"
    save_plan(empty_plan(), plan_path)
    lock_path = plan_path.with_suffix(".lock")
    lock_path.mkdir()

    with pytest.raises(CommandError) as excinfo:
        reconcile_mod.reconcile_plan_post_scan(_runtime(tmp_path))

    message = excinfo.value.message
    assert excinfo.value.exit_code == EXIT_FAILURE
    assert str(lock_path) in message, message
    assert "delete it" in message, message
    # The root cause survives so the report is not a lossy restatement. The
    # class is platform-specific -- POSIX gives EISDIR/``IsADirectoryError``,
    # Windows gives EACCES/``PermissionError`` for a directory -- so pin the
    # contract: an ``OSError`` that is not lock contention.
    assert isinstance(excinfo.value.__cause__, OSError)
    assert not isinstance(excinfo.value.__cause__, TimeoutError)

def test_a_scan_reports_an_unusable_plan_lock_as_exit_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end: the scan exits 1 naming the lock path and prints no traceback.

    The scan persists the merged state *before* reconciling the plan, so this
    failure happens with the state write already committed; the only honest
    outcome left is a non-zero exit that says which file to remove.
    """
    import sys

    import amussis.cli as cli_mod

    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (project / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    state_path = state_dir / "state.json"
    save_plan(empty_plan(), state_dir / "plan.json")
    lock_path = state_dir / "plan.lock"
    lock_path.mkdir()

    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--path",
            ".",
            "--state",
            str(state_path),
            "--no-badge",
        ],
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_FAILURE
    captured = capsys.readouterr()
    transcript = captured.out + captured.err
    assert "Could not open the plan lock" in transcript, transcript
    assert str(lock_path) in transcript, transcript
    assert "Traceback" not in transcript, transcript
    assert "IsADirectoryError" not in transcript, transcript

