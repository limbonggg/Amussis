"""Deferred recovery contracts for preview-driven state write doors.

A locked mutation that supplies ``preview_loader`` must let the mutator refuse
before any recovery, quarantine, backup rotation, legacy-plan archive, or
sibling rotation touches disk. Only a successful mutation may invoke the real
recovery loader and commit the already-mutated preview.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
)
from amussis.engine._plan.schema import PLAN_VERSION
from amussis.engine._state import state_consolidation
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    mutate_state_and_plan,
)
from amussis.engine._state.persistence_read_only import (
    load_state_preview,
    load_state_preview_for_mutation,
)
from amussis.engine._state.schema import CURRENT_VERSION, empty_state
from amussis.engine._state.sqlite_store import save_state_sqlite, state_db_path
from amussis.engine.contracts.issues import ensure_work_item_semantics
from amussis.engine.plan_state import empty_plan
from amussis.engine.state_api import (
    load_state_preview_for_mutation as api_load_state_preview_for_mutation,
)
from amussis.engine.state_api import state_file_lock

_FIXED_TIME = "2025-01-01T00:00:00+00:00"
_LOCK_BYTES = b"pre-existing-lock-sidecar"


def _item(
    fid: str,
    *,
    file: str = "pkg/a.py",
    status: str = "open",
    tier: int | str = 1,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": fid,
        "detector": "unused",
        "file": file,
        "tier": tier,
        "confidence": "high",
        "summary": "finding",
        "detail": {},
        "status": status,
        "note": None,
        "first_seen": _FIXED_TIME,
        "last_seen": _FIXED_TIME,
        "resolved_at": None,
        "reopen_count": 0,
    }
    ensure_work_item_semantics(item)
    return item


def _plan(
    *, queue: list[str] | None = None, version: int = PLAN_VERSION
) -> dict[str, Any]:
    plan = empty_plan()
    plan["version"] = version
    plan["created"] = _FIXED_TIME
    plan["updated"] = _FIXED_TIME
    plan["queue_order"] = list(queue or [])
    return plan


def _state(
    *,
    items: list[dict[str, Any]] | None = None,
    plan: dict[str, Any] | None = None,
    version: int = CURRENT_VERSION,
    include_plan: bool = True,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = empty_state()
    state["version"] = version
    state["created"] = _FIXED_TIME
    state["work_items"] = {item["id"]: item for item in (items or [])}
    state["issues"] = state["work_items"]
    if include_plan:
        state["plan"] = _plan() if plan is None else plan
    else:
        state.pop("plan", None)
    if stats is not None:
        state["stats"] = stats
    return state


def _write_json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _snapshot(root: Path) -> dict[str, tuple[str, bytes | str | None]]:
    entries: dict[str, tuple[str, bytes | str | None]] = {}
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in sorted([*dirs, *files]):
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                entries[relative] = ("link", os.readlink(path))
            elif path.is_dir():
                entries[relative] = ("dir", None)
            else:
                entries[relative] = ("file", path.read_bytes())
    return entries


def _checkpoint_and_remove_sidecars(db_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def _set_pragma(db_path: Path, pragma: str, value: int) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(f"PRAGMA {pragma} = {value}")


def _scramble_owned_pages(db_path: Path) -> None:
    _checkpoint_and_remove_sidecars(db_path)
    raw = bytearray(db_path.read_bytes())
    assert len(raw) > 4096
    raw[4096:] = b"\xab" * (len(raw) - 4096)
    db_path.write_bytes(bytes(raw))


def _lock_path(state_file: Path) -> Path:
    return state_file.with_suffix(".json.lock")


def _seed_recovery_layout(
    tmp_path: Path,
    *,
    primary: str,
    with_sibling: bool = True,
) -> tuple[Path, Path, Path, bytes, bytes, bytes]:
    """Create a recoverable layout and return paths plus original bytes.

    Returns ``(state_file, backup_path, sibling_path, primary_bytes,
    backup_bytes, sibling_bytes)``. ``primary`` is ``"corrupt"`` or
    ``"repairable"``.
    """
    root = tmp_path / "project"
    state_file = root / ".amussis" / "state.json"
    backup_path = state_file.with_name("state.json.bak")
    sibling_path = state_file.with_name("state-python.json")
    target = _item("unused::pkg/a.py::target")
    if primary == "corrupt":
        _write_json(
            backup_path,
            _state(items=[target], plan=_plan(queue=[target["id"]])),
        )
        state_file.parent.mkdir(parents=True, exist_ok=True)
        primary_bytes = b'{"version": 7, "broken": '
        state_file.write_bytes(primary_bytes)
    elif primary == "repairable":
        backup = _state(
            items=[_item("unused::pkg/a.py::backup")],
            plan=_plan(),
        )
        _write_json(backup_path, backup)
        repaired = _item("unused::pkg/a.py::repair")
        repaired["tier"] = "2"
        document = _state()
        document["work_items"] = {"wrong": repaired}
        document["issues"] = document["work_items"]
        _write_json(state_file, document)
        primary_bytes = state_file.read_bytes()
    else:
        raise AssertionError(primary)
    if with_sibling:
        _write_json(
            sibling_path,
            _state(items=[_item("unused::pkg/b.py::sibling")], plan=_plan()),
        )
        sibling_bytes = sibling_path.read_bytes()
    else:
        sibling_bytes = b""
    backup_bytes = backup_path.read_bytes()
    return (
        state_file,
        backup_path,
        sibling_path,
        primary_bytes,
        backup_bytes,
        sibling_bytes,
    )


class TestPreviewRefusalLeavesRecoveryUntouched:
    @pytest.mark.parametrize("primary", ["corrupt", "repairable"])
    def test_mutate_state_refusal_leaves_layout_byte_identical(
        self, tmp_path: Path, primary: str
    ) -> None:
        (
            state_file,
            backup_path,
            sibling_path,
            primary_bytes,
            backup_bytes,
            sibling_bytes,
        ) = _seed_recovery_layout(tmp_path, primary=primary)
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        root = tmp_path / "project"
        before = _snapshot(root)
        seen: dict[str, Any] = {}

        def _refuse(state: dict[str, Any]) -> None:
            seen["items"] = set(state["work_items"])
            state["scan_count"] = 123
            raise RuntimeError("locked revalidation refused")

        with pytest.raises(RuntimeError, match="locked revalidation refused"):
            mutate_state(
                _refuse,
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        assert _snapshot(root) == before
        assert lock_path.read_bytes() == _LOCK_BYTES
        assert state_file.read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        assert sibling_path.read_bytes() == sibling_bytes
        assert not list(state_file.parent.glob("state.json.corrupted*"))
        assert not list(state_file.parent.glob("state-python.json.*"))
        expected = (
            {"unused::pkg/a.py::target", "unused::pkg/b.py::sibling"}
            if primary == "corrupt"
            else {"unused::pkg/a.py::repair", "unused::pkg/b.py::sibling"}
        )
        assert seen["items"] == expected

    def test_refusal_keeps_a_newly_created_lock_sidecar(self, tmp_path: Path) -> None:
        state_file, backup_path, _, primary_bytes, backup_bytes, _ = (
            _seed_recovery_layout(tmp_path, primary="corrupt", with_sibling=False)
        )
        root = tmp_path / "project"
        before = _snapshot(root)

        with pytest.raises(RuntimeError, match="refused"):
            mutate_state(
                lambda _state: (_ for _ in ()).throw(RuntimeError("refused")),
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        after = _snapshot(root)
        lock_relative = _lock_path(state_file).relative_to(root).as_posix()
        assert set(after) - set(before) == {lock_relative}
        for path, entry in before.items():
            assert after[path] == entry
        assert _lock_path(state_file).exists()
        assert state_file.read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        assert not list(state_file.parent.glob("state.json.corrupted*"))

    def test_invalid_mutator_results_do_not_trigger_recovery(self, tmp_path: Path) -> None:
        state_file, _, _, _, _, _ = _seed_recovery_layout(
            tmp_path, primary="corrupt"
        )
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        root = tmp_path / "project"
        before = _snapshot(root)

        with pytest.raises(TypeError, match="not a state document"):
            mutate_state(
                lambda _state: {"not": "state"},
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )
        assert _snapshot(root) == before

        def _break_invariants(state: dict[str, Any]) -> None:
            state["work_items"] = {
                "unused::pkg/a.py::broken": {
                    "id": "unused::pkg/a.py::broken",
                    "status": "open",
                }
            }

        with pytest.raises(ValueError, match="invalid"):
            mutate_state(
                _break_invariants,
                state_file,
                preview_loader=load_state_preview_for_mutation,
                stats_fresh=True,
            )
        assert _snapshot(root) == before

    def test_mutate_state_and_plan_refusal_leaves_layout_untouched(
        self, tmp_path: Path
    ) -> None:
        state_file, backup_path, sibling_path, primary_bytes, backup_bytes, sibling_bytes = (
            _seed_recovery_layout(tmp_path, primary="corrupt")
        )
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        root = tmp_path / "project"
        before = _snapshot(root)

        def _refuse(state: dict[str, Any], plan: dict[str, Any]) -> None:
            state["scan_count"] = 77
            plan["queue_order"] = ["changed"]
            raise RuntimeError("paired refusal")

        with pytest.raises(RuntimeError, match="paired refusal"):
            mutate_state_and_plan(
                _refuse,
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        assert _snapshot(root) == before
        assert lock_path.read_bytes() == _LOCK_BYTES
        assert state_file.read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        assert sibling_path.read_bytes() == sibling_bytes
        assert not list(state_file.parent.glob("state.json.corrupted*"))
        assert not list(state_file.parent.glob("state-python.json.*"))


class TestPreviewSuccessRunsDeferredRecovery:
    def test_corrupt_primary_quarantines_rotates_sibling_and_keeps_backup(
        self, tmp_path: Path
    ) -> None:
        state_file, backup_path, sibling_path, primary_bytes, backup_bytes, sibling_bytes = (
            _seed_recovery_layout(tmp_path, primary="corrupt")
        )
        mutation_id = "unused::pkg/c.py::mutated"

        def _mutate(state: dict[str, Any]) -> None:
            new_item = _item(mutation_id, file="pkg/c.py")
            state["work_items"][mutation_id] = new_item
            state["issues"] = state["work_items"]
            state["scan_count"] = 9

        mutate_state(
            _mutate,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        assert state_file.with_name("state.json.corrupted").read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        assert not sibling_path.exists()
        assert sibling_path.with_name("state-python.json.bak").read_bytes() == sibling_bytes
        loaded = load_state(state_file)
        assert {
            "unused::pkg/a.py::target",
            "unused::pkg/b.py::sibling",
            mutation_id,
        } <= set(loaded["work_items"])
        assert loaded["scan_metadata"]["unknown"]["scan_count"] == 9

    def test_repairable_primary_quarantines_rotates_backup_and_sibling(
        self, tmp_path: Path
    ) -> None:
        state_file, backup_path, sibling_path, primary_bytes, _, sibling_bytes = (
            _seed_recovery_layout(tmp_path, primary="repairable")
        )
        mutation_id = "unused::pkg/c.py::mutated"

        def _mutate(state: dict[str, Any]) -> None:
            new_item = _item(mutation_id, file="pkg/c.py")
            state["work_items"][mutation_id] = new_item
            state["issues"] = state["work_items"]

        mutate_state(
            _mutate,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        assert state_file.with_name("state.json.corrupted").read_bytes() == primary_bytes
        assert backup_path.read_bytes() == primary_bytes
        assert not sibling_path.exists()
        assert sibling_path.with_name("state-python.json.bak").read_bytes() == sibling_bytes
        loaded = load_state(state_file)
        assert "unused::pkg/a.py::repair" in loaded["work_items"]
        assert "unused::pkg/a.py::backup" not in loaded["work_items"]
        assert "unused::pkg/b.py::sibling" in loaded["work_items"]
        assert mutation_id in loaded["work_items"]

    def test_rebuilt_mutator_document_is_adopted_before_recovery(
        self, tmp_path: Path
    ) -> None:
        state_file, backup_path, _, primary_bytes, backup_bytes, _ = (
            _seed_recovery_layout(tmp_path, primary="corrupt", with_sibling=False)
        )
        rebuilt_id = "unused::pkg/c.py::rebuilt"

        def _rebuild(state: dict[str, Any]) -> dict[str, Any]:
            return _state(items=[_item(rebuilt_id, file="pkg/c.py")])

        mutate_state(
            _rebuild,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        assert state_file.with_name("state.json.corrupted").read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        loaded = load_state(state_file)
        assert set(loaded["work_items"]) == {rebuilt_id}

    def test_mutate_state_and_plan_success_recovers_and_rotates(
        self, tmp_path: Path
    ) -> None:
        state_file, backup_path, sibling_path, primary_bytes, backup_bytes, sibling_bytes = (
            _seed_recovery_layout(tmp_path, primary="corrupt")
        )

        def _mutate(state: dict[str, Any], plan: dict[str, Any]) -> None:
            state["scan_count"] = 11
            plan["queue_order"] = ["unused::pkg/a.py::target"]

        mutate_state_and_plan(
            _mutate,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        assert state_file.with_name("state.json.corrupted").read_bytes() == primary_bytes
        assert backup_path.read_bytes() == backup_bytes
        assert not sibling_path.exists()
        assert sibling_path.with_name("state-python.json.bak").read_bytes() == sibling_bytes
        loaded = load_state(state_file)
        assert loaded["plan"]["queue_order"] == ["unused::pkg/a.py::target"]
        assert loaded["scan_metadata"]["unknown"]["scan_count"] == 11
        assert "unused::pkg/b.py::sibling" in loaded["work_items"]


class TestLockedPreviewParity:
    def test_locked_merged_preview_matches_held_lock_loader_before_stats_recompute(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_file = root / ".amussis" / "state.json"
        target = _item("unused::pkg/a.py::target")
        sibling = _item("unused::pkg/b.py::sibling", file="pkg/b.py")
        stats = {
            "total": 41,
            "open": 41,
            "fixed": 0,
            "wontfix": 0,
            "deferred": 0,
            "auto_resolved": 0,
            "percent": 41,
        }
        _write_json(
            state_file,
            _state(
                items=[target],
                plan=_plan(queue=[target["id"]]),
                stats=stats,
            ),
        )
        _write_json(
            state_file.with_name("state-python.json"),
            _state(items=[sibling], plan=_plan()),
        )
        before = _snapshot(root)

        preview = api_load_state_preview_for_mutation(state_file)
        assert _snapshot(root) == before
        out_of_lock = load_state_preview(state_file)
        assert out_of_lock["stats"]["total"] == 2
        assert preview["stats"] == stats
        assert set(preview["work_items"]) == {target["id"], sibling["id"]}

        copy_root = tmp_path / "project-copy"
        shutil.copytree(root, copy_root, symlinks=True)
        copy_state = copy_root / ".amussis" / "state.json"
        mark = state_consolidation.pending_rotation_mark()
        try:
            with state_file_lock(copy_state.with_suffix(".json.lock"), timeout=5.0):
                held = load_state(copy_state)
        finally:
            state_consolidation.drain_pending_rotations(mark)
        assert preview == held

    def test_forward_plan_is_refused_before_mutator_without_writes(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_file = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::future")
        _write_json(
            state_file,
            _state(
                items=[item],
                plan=_plan(queue=[item["id"]], version=PLAN_VERSION + 91),
            ),
        )
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        before = _snapshot(root)
        called = False

        def _mutate(_state: dict[str, Any]) -> None:
            nonlocal called
            called = True

        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(
                _mutate,
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        assert not called
        assert _snapshot(root) == before
        assert lock_path.read_bytes() == _LOCK_BYTES

    def test_forward_state_seen_by_real_load_fails_closed(self, tmp_path: Path) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_file = root / ".amussis" / "state.json"
        future = _state(items=[_item("unused::pkg/a.py::future")], version=CURRENT_VERSION + 9)
        _write_json(state_file, future)
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        before = _snapshot(root)
        stale_preview = _state(items=[_item("unused::pkg/a.py::stale")])

        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(
                lambda state: state.__setitem__("scan_count", 4),
                state_file,
                preview_loader=lambda _path: stale_preview,
            )

        assert _snapshot(root) == before
        assert lock_path.read_bytes() == _LOCK_BYTES


class TestLegacyPlanDeferredRecovery:
    def test_refusal_keeps_legacy_plan_unarchived(self, tmp_path: Path) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_file = root / ".amussis" / "state.json"
        _write_json(state_file, _state(version=6, include_plan=False))
        plan_path = state_file.parent / "plan.json"
        _write_json(plan_path, _plan(queue=["review::legacy::1"]))
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        before = _snapshot(root)
        seen: dict[str, Any] = {}

        def _refuse(state: dict[str, Any]) -> None:
            seen["queue"] = list(state["plan"]["queue_order"])
            raise RuntimeError("legacy refusal")

        with pytest.raises(RuntimeError, match="legacy refusal"):
            mutate_state(
                _refuse,
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        assert seen["queue"] == ["review::legacy::1"]
        assert _snapshot(root) == before
        assert plan_path.exists()
        assert not list(state_file.parent.glob("plan.json.pre-v7*"))
        assert lock_path.read_bytes() == _LOCK_BYTES

    def test_success_archives_legacy_plan_and_writes_folded_state(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_file = root / ".amussis" / "state.json"
        _write_json(state_file, _state(version=6, include_plan=False))
        plan_path = state_file.parent / "plan.json"
        _write_json(plan_path, _plan(queue=["review::legacy::1"]))
        legacy_bytes = plan_path.read_bytes()

        def _mutate(state: dict[str, Any]) -> None:
            state["plan"]["queue_order"] = [
                "review::legacy::1",
                "review::legacy::2",
            ]

        mutate_state(
            _mutate,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        assert not plan_path.exists()
        archives = list(state_file.parent.glob("plan.json.pre-v7*"))
        assert len(archives) == 1
        assert archives[0].read_bytes() == legacy_bytes
        loaded = load_state(state_file)
        assert loaded["plan"]["queue_order"] == [
            "review::legacy::1",
            "review::legacy::2",
        ]


class TestSqliteDeferredRecovery:
    def _seed_sqlite(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[Path, Path, Path]:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_file = root / ".amussis" / "state.json"
        db_path = state_db_path(state_file)
        db_path.parent.mkdir(parents=True)
        item = _item("unused::pkg/a.py::sqlite")
        save_state_sqlite(
            db_path,
            _state(items=[item], plan=_plan(queue=[item["id"]])),
        )
        _checkpoint_and_remove_sidecars(db_path)
        return root, state_file, db_path

    def test_refusal_and_invalid_results_leave_store_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root, state_file, db_path = self._seed_sqlite(tmp_path, monkeypatch)
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        before = _snapshot(root)

        preview = load_state_preview_for_mutation(state_file)
        assert "unused::pkg/a.py::sqlite" in preview["work_items"]
        assert _snapshot(root) == before

        with pytest.raises(RuntimeError, match="sqlite refusal"):
            mutate_state(
                lambda _state: (_ for _ in ()).throw(RuntimeError("sqlite refusal")),
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )
        assert _snapshot(root) == before

        with pytest.raises(TypeError, match="not a state document"):
            mutate_state(
                lambda _state: {"not": "state"},
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )
        assert _snapshot(root) == before

        def _break_invariants(state: dict[str, Any]) -> None:
            state["work_items"] = {
                "unused::pkg/a.py::broken": {
                    "id": "unused::pkg/a.py::broken",
                    "status": "open",
                }
            }

        with pytest.raises(ValueError, match="invalid"):
            mutate_state(
                _break_invariants,
                state_file,
                preview_loader=load_state_preview_for_mutation,
                stats_fresh=True,
            )
        assert _snapshot(root) == before
        assert not list(db_path.parent.glob("state.db-wal"))
        assert not list(db_path.parent.glob("state.db-shm"))
        assert not list(db_path.parent.glob("state.db.corrupt.*"))

    def test_success_writes_database_and_json_mirror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, state_file, _ = self._seed_sqlite(tmp_path, monkeypatch)
        mutation_id = "unused::pkg/c.py::sqlite-mutated"

        def _mutate(state: dict[str, Any]) -> None:
            new_item = _item(mutation_id, file="pkg/c.py")
            state["work_items"][mutation_id] = new_item
            state["issues"] = state["work_items"]

        mutate_state(
            _mutate,
            state_file,
            preview_loader=load_state_preview_for_mutation,
        )

        loaded = load_state(state_file)
        assert mutation_id in loaded["work_items"]
        assert state_file.exists()
        mirror = json.loads(state_file.read_text(encoding="utf-8"))
        assert mutation_id in mirror["work_items"]

    @pytest.mark.parametrize("failure", ["corrupt", "forward"])
    def test_corrupt_or_forward_database_fails_closed_without_writes(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        failure: str,
    ) -> None:
        root, state_file, db_path = self._seed_sqlite(tmp_path, monkeypatch)
        if failure == "corrupt":
            _scramble_owned_pages(db_path)
            expected = StateStorageCorruptError
        else:
            _set_pragma(db_path, "user_version", 99)
            _checkpoint_and_remove_sidecars(db_path)
            expected = StateStorageForwardIncompatibleError
        lock_path = _lock_path(state_file)
        lock_path.write_bytes(_LOCK_BYTES)
        before = _snapshot(root)
        called = False

        def _mutate(_state: dict[str, Any]) -> None:
            nonlocal called
            called = True

        with pytest.raises(expected):
            mutate_state(
                _mutate,
                state_file,
                preview_loader=load_state_preview_for_mutation,
            )

        assert not called
        assert _snapshot(root) == before
        assert not list(db_path.parent.glob("state.db.corrupt.*"))
        assert not list(db_path.parent.glob("state.db-wal"))
        assert not list(db_path.parent.glob("state.db-shm"))
