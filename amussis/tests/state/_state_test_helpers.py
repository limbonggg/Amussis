"""Shared atomic-backup assertion helpers for state and plan persistence tests."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest


def assert_backup_temp_files_unique(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    atomic_backup: Callable[[Path, Path], bool],
    write_primary: Callable[[Path], object],
) -> list[str]:
    """Assert two backup rotations allocate distinct temp files beside the primary."""
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def _spy(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return fd, name

    monkeypatch.setattr(tempfile, "mkstemp", _spy)

    path = tmp_path / "primary.json"
    backup = tmp_path / "primary.json.bak"
    write_primary(path)
    assert atomic_backup(path, backup) is True

    write_primary(path)
    assert atomic_backup(path, backup) is True

    assert len(created) == 2
    assert created[0] != created[1]
    assert all(Path(name).parent == tmp_path for name in created)
    assert not list(tmp_path.glob("*.tmp"))
    return created


def assert_interrupted_backup_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    atomic_backup: Callable[[Path, Path], bool],
    write_primary: Callable[[Path], object],
) -> Path:
    """Assert a KeyboardInterrupt during replacement strands no temp file."""
    path = tmp_path / "primary.json"
    backup = tmp_path / "primary.json.bak"
    write_primary(path)

    def _interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", _interrupt)

    with pytest.raises(KeyboardInterrupt):
        atomic_backup(path, backup)

    assert not list(tmp_path.glob("*.tmp"))
    assert not backup.exists()
    return backup
