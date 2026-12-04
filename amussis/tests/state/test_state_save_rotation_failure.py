"""A failed backup rotation must reach the user, like a failed primary write.

``_write_state_file`` rotated ``state.json.bak`` before its only ``OSError``
handler, so an unreadable primary or unreplaceable backup escaped as a raw
traceback with no warning. The handler now covers the rotation path and the
save still fails closed: the primary is not replaced.
"""

from __future__ import annotations

import errno
import importlib
from pathlib import Path

import pytest

from amussis.engine._state.persistence import save_state
from amussis.engine._state.schema import empty_state


def test_rotation_failure_warns_and_leaves_the_primary_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    persistence_mod = importlib.import_module("amussis.engine._state.persistence")
    state_path = tmp_path / "state.json"
    save_state(empty_state(), state_path)
    original = state_path.read_text(encoding="utf-8")

    def _unreadable_primary(_path: Path) -> bool:
        raise OSError(errno.EIO, "synthetic rotation failure")

    monkeypatch.setattr(persistence_mod, "_take_backup_once", _unreadable_primary)

    with pytest.raises(OSError, match="synthetic rotation failure"):
        save_state(empty_state(), state_path)

    captured = capsys.readouterr()
    assert "Could not save state" in captured.err
    assert "synthetic rotation failure" in captured.err
    assert state_path.read_text(encoding="utf-8") == original


def test_directory_creation_failure_warns_and_leaves_the_blocker(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        save_state(empty_state(), blocker / "state.json")

    assert "Could not save state" in capsys.readouterr().err
    assert blocker.read_text(encoding="utf-8") == "not a directory"
