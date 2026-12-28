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
from amussis.engine._state.sqlite_store import state_db_path
from amussis.tests._state_fixtures import (
    UNUSED_ITEM_ID,
    prepare_state_path,
    unused_work_item,
)
from amussis.tests.plan._sqlite_state_seed import (
    seed_sqlite_only,
    sqlite_backend_state_path,
)


def test_db_only_checkpoint_is_restored(
    sqlite_backend_state_path: Path,
) -> None:
    state_path = sqlite_backend_state_path
    persisted = empty_state()
    persisted["work_items"] = {UNUSED_ITEM_ID: unused_work_item()}
    seed_sqlite_only(state_path, persisted)
    assert not state_path.exists()

    state = {"work_items": {"failed::1": unused_work_item("failed::1")}}

    assert restore_persisted_state(state, state_path) is True
    assert state["work_items"] == persisted["work_items"]


def test_unreadable_store_is_no_checkpoint_not_a_second_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state_path = prepare_state_path(tmp_path)
    state_path.write_text(
        json.dumps({"work_items": {}}), encoding="utf-8"
    )
    state_db_path(state_path).write_bytes(b"not a sqlite database")
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    state = {"work_items": {"kept": unused_work_item("kept")}}

    with caplog.at_level(
        logging.WARNING, logger="amussis.engine._plan.sync.post_scan_restore"
    ):
        restored = restore_persisted_state(state, state_path)

    assert restored is False
    assert state == {"work_items": {"kept": unused_work_item("kept")}}
    assert "Could not restore persisted state" in caplog.text


def test_absent_checkpoint_returns_false(tmp_path: Path) -> None:
    state: dict = {"work_items": {}}

    assert restore_persisted_state(state, None) is False
    assert restore_persisted_state(state, tmp_path / "absent.json") is False


def test_untrusted_symlinked_state_db_is_no_checkpoint(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state_path = prepare_state_path(tmp_path)
    target = tmp_path / "outside.db"
    target.write_bytes(b"not a sqlite database")
    state_db_path(state_path).symlink_to(target)
    state = {"work_items": {"kept": unused_work_item("kept")}}

    with caplog.at_level(
        logging.WARNING, logger="amussis.engine._plan.sync.post_scan_restore"
    ):
        restored = restore_persisted_state(state, state_path)

    assert restored is False
    assert state == {"work_items": {"kept": unused_work_item("kept")}}
    assert "Could not restore persisted state" in caplog.text
