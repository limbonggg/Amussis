"""SQLite-backed rollback after a failed plan reconciliation save."""

from __future__ import annotations

import json

import pytest

import amussis.engine._plan.sync.post_scan as post_scan_mod
from amussis.tests.scan._scan_merge_fixture import run_merge, scan_runtime_fixture


@pytest.fixture
def scan_fixture(tmp_path, monkeypatch):
    with scan_runtime_fixture(tmp_path, monkeypatch) as state:
        yield state


def test_failed_reconcile_save_restores_the_sqlite_store_not_a_divergent_mirror(
    scan_fixture, monkeypatch
):
    """The JSON mirror is best-effort; a rollback must adopt the real store.

    ``state.db`` is authoritative whenever it is active. Re-reading the
    mirror on rollback handed the enclosing ``mutate_state`` write a stale
    document, which it then persisted over the database.
    """
    from amussis.engine._state import sqlite_store

    runtime, plan, skipped, active = scan_fixture
    # A dead queue id makes the boundary pipeline reconcile (and save) plan.
    plan["queue_order"] = [
        active["id"],
        "test_coverage::src/gone_owner.py::untested_module",
    ]
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    db_path = runtime.state_path.with_suffix(".db")
    captured: dict = {}

    def fail_reconcile_save(state, path, **kwargs):
        captured["db"] = sqlite_store.load_state_sqlite(db_path)
        # What a failed mirror write (or a hand-restored copy) leaves behind.
        stale = json.loads(path.read_text())
        stale["scan_path"] = "stale-mirror"
        path.write_text(json.dumps(stale))
        raise OSError("synthetic reconcile I/O failure")

    monkeypatch.setattr(post_scan_mod, "save_state", fail_reconcile_save)
    run_merge(runtime, plan, skipped, active)

    assert sqlite_store.load_state_sqlite(db_path) == captured["db"]
    assert runtime.state == captured["db"]
