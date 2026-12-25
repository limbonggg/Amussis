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

from amussis.base.discovery.backup_rotation import backup_path
from amussis.engine._plan.persistence import (
    load_plan,
    mutate_plan,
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


def test_stale_legacy_plan_mirror_does_not_shadow_sqlite_state(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    db_path = _seed_sqlite_only_with_plan(state_path)
    # A hand-restored backup that looks like a bare legacy plan; under SQLite
    # it is only a mirror and must never outrank state.db.
    state_path.write_text(
        json.dumps({"version": 8, "queue_order": ["STALE-JSON"]}) + "\n",
        encoding="utf-8",
    )

    loaded = load_plan(state_path)

    assert loaded["queue_order"] == [_ITEM_ID]
    save_plan(loaded, state_path)
    persisted = load_state_sqlite(db_path)
    assert _ITEM_ID in persisted["work_items"]
    assert persisted["plan"]["queue_order"] == [_ITEM_ID]


def test_mutate_plan_ignores_stale_legacy_plan_mirror(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    db_path = _seed_sqlite_only_with_plan(state_path)
    state_path.write_text(
        json.dumps({"version": 8, "queue_order": ["STALE-JSON"]}) + "\n",
        encoding="utf-8",
    )

    mutate_plan(lambda plan: plan.update({"queue_order": ["MUTATED"]}), state_path)

    persisted = load_state_sqlite(db_path)
    assert _ITEM_ID in persisted["work_items"]
    assert persisted["plan"]["queue_order"] == ["MUTATED"]


def test_db_only_state_with_sibling_legacy_plan_does_not_recurse(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    _seed_sqlite_only_with_plan(state_path)
    legacy_plan = state_dir / "plan.json"
    legacy_plan.write_text(
        json.dumps({"version": 8, "queue_order": ["LEGACY-PLAN"]}) + "\n",
        encoding="utf-8",
    )

    status = resolve_plan_load_status(state_path)
    assert status.plan is not None
    assert status.plan["queue_order"] == [_ITEM_ID]
    assert not status.degraded

    from_legacy = resolve_plan_load_status(legacy_plan)
    assert from_legacy.plan is not None
    assert from_legacy.plan["queue_order"] == [_ITEM_ID]
    assert not from_legacy.degraded


def test_db_only_state_folds_sibling_legacy_plan_without_recursion(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state.pop("plan")
    save_state_sqlite(state_db_path(state_path), state)
    (state_dir / "plan.json").write_text(
        json.dumps({"version": 8, "queue_order": [_ITEM_ID]}) + "\n",
        encoding="utf-8",
    )

    loaded = load_state(state_path)

    assert loaded["plan"]["queue_order"] == [_ITEM_ID]
    assert _ITEM_ID in loaded["work_items"]


def _broken_plan(queue_id: str, protected_id: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [queue_id]
    plan["skipped"] = {queue_id: {"kind": "temporary"}}
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [protected_id]}
    return plan


def _stale_backup_state(queue_id: str, protected_id: str) -> dict:
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    plan = empty_plan()
    plan["queue_order"] = [queue_id]
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [protected_id]}
    state["plan"] = plan
    return state


@pytest.mark.parametrize(
    "explicit_backend", [False, True], ids=["auto-detected", "env-sqlite"]
)
def test_sqlite_plan_load_skips_stale_json_backup_after_validation_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit_backend: bool,
) -> None:
    """A rotated JSON mirror must not outrank a committed SQLite plan."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    if explicit_backend:
        monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state["plan"] = _broken_plan("review::db::committed", "review::db::keep")
    db_path = state_db_path(state_path)
    save_state_sqlite(db_path, state)
    backup_path(state_path).write_text(
        json.dumps(
            _stale_backup_state("STALE-BACKUP", "review::stale::backup")
        ),
        encoding="utf-8",
    )

    status = resolve_plan_load_status(state_path)

    assert status.degraded is True
    assert status.error_kind == "ValueError"
    assert status.recovery == "fresh_start"
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    assert status.plan["epic_triage_meta"] == {
        "protected_review_issue_ids": ["review::db::keep"]
    }

    save_plan(status.plan, state_path)

    persisted = load_state_sqlite(db_path)
    assert persisted["plan"]["queue_order"] == []
    assert "STALE-BACKUP" not in json.dumps(persisted["plan"])
    assert _ITEM_ID in persisted["work_items"]


def test_legacy_shaped_sqlite_payload_does_not_fall_back_to_json_backup(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    sparse_state = {
        "version": 8,
        "queue_order": ["review::db::committed"],
        "skipped": {"review::db::committed": {"kind": "temporary"}},
    }
    save_state_sqlite(state_db_path(state_path), sparse_state)
    backup_path(state_path).write_text(
        json.dumps(_stale_backup_state("STALE-BACKUP", "review::stale::backup")),
        encoding="utf-8",
    )

    status = resolve_plan_load_status(state_path)

    assert status.degraded is True
    assert status.recovery == "fresh_start"
    assert status.plan is not None
    assert status.plan["queue_order"] == []


def test_env_sqlite_without_database_still_recovers_from_json_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Env-enabled SQLite with no db file leaves JSON authoritative."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state["plan"] = _broken_plan("review::json::broken", "review::json::keep")
    state_path.write_text(json.dumps(state) + "\n", encoding="utf-8")
    backup_path(state_path).write_text(
        json.dumps(_stale_backup_state("JSON-BACKUP", "review::json::backup")),
        encoding="utf-8",
    )
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")

    status = resolve_plan_load_status(state_path)

    assert status.degraded is True
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == ["JSON-BACKUP"]


def test_json_state_plan_load_still_recovers_from_json_backup(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state["plan"] = _broken_plan("review::json::broken", "review::json::keep")
    state_path.write_text(json.dumps(state) + "\n", encoding="utf-8")
    backup_path(state_path).write_text(
        json.dumps(_stale_backup_state("JSON-BACKUP", "review::json::backup")),
        encoding="utf-8",
    )

    status = resolve_plan_load_status(state_path)

    assert status.degraded is True
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == ["JSON-BACKUP"]


def test_forced_json_backend_still_recovers_from_json_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    db_state = empty_state()
    db_state["work_items"] = {_ITEM_ID: _work_item()}
    db_plan = empty_plan()
    db_plan["queue_order"] = ["DB-PLAN"]
    db_state["plan"] = db_plan
    save_state_sqlite(state_db_path(state_path), db_state)
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state["plan"] = _broken_plan("review::json::broken", "review::json::keep")
    state_path.write_text(json.dumps(state) + "\n", encoding="utf-8")
    backup_path(state_path).write_text(
        json.dumps(_stale_backup_state("JSON-BACKUP", "review::json::backup")),
        encoding="utf-8",
    )
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "json")

    status = resolve_plan_load_status(state_path)

    assert status.degraded is True
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == ["JSON-BACKUP"]


def test_legacy_plan_archive_loads_under_env_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pre-v7 plan archive is JSON even when SQLite is enabled."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    archive = state_dir / "plan.json.pre-v7"
    archive.write_text(
        json.dumps({"version": 8, "queue_order": [_ITEM_ID]}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")

    status = resolve_plan_load_status(
        archive, state_path=state_dir / "state.json"
    )

    assert status.plan is not None
    assert status.plan["queue_order"] == [_ITEM_ID]
    assert not status.degraded


def test_legacy_plan_json_backup_recovers_when_sqlite_state_exists(
    tmp_path: Path,
) -> None:
    """A sibling state.db must not suppress a legacy plan's own JSON backup."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state.pop("plan", None)
    save_state_sqlite(state_db_path(state_path), state)
    legacy_plan = state_dir / "plan.json"
    legacy_plan.write_text("{ not json", encoding="utf-8")
    backup_path(legacy_plan).write_text(
        json.dumps({"version": 8, "queue_order": [_ITEM_ID]}) + "\n",
        encoding="utf-8",
    )

    status = resolve_plan_load_status(legacy_plan, state_path=state_path)

    assert status.degraded is True
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == [_ITEM_ID]


def test_legacy_plan_archive_is_recognized_under_env_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from amussis.engine._plan.persistence.document_payload import (
        _is_legacy_plan_file,
    )

    archive = tmp_path / "plan.json.pre-v7"
    archive.write_text(
        json.dumps({"version": 8, "queue_order": [_ITEM_ID]}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")

    assert _is_legacy_plan_file(archive) is True


def test_sqlite_plan_repair_does_not_quarantine_stale_json_mirror(
    tmp_path: Path,
) -> None:
    """A SQLite payload repair must not preserve an unrelated JSON mirror."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state["plan"] = {
        "version": 8,
        "queue_order": [],
        "epic_synthesis_meta": 42,
    }
    save_state_sqlite(state_db_path(state_path), state)
    state_path.write_text(json.dumps({"stale": True}), encoding="utf-8")

    status = resolve_plan_load_status(state_path)

    assert status.plan is not None
    assert not list(state_dir.glob("state.json.corrupted*"))


def test_db_only_state_without_embedded_plan_loads_sibling_legacy_plan(
    tmp_path: Path,
) -> None:
    """A db-only store with no embedded plan falls through to ``plan.json``."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = empty_state()
    state["work_items"] = {_ITEM_ID: _work_item()}
    state.pop("plan")
    save_state_sqlite(state_db_path(state_path), state)
    legacy_plan = state_dir / "plan.json"
    legacy_plan.write_text(
        json.dumps({"version": 8, "queue_order": [_ITEM_ID]}) + "\n",
        encoding="utf-8",
    )

    loaded = load_plan(state_path)

    assert loaded["queue_order"] == [_ITEM_ID]

    status = resolve_plan_load_status(legacy_plan)
    assert status.plan is not None
    assert status.plan["queue_order"] == [_ITEM_ID]
    assert not status.degraded
