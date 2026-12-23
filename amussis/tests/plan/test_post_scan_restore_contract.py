"""``restore_persisted_state`` must read the active store and never re-raise.

The rollback after a failed plan reconciliation save is documented to return
``False`` when no checkpoint is usable. It gated on ``state.json`` existing, so
a db-only store reported "nothing to restore" before the SQLite document was
ever read; and a typed ``StateStorage*`` failure escaped the return-False
contract, hiding the original save failure behind a second exception.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from amussis.engine._plan.sync.post_scan_restore import restore_persisted_state
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import save_state_sqlite, state_db_path

_ITEM_ID = "unused::pkg/a.py::foo"


def _work_item(item_id: str = _ITEM_ID) -> dict:
    return {
        "id": item_id,
        "detector": "unused",
        "tier": 1,
        "status": "open",
        "file": "pkg/a.py",
        "confidence": "high",
        "summary": "unused import",
    }


@pytest.mark.parametrize(
    "explicit_backend", [False, True], ids=["auto-detected", "env-sqlite"]
)
def test_db_only_checkpoint_is_restored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit_backend: bool,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    if explicit_backend:
        monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    persisted = empty_state()
    persisted["work_items"] = {_ITEM_ID: _work_item()}
    save_state_sqlite(state_db_path(state_path), persisted)
    assert not state_path.exists()

    state = {"work_items": {"failed::1": _work_item("failed::1")}}

    assert restore_persisted_state(state, state_path) is True
    assert state["work_items"] == persisted["work_items"]


def test_unreadable_store_is_no_checkpoint_not_a_second_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state_path.write_text(
        json.dumps({"work_items": {}}), encoding="utf-8"
    )
    state_db_path(state_path).write_bytes(b"not a sqlite database")
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    state = {"work_items": {"kept": _work_item("kept")}}

    with caplog.at_level(
        logging.WARNING, logger="amussis.engine._plan.sync.post_scan_restore"
    ):
        restored = restore_persisted_state(state, state_path)

    assert restored is False
    assert state == {"work_items": {"kept": _work_item("kept")}}
    assert "Could not restore persisted state" in caplog.text


def test_absent_checkpoint_returns_false(tmp_path: Path) -> None:
    state = {"work_items": {}}

    assert restore_persisted_state(state, None) is False
    assert restore_persisted_state(state, tmp_path / "absent.json") is False


def test_untrusted_symlinked_state_db_is_no_checkpoint(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    target = tmp_path / "outside.db"
    target.write_bytes(b"not a sqlite database")
    state_db_path(state_path).symlink_to(target)
    state = {"work_items": {"kept": _work_item("kept")}}

    with caplog.at_level(
        logging.WARNING, logger="amussis.engine._plan.sync.post_scan_restore"
    ):
        restored = restore_persisted_state(state, state_path)

    assert restored is False
    assert state == {"work_items": {"kept": _work_item("kept")}}
    assert "Could not restore persisted state" in caplog.text
