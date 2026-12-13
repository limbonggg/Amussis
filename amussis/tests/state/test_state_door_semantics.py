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

from amussis.engine._state import persistence as state_persistence

from pathlib import Path

import pytest

from amussis.engine._plan.persistence import (
    load_plan,
    mutate_plan,
    save_plan,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    mutate_state_and_plan,
    save_state,
)
from amussis.engine.contracts.state_reads import scan_count_for_lang
from amussis.engine._state.schema import empty_state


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

        assert isinstance(result, dict)
        assert scan_count_for_lang(result) == 42
        on_disk = load_state(state_path)
        assert on_disk["scan_metadata"]["unknown"]["scan_count"] == 42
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


class TestMutateStateSkipsNoOpWrites:
    def test_unchanged_document_is_not_rewritten(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)
        before = state_path.read_text(encoding="utf-8")
        backup = tmp_path / "state.json.bak"
        assert not backup.exists()

        assert mutate_state(lambda state: None, state_path) is None

        assert state_path.read_text(encoding="utf-8") == before
        assert not backup.exists()

    def test_a_real_change_is_still_written(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        mutate_state(lambda state: state.__setitem__("scan_count", 7), state_path)

        assert load_state(state_path)["scan_metadata"]["unknown"]["scan_count"] == 7
        assert (tmp_path / "state.json.bak").exists()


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
            state["work_items"]["demo::1"] = _item("demo::1")
            plan["queue_order"] = ["doomed::1"]

        with pytest.raises(OSError, match="plan write failed"):
            mutate_state_and_plan(_mutate, state_path, plan_path=plan_path)

        assert writes == [
            ("state.json", True),
            ("state.json", True),
            ("plan.json", True),
        ]
        assert state_path.read_text(encoding="utf-8") == state_before


class TestMixedTransactionRotation:
    def test_rotate_backup_false_suppresses_both_rotations(
        self, tmp_path: Path
    ) -> None:
        """``mutate_state_and_plan`` accepts the same rotation switch as its
        single-file doors so a stage that already saved the plan once keeps
        one ``.bak`` per file, not one per write."""
        state_path = tmp_path / "state.json"
        plan_path = tmp_path / "plan.json"
        _seed_state(state_path)
        _seed_state(state_path)
        _seed_plan(plan_path)
        _seed_plan(plan_path)
        # The second seed of each file rotated a backup into place.
        state_backup = tmp_path / "state.json.bak"
        plan_backup = tmp_path / "plan.json.bak"
        state_backup_bytes = state_backup.read_bytes()
        plan_backup_bytes = plan_backup.read_bytes()

        def _mutate(state, plan) -> None:
            state["work_items"]["demo::1"] = _item("demo::1")
            plan["queue_order"] = ["doomed::1"]

        mutate_state_and_plan(
            _mutate, state_path, plan_path=plan_path, rotate_backup=False
        )

        assert state_backup.read_bytes() == state_backup_bytes
        assert plan_backup.read_bytes() == plan_backup_bytes
        # The primary writes still landed.
        assert "demo::1" in load_state(state_path)["work_items"]

    def test_rotate_backup_defaults_to_one_rotation_per_file(
        self, tmp_path: Path
    ) -> None:
        state_path = tmp_path / "state.json"
        plan_path = tmp_path / "plan.json"
        _seed_state(state_path)
        _seed_plan(plan_path)

        def _mutate(state, plan) -> None:
            state["work_items"]["demo::1"] = _item("demo::1")
            plan["queue_order"] = ["doomed::1"]

        mutate_state_and_plan(_mutate, state_path, plan_path=plan_path)

        assert (tmp_path / "state.json.bak").exists()
        assert (tmp_path / "plan.json.bak").exists()


class TestStatsFreshDoor:
    """The stats pipeline runs once per document per transaction."""

    def test_stats_fresh_skips_only_the_recompute(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        import amussis.engine._scoring.state_integration as scoring

        state_path = tmp_path / "state.json"
        state = empty_state()
        state["last_scan"] = "2026-03-01T00:00:00+00:00"
        state["scan_count"] = 1
        state["work_items"] = {"a::1": _item("a::1")}
        save_state(state, state_path)

        calls: list[int] = []
        real = scoring.recompute_stats

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(scoring, "recompute_stats", counting)

        def mutator(doc) -> None:
            scoring.recompute_stats(doc, scan_path=doc.get("scan_path"))
            save_state(doc, state_path, stats_fresh=True)
            save_state(doc, state_path, rotate_backup=False, stats_fresh=True)

        mutate_state(mutator, state_path, stats_fresh=True)

        # One explicit recompute; both raw saves and the door's final write
        # trusted it instead of recomputing again.
        assert len(calls) == 1
        fresh_bytes = state_path.read_text(encoding="utf-8")

        # The same document through the full pipeline serializes identically:
        # skipping the recompute cannot have left stale scores behind.
        mutate_state(lambda _doc: None, state_path)
        assert state_path.read_text(encoding="utf-8") == fresh_bytes

    def test_stats_fresh_still_validates_invariants(self, tmp_path: Path) -> None:
        state_path = tmp_path / "state.json"
        _seed_state(state_path)

        def mutator(doc) -> None:
            doc["work_items"]["broken::1"] = {"id": "broken::1", "status": "open"}

        with pytest.raises(ValueError):
            mutate_state(mutator, state_path, stats_fresh=True)
