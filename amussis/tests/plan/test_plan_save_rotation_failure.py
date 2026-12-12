"""A failed plan backup rotation must reach the user, like the state door.

``save_plan`` rotated ``plan.json.bak`` before its only ``OSError`` handler --
the same defect ``save_state`` had -- so an unreadable primary or
unreplaceable backup escaped as a raw traceback with no warning. The handler
now covers the rotation path and the save still fails closed.
"""

from __future__ import annotations

import errno
import importlib
from pathlib import Path

import pytest

from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan


def test_plan_rotation_failure_warns_and_leaves_the_primary_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    persistence_mod = importlib.import_module("amussis.engine._plan.persistence.write")
    plan_path = tmp_path / "plan.json"
    save_plan(empty_plan(), plan_path)
    original = plan_path.read_text(encoding="utf-8")

    def _unreadable_primary(_path: Path) -> bool:
        raise OSError(errno.EIO, "synthetic rotation failure")

    monkeypatch.setattr(persistence_mod, "_take_backup_once", _unreadable_primary)

    with pytest.raises(OSError, match="synthetic rotation failure"):
        save_plan(empty_plan(), plan_path)

    captured = capsys.readouterr()
    assert "Could not save plan" in captured.err
    assert "synthetic rotation failure" in captured.err
    assert plan_path.read_text(encoding="utf-8") == original


def test_directory_creation_failure_warns_and_leaves_the_blocker(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        save_plan(empty_plan(), blocker / "plan.json")

    assert "Could not save plan" in capsys.readouterr().err
    assert blocker.read_text(encoding="utf-8") == "not a directory"
