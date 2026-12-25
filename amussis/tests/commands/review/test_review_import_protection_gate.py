"""Command-level gate: a corrupt protection record refuses ``review --import``.

``review --import`` writes state: every open holistic issue the new payload no
longer mentions is moved to ``auto_resolved`` unless it is named in
``preserve_open_issue_ids``. That set comes from the plan's protection record
as embedded in the locked state document, so the record is an enforcement
input, not a display hint. An unreadable one must refuse the command from
inside the mutator: the refusal precedes the save, so the persisted payload
stays byte-identical.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.app.commands.review.importing import cmd as import_cmd_mod
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.file_lock import exclusive_file_lock
from amussis.engine._plan.triage.protection import EPIC_TRIAGE_META_CORRUPT_KEY
from amussis.engine.plan_state import empty_plan, load_plan, save_plan

_DIMENSION = "design_coherence"

def _held_issue() -> dict:
    """An open holistic review issue the user protected, as state stores it."""
    return state_mod.make_issue(
        "review",
        "",
        f"holistic::{_DIMENSION}::held",
        tier=2,
        confidence="high",
        summary="held issue the user does not want auto-resolved",
        detail={"holistic": True, "dimension": _DIMENSION},
    )

def _write_state(state_file: Path, issue: dict) -> None:
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    state["work_items"][issue["id"]] = issue
    state_mod.save_state(state, state_file)

def _write_payload(payload_file: Path) -> None:
    """A re-import that covers the dimension but omits the held issue."""
    payload_file.write_text(
        json.dumps(
            {
                "issues": [
                    {
                        "dimension": _DIMENSION,
                        "identifier": "fresh",
                        "summary": "a different defect the new review reports",
                        "confidence": "high",
                        "suggestion": "fix the reported defect",
                        "related_files": ["src/example.py"],
                        "evidence": ["src/example.py:1 shows the defect"],
                    }
                ]
            }
        )
    )

def _plan_with_protection(held_id: str, meta: object) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [held_id]
    plan["epic_triage_meta"] = meta
    return plan

def _seed(tmp_path: Path, plan: dict) -> tuple[Path, Path, dict]:
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    held = _held_issue()
    _write_state(state_file, held)
    save_plan(plan, plan_file)
    payload_file = tmp_path / "review.json"
    _write_payload(payload_file)
    return state_file, payload_file, held

def _run_import(payload_file: Path, state_file: Path) -> None:
    import_cmd_mod.do_import(
        str(payload_file),
        state_mod.load_state(state_file),
        SimpleNamespace(name="python"),
        state_file,
    )

def _assert_refused_without_write(tmp_path: Path, plan: dict) -> None:
    state_file, payload_file, held = _seed(tmp_path, plan)
    before = state_file.read_bytes()

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _run_import(payload_file, state_file)

    assert "protected_review_issue_ids" in str(excinfo.value)
    assert state_file.read_bytes() == before
    persisted = state_mod.load_state(state_file)
    assert persisted["work_items"][held["id"]]["status"] == "open"

def test_import_refuses_on_corrupt_protection_record(tmp_path: Path) -> None:
    held = _held_issue()
    plan = _plan_with_protection(
        held["id"], {"protected_review_issue_ids": 5}
    )

    _assert_refused_without_write(tmp_path, plan)

def test_import_refuses_on_top_level_corruption_marker(tmp_path: Path) -> None:
    held = _held_issue()
    plan = _plan_with_protection(held["id"], {})
    plan[EPIC_TRIAGE_META_CORRUPT_KEY] = "list"

    _assert_refused_without_write(tmp_path, plan)

def test_import_preserves_held_issue_on_well_formed_record(tmp_path: Path) -> None:
    held = _held_issue()
    plan = _plan_with_protection(
        held["id"], {"protected_review_issue_ids": [held["id"]]}
    )
    state_file, payload_file, held = _seed(tmp_path, plan)

    _run_import(payload_file, state_file)

    persisted = state_mod.load_state(state_file)
    assert any(
        issue_id.endswith("::holistic::design_coherence::fresh")
        for issue_id in persisted["work_items"]
    )
    assert persisted["work_items"][held["id"]]["status"] == "open"
    meta = load_plan(tmp_path / "plan.json")["epic_triage_meta"]
    assert meta["protected_review_issue_ids"] == [held["id"]]

def test_import_refuses_on_corrupt_record_in_inert_plan(tmp_path: Path) -> None:
    """The corruption check outranks the "is there anything queued" question.

    An inert plan (nothing in ``queue_order``/``overrides``/``clusters``) is
    where the liveness short-circuit used to skip the record entirely, so the
    unknown record has to be classified before that short-circuit applies.
    """
    held = _held_issue()
    plan = _plan_with_protection(
        held["id"], {"protected_review_issue_ids": 5}
    )
    plan["queue_order"] = []

    _assert_refused_without_write(tmp_path, plan)

def test_import_honors_a_protect_that_lands_while_it_waits_for_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``plan protect`` committing between the first plan read and the write.

    The import used to read the protection record before the locked state door
    and hand the fixed set to the mutator, so a protect landing while the
    import waited for the lock was invisible and the import auto-resolved the
    issue the user had just pinned. Inside the door the document is locked, so
    its embedded plan is the only source for the set.
    """
    held = _held_issue()
    plan = _plan_with_protection(held["id"], {"protected_review_issue_ids": []})
    plan["queue_order"] = []
    state_file, payload_file, held = _seed(tmp_path, plan)

    lock_path = state_file.with_suffix(".json.lock")
    lock_held = threading.Event()
    release_lock = threading.Event()

    def _hold_lock() -> None:
        with exclusive_file_lock(lock_path, timeout=30.0, label="state"):
            lock_held.set()
            release_lock.wait(timeout=60.0)

    holder = threading.Thread(target=_hold_lock, daemon=True)
    holder.start()
    assert lock_held.wait(timeout=30.0)

    at_door = threading.Event()
    proceed = threading.Event()
    real_persist = import_cmd_mod._persist_import_state

    def _persist_after_signal(**kwargs):
        at_door.set()
        assert proceed.wait(timeout=60.0)
        return real_persist(**kwargs)

    monkeypatch.setattr(import_cmd_mod, "_persist_import_state", _persist_after_signal)

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(_run_import, payload_file, state_file)
    try:
        assert at_door.wait(timeout=30.0)

        # ``plan protect`` commits through the same unified-document lock.
        # The holder owns that lock, so this is the write its transaction
        # performs; the import cannot see it until it enters the door.
        document = state_mod.load_state(state_file)
        document["plan"]["epic_triage_meta"]["protected_review_issue_ids"] = [
            held["id"]
        ]
        state_mod.save_state(document, state_file)
    finally:
        proceed.set()
        release_lock.set()
        pool.shutdown(wait=True)
        holder.join(timeout=60.0)

    future.result(timeout=60.0)

    persisted = state_mod.load_state(state_file)
    assert persisted["work_items"][held["id"]]["status"] == "open"


def test_inert_plan_still_spares_the_held_issue(tmp_path: Path) -> None:
    """A plan whose only content is the record must still spare its ids.

    ``has_living_plan`` answers "does this plan have queue, overrides or
    clusters" — not "does it hold protected ids". A plan holding nothing but
    ``protected_review_issue_ids`` is inert by that definition, and treating
    the record as empty resolved exactly the issues the user pinned. Measured
    before the fix: the held issue came back ``fixed``.
    """
    held = _held_issue()
    plan = _plan_with_protection(
        held["id"], {"protected_review_issue_ids": [held["id"]]}
    )
    plan["queue_order"] = []
    state_file, payload_file, held = _seed(tmp_path, plan)

    _run_import(payload_file, state_file)

    persisted = json.loads(state_file.read_text())
    assert persisted["work_items"][held["id"]]["status"] == "open"
