"""Shared CLI scenarios for unusable state/plan lock descriptors."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.base.exception_sets import EXIT_FAILURE
from amussis.tests._cli_harness import invoke_cli


def prepare_unusable_lock_project(
    tmp_path: Path,
    seed_state_path: Callable[[Path], None],
) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    state_dir = project / ".amussis"
    state_dir.mkdir(parents=True)
    (project / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    state_path = state_dir / "state.json"
    seed_state_path(state_path)
    lock_path = state_path.with_suffix(".json.lock")
    lock_path.unlink(missing_ok=True)
    lock_path.mkdir()
    return project, state_path, lock_path


def run_scan_with_unusable_lock(
    monkeypatch,
    capsys,
    *,
    project: Path,
    state_path: Path,
) -> tuple[str, Path]:
    lock_path = state_path.with_suffix(".json.lock")
    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        project,
        ["scan", "--path", ".", "--state", str(state_path), "--no-badge"],
    )
    assert code == EXIT_FAILURE
    transcript = out + err
    assert "Could not open the state lock" in transcript, transcript
    assert str(lock_path) in transcript, transcript
    assert "Traceback" not in transcript, transcript
    assert "IsADirectoryError" not in transcript, transcript
    return transcript, lock_path
