"""``save_plan`` must not wipe a SQLite-backed state when the JSON mirror is gone.

The plan door started from ``empty_state()`` whenever the plan/state JSON file
was missing, even though ``.amussis/state.db`` was the authoritative store.
The following ``save_state`` committed that empty document, and the SQLite
store replaced ``work_items``/``scan_history``/``dimension_scores`` with the
plan-only state -- a plan-only write deleted scan results.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.persistence import load_state
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import (
    load_state_sqlite,
    query_work_items_sqlite,
    save_state_sqlite,
    state_db_path,
)

_ITEM_ID = "unused::pkg/a.py::foo"


def _work_item() -> dict:
    return {
        "id": _ITEM_ID,
        "detector": "unused",
        "tier": 1,
        "status": "open",
        "file": "pkg/a.py",
        "confidence": "high",
        "summary": "unused import",
    }


def _seed_sqlite_only(state_path: Path) -> Path:
    """Seed ``state.db`` and leave no JSON mirror: the db is the only copy."""
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    db_path = state_db_path(state_path)
    save_state_sqlite(db_path, state)
    assert not state_path.exists()
    return db_path


@pytest.mark.parametrize(
    "explicit_backend", [False, True], ids=["auto-detected", "env-sqlite"]
)
def test_save_plan_preserves_sqlite_state_without_json_mirror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit_backend: bool,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    if explicit_backend:
        monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    db_path = _seed_sqlite_only(state_path)

    save_plan(empty_plan(), state_path)

    assert [item["id"] for item in query_work_items_sqlite(db_path)] == [_ITEM_ID]
    assert _ITEM_ID in load_state_sqlite(db_path)["work_items"]
    assert _ITEM_ID in load_state(state_path)["work_items"]
