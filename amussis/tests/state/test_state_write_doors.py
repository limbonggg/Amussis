"""Tests that the state/plan write doors actually hold their locks.

The doors exist so that a read-modify-write cannot interleave with another
writer. These tests prove the lock is *held* for the whole mutation (a nested
acquire times out), that a second *process* is excluded, that a failing mutator
does not strand the lock, and that a corrupt plan is preserved before repair.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from amussis.base.exception_sets import (
    EXIT_FAILURE,
    CommandError,
    ForwardIncompatibleWriteRefused,
)
from amussis.base.file_lock import exclusive_file_lock
from amussis.engine._plan.persistence import (
    load_plan,
    mutate_plan,
    plan_lock,
    save_plan,
)
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    mutate_state_and_plan,
)
from amussis.engine._state.schema import CURRENT_VERSION, empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]


def _seed_state(path: Path) -> None:
    state = empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 1
    from amussis.engine._state.persistence import save_state

    save_state(state, path)


def _lock_path(state_path: Path) -> Path:
    return state_path.with_suffix(".json.lock")


def test_mutate_state_holds_lock_for_the_whole_mutation(tmp_path: Path) -> None:
    """A mutator that re-enters the door must time out, not deadlock or pass."""
    state_path = tmp_path / "state.json"
    _seed_state(state_path)

    def _nested(state):
        mutate_state(lambda inner: inner, state_path, timeout=0.2)
        return state

    with pytest.raises(TimeoutError, match="Could not acquire state lock"):
        mutate_state(_nested, state_path)


def test_mutate_plan_holds_lock_for_the_whole_mutation(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _seed_state(state_path)
    plan_path = tmp_path / "plan.json"
    save_plan({"queue_order": [], "clusters": {}, "skipped": {}}, plan_path)

    def _nested(plan):
        mutate_plan(lambda inner: inner, plan_path, timeout=0.2)
        return plan

    with pytest.raises(TimeoutError, match="Could not acquire state lock"):
        mutate_plan(_nested, plan_path)


@pytest.mark.parametrize("kind", ["state", "embedded_plan"])
def test_mutate_state_and_plan_refuses_forward_like_mutate_state(
    tmp_path: Path, kind: str
) -> None:
    """The paired door refuses forward-incompatible docs before the mutator."""
    state_path = tmp_path / "state.json"
    state = empty_state()
    if kind == "state":
        state["version"] = CURRENT_VERSION + 1
    else:
        state["plan"]["version"] = 99
    state_path.write_text(json.dumps(state), encoding="utf-8")
    before = state_path.read_bytes()
    calls: list[tuple[object, object]] = []

    with pytest.raises(ForwardIncompatibleWriteRefused):
        mutate_state_and_plan(
            lambda current, plan: calls.append((current, plan)), state_path
        )

    assert calls == []
    assert state_path.read_bytes() == before


def test_mutate_state_and_plan_holds_the_state_lock(tmp_path: Path) -> None:
    """The unified document lock is held for the whole transaction."""
    state_path = tmp_path / "state.json"
    _seed_state(state_path)

    def _mutate(state, plan):
        with pytest.raises(TimeoutError):
            mutate_state(lambda inner: inner, state_path, timeout=0.2)
        with pytest.raises(TimeoutError):
            mutate_plan(lambda inner: inner, state_path, timeout=0.2)
        return "done"

    assert mutate_state_and_plan(_mutate, state_path) == "done"


def test_state_lock_excludes_another_process(tmp_path: Path) -> None:
    """A lock held by a separate process is a timeout here, not a silent race."""
    state_path = tmp_path / "state.json"
    _seed_state(state_path)
    lock_path = _lock_path(state_path)

    script = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from amussis.engine._state.persistence import _file_lock

        with _file_lock(Path(sys.argv[1]), timeout=10):
            print("locked", flush=True)
            time.sleep(5)
        """
    )
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
    holder = subprocess.Popen(
        [sys.executable, "-c", script, str(lock_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(TimeoutError, match="Could not acquire state lock"):
            mutate_state(lambda state: state, state_path, timeout=0.3)
    finally:
        holder.kill()
        holder.wait(timeout=10)


def test_failing_mutator_does_not_strand_the_lock(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    _seed_state(state_path)

    def _boom(state):
        raise RuntimeError("mutator blew up")

    with pytest.raises(RuntimeError, match="mutator blew up"):
        mutate_state(_boom, state_path)

    assert load_state(state_path)["scan_metadata"]["unknown"]["scan_count"] == 1
    mutate_state(lambda state: state.__setitem__("scan_count", 2), state_path)
    assert load_state(state_path)["scan_metadata"]["unknown"]["scan_count"] == 2


def test_mutate_plan_archives_corrupt_legacy_plan_before_overwrite(
    tmp_path: Path,
) -> None:
    """Repair-by-overwrite must leave the pre-repair bytes behind."""
    plan_path = tmp_path / "plan.json"
    plan_path.write_text("{ this is not json", encoding="utf-8")

    result = mutate_plan(
        lambda plan: plan.__setitem__("queue_order", ["kept"]),
        plan_path,
    )

    archives = list(tmp_path.glob("plan.json.pre-v7*"))
    assert len(archives) == 1
    assert archives[0].read_text(encoding="utf-8") == "{ this is not json"
    assert load_plan(plan_path)["queue_order"] == ["kept"]
    assert result is None


def test_plan_lock_is_released_after_timeout(tmp_path: Path) -> None:
    """A timed-out acquisition must not leave the descriptor locked."""
    plan_path = tmp_path / "state.json"
    save_plan({"queue_order": [], "clusters": {}, "skipped": {}}, plan_path)

    with exclusive_file_lock(
        plan_path.with_suffix(".json.lock"), timeout=0.0, label="state"
    ):
        with pytest.raises(TimeoutError):
            with plan_lock(plan_path, timeout=0.0):
                pass

    with plan_lock(plan_path, timeout=1.0):
        pass


def test_an_unopenable_state_lock_is_a_command_error_naming_the_lock(
    tmp_path: Path,
) -> None:
    """``state.json.lock`` as a *directory* must not leak ``OSError`` to the CLI.

    ``cli.main`` catches only ``CommandError``, so the bare ``os.open``
    ``OSError`` (``IsADirectoryError`` on POSIX, ``PermissionError`` on Windows)
    escaped as a traceback. ``mutate_state`` is the seam: ``save_state`` is the
    raw write and never takes this lock.
    """
    state_path = tmp_path / "state.json"
    _seed_state(state_path)
    lock_path = _lock_path(state_path)
    lock_path.mkdir()

    with pytest.raises(CommandError) as excinfo:
        mutate_state(lambda state: state, state_path)

    message = excinfo.value.message
    assert excinfo.value.exit_code == EXIT_FAILURE
    assert str(lock_path) in message, message
    assert "state lock" in message, message
    assert "delete it" in message, message
    assert isinstance(excinfo.value.__cause__, OSError)
    assert not isinstance(excinfo.value.__cause__, TimeoutError)

def test_an_unopenable_state_lock_does_not_advise_deleting_a_live_file(
    tmp_path: Path,
) -> None:
    """EACCES on an existing lock may be a live holder: never say "delete it".

    Unlinking a lock another process holds on POSIX lets the next process
    create a fresh inode and lock that -- two holders, silent lost updates.
    """
    state_path = tmp_path / "state.json"
    _seed_state(state_path)
    lock_path = _lock_path(state_path)
    lock_path.write_text("", encoding="utf-8")

    busy = OSError(errno.EACCES, "Permission denied")
    from amussis.base import file_lock as file_lock_mod

    error = file_lock_mod.lock_error(lock_path, busy, label="state")

    assert isinstance(error, CommandError)
    assert "delete it" not in error.message, error.message
    assert "permission or disk" in error.message, error.message

def _raise_timeout(_lock_fd: int) -> None:
    raise TimeoutError("busy")

def test_a_timeout_from_the_acquire_seam_is_not_reported_as_an_open_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``TimeoutError`` subclasses ``OSError``; it must not become a ``CommandError``.

    Lock *contention* is what degrade-capable callers catch (the review-import
    plan sync catches ``TimeoutError``). Translating it into "Could not open the
    state lock … Fix the permission or disk problem" would both stop the degrade
    and point the user at a problem that does not exist.
    """
    persistence_mod = importlib.import_module(
        "amussis.engine._state.persistence"
    )
    state_path = tmp_path / "state.json"
    _seed_state(state_path)

    monkeypatch.setattr(persistence_mod, "_acquire_state_lock", _raise_timeout)

    with pytest.raises(TimeoutError):
        mutate_state(lambda state: state, state_path, timeout=5.0)

def test_a_command_reports_an_unusable_state_lock_as_exit_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end: the CLI exits 1 naming the lock path, with no traceback."""
    import amussis.cli as cli_mod

    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (project / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    state_path = state_dir / "state.json"
    _seed_state(state_path)
    lock_path = _lock_path(state_path)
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
    assert "Could not open the state lock" in transcript, transcript
    assert str(lock_path) in transcript, transcript
    assert "Traceback" not in transcript, transcript
    assert "IsADirectoryError" not in transcript, transcript
