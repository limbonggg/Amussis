"""Contract tests for the state/plan write doors (D2, D4, D5).

Three properties, each one a defect that shipped silently:

* **D2 — the mutator's returned document is the one that persists.** A mutator
  that rebuilt the document had its work dropped on the floor: the door saved
  the object it had loaded and the command still exited 0.
* **D4 — a mutation that changes nothing does not write.** The write was a
  no-op that also rotated ``state.json.bak`` off the copy worth keeping.
* **D5 — the transaction rollback writes durably.** A rollback is the last
  chance to restore a consistent file; a torn one leaves neither document
  readable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.engine._plan.persistence import (
    load_plan,
    mutate_plan,
    save_plan,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state import persistence as state_persistence
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    mutate_state_and_plan,
    save_state,
)
from amussis.engine._state.schema import empty_state

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _item(item_id: str) -> dict:
    return {
        "id": item_id,
        "detector": "unused_import",
        "tier": 2,
        "status": "open",
        "file": "a.py",
        "confidence": "high",
        "summary": "s",
    }


def _seed_state(path: Path) -> None:
    state = empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 1
    save_state(state, path)


def _seed_plan(path: Path) -> None:
    save_plan(empty_plan(), path)


# ---------------------------------------------------------------------------
# D2 — a returned document is the document that persists
# ---------------------------------------------------------------------------


class TestMutateStateAdoptsTheReturnedDocument:
    def test_rebuilt_document_reaches_disk(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        def _rebuild(state):
            rebuilt = empty_state()
            rebuilt["scan_count"] = 42
            rebuilt["work_items"] = {"rebuilt::1": _item("rebuilt::1")}
            return rebuilt

        result = mutate_state(_rebuild, state_path)

        # The caller still gets its return value back untouched...
        assert isinstance(result, dict)
        assert result["scan_count"] == 42
        # ...and that document — not the one that was loaded — is on disk.
        on_disk = load_state(state_path)
        assert on_disk["scan_count"] == 42
        assert set(on_disk["work_items"]) == {"rebuilt::1"}

    def test_in_place_mutation_still_persists_when_mutator_returns_none(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        def _mutate_in_place(state) -> None:
            state["work_items"]["inplace::1"] = _item("inplace::1")
            return None

        assert mutate_state(_mutate_in_place, state_path) is None
        assert set(load_state(state_path)["work_items"]) == {"inplace::1"}

    def test_non_dict_return_value_still_persists_the_loaded_document(
        self, tmp_path: Path
    ) -> None:
        """Returning a summary (count, tuple, dataclass) is not a replace."""
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        def _count(state) -> int:
            state["work_items"]["counted::1"] = _item("counted::1")
            return len(state["work_items"])

        assert mutate_state(_count, state_path) == 1
        assert set(load_state(state_path)["work_items"]) == {"counted::1"}

    def test_dict_that_is_not_a_state_document_is_refused(self, tmp_path: Path) -> None:
        """A stray dict must raise, not wipe the file.

        ``ensure_state_defaults`` would happily fill in a stray dict and write
        an empty document over a populated one, so the door has to say no.
        """
        state_path = tmp_path / "state.json"
        _seed_state(state_path)
        before = state_path.read_text(encoding="utf-8")

        with pytest.raises(TypeError, match="not a state document"):
            mutate_state(lambda state: {"changed": True}, state_path)

        assert state_path.read_text(encoding="utf-8") == before


class TestMutatePlanAdoptsTheReturnedDocument:
    def test_rebuilt_plan_reaches_disk(self, tmp_path: Path) -> None:
        plan_path = tmp_path / "plan.json"
        _seed_plan(plan_path)

        def _rebuild(plan):
            rebuilt = empty_plan()
            rebuilt["queue_order"] = ["rebuilt::1"]
            return rebuilt

        mutate_plan(_rebuild, plan_path)

        assert load_plan(plan_path)["queue_order"] == ["rebuilt::1"]

    def test_in_place_mutation_still_persists_when_mutator_returns_a_count(
        self, tmp_path: Path
    ) -> None:
        plan_path = tmp_path / "plan.json"
        _seed_plan(plan_path)

        def _purge(plan) -> int:
            plan["queue_order"] = ["inplace::1"]
            return 1

        assert mutate_plan(_purge, plan_path) == 1
        assert load_plan(plan_path)["queue_order"] == ["inplace::1"]

    def test_dict_that_is_not_a_plan_document_is_refused(self, tmp_path: Path) -> None:
        plan_path = tmp_path / "plan.json"
        _seed_plan(plan_path)
        before = plan_path.read_text(encoding="utf-8")

        with pytest.raises(TypeError, match="not a plan document"):
            mutate_plan(lambda plan: {"removed": 3}, plan_path)

        assert plan_path.read_text(encoding="utf-8") == before


# ---------------------------------------------------------------------------
# D4 — no write when nothing changed
# ---------------------------------------------------------------------------


class TestMutateStateSkipsNoOpWrites:
    def test_unchanged_document_is_not_rewritten(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)
        before = state_path.read_text(encoding="utf-8")
        backup = tmp_path / "state.json.bak"
        assert not backup.exists()

        assert mutate_state(lambda state: None, state_path) is None

        assert state_path.read_text(encoding="utf-8") == before
        # The write would also have rotated the backup off the copy worth
        # keeping, so "no backup" is the observable proof that nothing wrote.
        assert not backup.exists()

    def test_a_real_change_is_still_written(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        mutate_state(lambda state: state.__setitem__("scan_count", 7), state_path)

        assert load_state(state_path)["scan_count"] == 7
        assert (tmp_path / "state.json.bak").exists()


# ---------------------------------------------------------------------------
# D5 — rollback is durable
# ---------------------------------------------------------------------------


class TestTransactionRollbackIsDurable:
    def test_rollback_writes_with_durable_true(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state_path = tmp_path / "state.json"
        plan_path = tmp_path / "plan.json"
        _seed_state(state_path)
        _seed_plan(plan_path)
        state_before = state_path.read_text(encoding="utf-8")

        writes: list[tuple[str, bool]] = []
        real_safe_write_text = state_persistence.safe_write_text

        def _recording_safe_write_text(filepath, content, *, durable=False):
            writes.append((Path(filepath).name, durable))
            return real_safe_write_text(filepath, content, durable=durable)

        def _fail_plan_write(*_args, **_kwargs):
            raise OSError("plan write failed")

        monkeypatch.setattr(
            state_persistence, "safe_write_text", _recording_safe_write_text
        )
        monkeypatch.setattr(state_persistence, "save_plan_state", _fail_plan_write)

        def _mutate(state, plan) -> None:
            state["scan_count"] = 99
            plan["queue_order"] = ["doomed::1"]

        with pytest.raises(OSError, match="plan write failed"):
            mutate_state_and_plan(_mutate, state_path, plan_path=plan_path)

        # Forward state write, then the rollback of state.json and plan.json.
        assert writes == [
            ("state.json", True),
            ("state.json", True),
            ("plan.json", True),
        ]
        assert state_path.read_text(encoding="utf-8") == state_before
