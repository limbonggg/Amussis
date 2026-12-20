"""Primary state/plan reads are bounded, and a stale JSON mirror is visible.

The backup path always read documents under the shared byte cap, but the
primary loaders used an unbounded ``read_text``: a multi-GB or hostile
document was materialized before parsing. The SQLite store is authoritative
when present, and its best-effort JSON mirror could silently disagree - the
next load takes the db, and deleting the db would regress to the stale copy.
"""

from __future__ import annotations

import json

from amussis.base.discovery import backup_rotation
from amussis.engine._state import persistence, sqlite_store, sqlite_support
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine._plan import persistence as plan_persistence
from amussis.engine._plan.schema import PLAN_VERSION


def _oversize(tmp_path, filename: str, document: dict) -> str:
    payload = json.dumps(document)
    assert len(payload.encode("utf-8")) > 64
    (tmp_path / filename).write_text(payload, encoding="utf-8")
    return payload


def test_oversized_state_primary_is_refused_not_materialized(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 64)
    _oversize(
        tmp_path,
        "state.json",
        {
            "version": CURRENT_VERSION,
            "work_items": {"smells::a.py::eval_exec": {"status": "open"}},
        },
    )

    loaded = persistence.load_state(tmp_path / "state.json")

    assert "smells::a.py::eval_exec" not in (loaded.get("work_items") or {})
    # The refusal is a named ValueError, so the corruption message says why.
    assert "DocumentTooLargeError" in capsys.readouterr().err


def test_oversized_plan_primary_is_refused_not_materialized(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 64)
    _oversize(
        tmp_path,
        "plan.json",
        {
            "version": PLAN_VERSION,
            "queue_order": ["smells::a.py::eval_exec"],
            "strategy_summary": "padding keeps the document above the test cap",
        },
    )

    status = plan_persistence.resolve_plan_load_status(tmp_path / "plan.json")

    queue_order = (status.plan or {}).get("queue_order") or []
    assert "smells::a.py::eval_exec" not in queue_order
    assert status.degraded is True


def test_deeply_nested_mirror_cannot_fail_the_load(tmp_path, capsys):
    """A crafted mirror must degrade to a warning, never to an empty load.

    ``json.loads`` raises RecursionError on deep nesting; if that escapes the
    mirror check it looks like primary corruption and the valid SQLite store
    is discarded.
    """
    state_path = tmp_path / "state.json"
    # 100k nesting is where json's scanner raises RecursionError.
    state_path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    db_state = {
        "version": CURRENT_VERSION,
        "work_items": {"smells::a.py::eval_exec": {"status": "open"}},
    }
    db_path = sqlite_store.state_db_path(state_path)
    sqlite_store.save_state_sqlite(
        db_path, db_state, content_sha256=sqlite_support.state_content_sha256(db_state)
    )

    loaded = persistence.load_state(state_path)

    assert "smells::a.py::eval_exec" in (loaded.get("work_items") or {})
    assert "mirror disagrees" in capsys.readouterr().err


def test_diverging_json_mirror_is_reported(tmp_path, capsys):
    state_path = tmp_path / "state.json"
    mirror_state = {"version": CURRENT_VERSION, "work_items": {}}
    db_state = {
        "version": CURRENT_VERSION,
        "work_items": {"smells::a.py::eval_exec": {"status": "open"}},
    }
    state_path.write_text(json.dumps(mirror_state), encoding="utf-8")
    db_path = sqlite_store.state_db_path(state_path)
    sqlite_store.save_state_sqlite(
        db_path, db_state, content_sha256=sqlite_support.state_content_sha256(db_state)
    )

    loaded = persistence.load_state(state_path)

    assert "smells::a.py::eval_exec" in (loaded.get("work_items") or {})
    assert "mirror disagrees" in capsys.readouterr().err
