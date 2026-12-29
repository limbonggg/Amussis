"""Assertions for persistence save rotation and directory failure contracts."""

from __future__ import annotations

import errno
import importlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest


def assert_rotation_failure_warns_and_preserves_primary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    save: Callable[[Any, Path], Any],
    empty_model: Callable[[], Any],
    warning: str,
    file_name: str = "state.json",
) -> None:
    """A failed backup rotation must warn and leave the primary untouched."""
    persistence_mod = importlib.import_module("amussis.engine._state.persistence")
    target_path = tmp_path / file_name
    save(empty_model(), target_path)
    original = target_path.read_text(encoding="utf-8")

    def _unreadable_primary(_path: Path) -> bool:
        raise OSError(errno.EIO, "synthetic rotation failure")

    monkeypatch.setattr(persistence_mod, "_take_backup_once", _unreadable_primary)

    second = empty_model()
    second["created"] = "2000-01-01T00:00:00+00:00"
    with pytest.raises(OSError, match="synthetic rotation failure"):
        save(second, target_path)

    captured = capsys.readouterr()
    assert warning in captured.err
    assert "synthetic rotation failure" in captured.err
    assert target_path.read_text(encoding="utf-8") == original


def assert_directory_creation_failure_warns_and_preserves_blocker(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    save: Callable[[Any, Path], Any],
    empty_model: Callable[[], Any],
    warning: str,
    file_name: str,
) -> None:
    """A save that cannot create its parent directory warns and keeps the blocker."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        save(empty_model(), blocker / file_name)

    assert warning in capsys.readouterr().err
    assert blocker.read_text(encoding="utf-8") == "not a directory"
