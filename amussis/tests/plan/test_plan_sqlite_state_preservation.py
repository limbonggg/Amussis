"""Plan persistence must treat a SQLite-backed state as the document.

``save_plan`` started from ``empty_state()`` whenever the plan/state JSON file
was missing, even though ``.amussis/state.db`` was the authoritative store.
The following ``save_state`` committed that empty document, and the SQLite
store replaced ``work_items``/``scan_history``/``dimension_scores`` with the
plan-only state -- a plan-only write deleted scan results.

The same mirror-first assumption on the load side made ``load_plan`` return an
empty plan for a db-only store; a plan verb then saved that empty plan back and
dropped ``queue_order``/``clusters``/``overrides`` while work items survived.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.engine._plan.persistence import (
    load_plan,
    resolve_plan_load_status,
    save_plan,
)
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


def _seed_sqlite_only_with_plan(state_path: Path) -> Path:
    """Seed a db-only store whose embedded plan has queue, cluster and override state."""
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    plan = empty_plan()
    plan["queue_order"] = [_ITEM_ID]
    plan["clusters"] = {"focused": {"issue_ids": [_ITEM_ID]}}
    plan["overrides"] = {_ITEM_ID: {"issue_id": _ITEM_ID}}
    state["plan"] = plan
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


def test_plan_load_ignores_stale_json_mirror_and_preserves_sqlite_plan(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    plan = empty_plan()
    plan["queue_order"] = ["A"]
    state["plan"] = plan
    db_path = state_db_path(state_path)
    save_state_sqlite(db_path, state)
    stale = load_state_sqlite(db_path)
    stale["plan"]["queue_order"] = ["STALE-B"]
    state_path.write_text(json.dumps(stale, indent=2) + "\n", encoding="utf-8")

    loaded = load_plan(state_path)

    assert loaded["queue_order"] == ["A"]
    save_plan(loaded, state_path)
    persisted = load_state_sqlite(db_path)
    assert persisted["plan"]["queue_order"] == ["A"]


@pytest.mark.parametrize(
    "explicit_backend", [False, True], ids=["auto-detected", "env-sqlite"]
)
def test_load_plan_reads_the_embedded_plan_from_sqlite_without_json_mirror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit_backend: bool,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    if explicit_backend:
        monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    _seed_sqlite_only_with_plan(state_path)

    loaded = load_plan(state_path)

    assert loaded["queue_order"] == [_ITEM_ID]
    assert loaded["clusters"]["focused"]["issue_ids"] == [_ITEM_ID]
    assert loaded["overrides"][_ITEM_ID]["issue_id"] == _ITEM_ID


def test_read_only_db_only_load_creates_no_json_mirror(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    db_path = _seed_sqlite_only_with_plan(state_path)
    before = load_state_sqlite(db_path)

    status = resolve_plan_load_status(state_path, read_only=True)

    assert status.plan is not None
    assert status.plan["queue_order"] == [_ITEM_ID]
    assert not state_path.exists()
    assert load_state_sqlite(db_path) == before


def test_plan_verb_save_after_db_only_load_keeps_queue_clusters_and_overrides(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    db_path = _seed_sqlite_only_with_plan(state_path)

    loaded = load_plan(state_path)
    # What ``plan focus --clear`` (and its peers) do before persisting.
    loaded["active_cluster"] = None
    save_plan(loaded, state_path)

    persisted = load_state_sqlite(db_path)
    assert persisted["plan"]["queue_order"] == [_ITEM_ID]
    assert persisted["plan"]["clusters"]["focused"]["issue_ids"] == [_ITEM_ID]
    assert persisted["plan"]["overrides"][_ITEM_ID]["issue_id"] == _ITEM_ID
    assert _ITEM_ID in persisted["work_items"]
