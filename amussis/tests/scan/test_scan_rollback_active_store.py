"""SQLite-backed rollback after a failed plan reconciliation save."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import amussis.engine._plan.sync.post_scan as post_scan_mod
import amussis.app.commands.scan.workflow as workflow
from amussis.base.config import ConfigView
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._plan.persistence import load_plan, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.schema import empty_state
from amussis.languages.framework import make_lang_run
from amussis.languages.python import PythonConfig


def _issue(name: str, weight: float) -> dict:
    return make_issue(
        "test_coverage",
        f"src/{name}.py",
        "untested_module",
        tier=3,
        confidence="high",
        summary="Synthetic owner has no direct mapping",
        detail={"kind": "untested_module", "loc": 40, "loc_weight": weight},
    )


@pytest.fixture
def scan_fixture(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skipped = _issue("skipped_owner", 2.0)
    active = _issue("active_owner", 3.0)
    for name in ("skipped_owner", "active_owner"):
        owner = tmp_path / "src" / f"{name}.py"
        owner.parent.mkdir(exist_ok=True)
        owner.write_text("def owner():\n    return 1\n")
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    runtime = workflow.ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_dir / "state.json",
        state=empty_state(),
        path=tmp_path,
        config={"ignore": [], "needs_rescan": False},
        settings=ConfigView.from_mapping({"ignore": [], "needs_rescan": False}),
        lang=make_lang_run(PythonConfig()),
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
    plan = empty_plan()
    plan["queue_order"] = [active["id"]]
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        yield runtime, plan, skipped, active


def run_merge(runtime, plan, skipped, active):
    plan_path = runtime.state_path.parent / "plan.json"
    save_plan(plan, plan_path)
    result = workflow.merge_scan_results(
        runtime,
        [skipped, active],
        {"test_coverage": 10},
        {"total_files": 2},
    )
    return result, load_plan(plan_path)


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
