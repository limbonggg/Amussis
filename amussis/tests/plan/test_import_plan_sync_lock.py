"""The post-import plan sync must hold the plan lock across its read-modify-write.

``sync_plan_after_import`` loads ``plan.json``, applies import-driven mutations
and saves it back. Without a lock a concurrent writer that lands inside that
window is silently overwritten by the stale document the sync loaded.
"""

from __future__ import annotations

import os
import contextvars
import threading
from types import SimpleNamespace

import pytest

import amussis.app.commands.review.importing.plan_sync as plan_sync_mod
from amussis.engine._plan.persistence import (
    load_plan,
    mutate_plan,
    plan_lock,
    save_plan,
)
from amussis.engine._plan.schema import empty_plan

def _no_changes(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(changes=False, injected=[], pruned=[], **kwargs)

def _import_result() -> SimpleNamespace:
    return SimpleNamespace(
        new_ids={"review::new"},
        added_to_queue=["review::new"],
        stale_pruned_from_queue=[],
        triage_injected=False,
        triage_injected_ids=[],
        triage_deferred=False,
    )

def _patch_import_sync(
    monkeypatch: pytest.MonkeyPatch,
    plan_path,
    *,
    append_log_entry=None,
) -> None:
    """Stub everything around the load/mutate/save window under test."""
    monkeypatch.setattr(plan_sync_mod, "plan_path_for_state", lambda _path: plan_path)
    monkeypatch.setattr(plan_sync_mod, "live_planned_queue_empty", lambda _plan: False)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda *_args, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda *_args, **_kwargs: _import_result(),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "append_log_entry",
        append_log_entry or (lambda *_args, **_kwargs: None),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "append_progression_event",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "maybe_append_entered_planning",
        lambda *_args, **_kwargs: None,
    )

def _seed_plan(tmp_path):
    plan_path = tmp_path / "plan.json"
    plan = empty_plan()
    plan["queue_order"] = ["review::a.py::issue-1"]
    save_plan(plan, plan_path)
    return plan_path

def _sync(tmp_path) -> plan_sync_mod.PlanImportSyncOutcome:
    return plan_sync_mod.sync_plan_after_import(
        state={"scan_count": 1},
        diff={"new": 1, "reopened": 0, "auto_resolved": 0},
        assessment_mode="issues_only",
        request=plan_sync_mod.PlanImportSyncRequest(state_file=tmp_path / "state.json"),
    )

def test_plan_sync_holds_the_lock_across_load_and_save(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """The load and the save must both run inside the same held lock.

    ``plan_lock`` is a non-reentrant ``flock``, so a second acquisition from the
    same frame only fails while the lock is held: that is the probe.
    """
    plan_path = _seed_plan(tmp_path)
    _patch_import_sync(monkeypatch, plan_path)

    probes: dict[str, bool] = {}

    def _lock_is_held() -> bool:
        try:
            with plan_lock(plan_path, timeout=0.0):
                return False
        except TimeoutError:
            return True

    real_load = plan_sync_mod.load_plan
    real_save = plan_sync_mod.save_plan

    def _load(path=None):
        probes["load"] = _lock_is_held()
        return real_load(path)

    def _save(current, path=None):
        probes["save"] = _lock_is_held()
        return real_save(current, path)

    monkeypatch.setattr(plan_sync_mod, "load_plan", _load)
    monkeypatch.setattr(plan_sync_mod, "save_plan", _save)

    outcome = _sync(tmp_path)

    assert outcome.status == "synced"
    assert probes == {"load": True, "save": True}
    assert load_plan(plan_path)["queue_order"] == ["review::a.py::issue-1"]

def test_a_contended_plan_lock_degrades_the_sync_instead_of_crashing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    capsys,
) -> None:
    """A held lock must not take the import down with it.

    ``plan_lock`` raises ``TimeoutError``, which is an ``OSError`` and therefore
    already inside ``PLAN_LOAD_EXCEPTIONS``, so ``sync_plan_after_import``
    reports ``degraded`` and the import that already committed state still
    finishes. The plan file is left exactly as the other holder wrote it.
    """
    plan_path = _seed_plan(tmp_path)
    _patch_import_sync(monkeypatch, plan_path)
    real_plan_lock = plan_sync_mod.plan_lock
    monkeypatch.setattr(
        plan_sync_mod,
        "plan_lock",
        lambda path=None: real_plan_lock(path, timeout=0.2),
    )

    with plan_lock(plan_path, timeout=5.0):
        outcome = _sync(tmp_path)

    assert outcome.status == "degraded"
    assert outcome.message is not None and "lock" in outcome.message
    assert "Plan sync degraded" in capsys.readouterr().out
    # The lock must not be stranded by the failed acquisition.
    with plan_lock(plan_path, timeout=1.0):
        pass
    assert load_plan(plan_path)["queue_order"] == ["review::a.py::issue-1"]

def test_a_concurrent_writer_is_not_lost(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """A write that lands mid-sync must survive the sync's own save."""
    plan_path = _seed_plan(tmp_path)

    at_save_window = threading.Event()
    release_sync = threading.Event()

    def _append_log_entry(*_args, **_kwargs) -> None:
        # Runs under the lock, after the plan was loaded and mutated.
        at_save_window.set()
        assert release_sync.wait(10), "the sync was never released"

    _patch_import_sync(monkeypatch, plan_path, append_log_entry=_append_log_entry)

    failures: list[BaseException] = []

    def run_sync() -> None:
        try:
            _sync(tmp_path)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            failures.append(exc)

    writer_done = threading.Event()

    def run_writer() -> None:
        try:
            mutate_plan(
                lambda current: current["queue_order"].append("review::concurrent"),
                plan_path,
                timeout=10.0,
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            failures.append(exc)
        finally:
            writer_done.set()

    sync_thread = threading.Thread(
        target=contextvars.copy_context().run, args=(run_sync,), name="plan-sync"
    )
    sync_thread.start()
    assert at_save_window.wait(10), "the sync never reached its save window"

    writer_thread = threading.Thread(
        target=contextvars.copy_context().run,
        args=(run_writer,),
        name="concurrent-writer",
    )
    writer_thread.start()
    # A locked sync blocks the writer here; an unlocked one lets the writer
    # save immediately and then overwrites it with the stale document.
    assert not writer_done.wait(0.5), "the concurrent writer did not wait for the lock"

    release_sync.set()
    sync_thread.join(10)
    writer_thread.join(10)

    assert not failures, failures
    assert not sync_thread.is_alive() and not writer_thread.is_alive()
    final = load_plan(plan_path)
    assert "review::concurrent" in final["queue_order"], (
        "a concurrent writer's update was lost: " f"{final['queue_order']}"
    )


def test_a_plan_deleted_inside_the_lock_is_not_resurrected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """A plan removed after the cheap gate must not be re-created empty.

    The liveness check is repeated inside ``plan_lock``. Without the in-lock
    re-check, a plan deleted between the gate and the acquisition is loaded as
    ``empty_plan()`` and saved back, resurrecting a file the user just removed.
    """
    plan_path = _seed_plan(tmp_path)
    _patch_import_sync(monkeypatch, plan_path)
    real_plan_lock = plan_sync_mod.plan_lock

    def _delete_then_lock(path=None, **kwargs):
        os.unlink(plan_path)
        return real_plan_lock(path, **kwargs)

    monkeypatch.setattr(plan_sync_mod, "plan_lock", _delete_then_lock)

    outcome = _sync(tmp_path)

    assert outcome.status == "skipped"
    assert not plan_path.exists()
