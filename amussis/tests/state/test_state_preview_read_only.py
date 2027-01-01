"""In-memory preview loader: recovery and consolidation without writes.

Every preview assertion snapshots the whole project tree before and after the
call, so a regression that creates a lock, backup, quarantine copy, rotated
sibling, migration archive, or SQLite sidecar fails the test.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from amussis.app.commands.helpers import command_runtime as command_runtime_mod
from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    StateConsolidationRequiredError,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateUnreadableError,
)
from amussis.engine._plan.schema import PLAN_VERSION
from amussis.engine._state import persistence, sibling_merge, state_consolidation
from amussis.engine._state.persistence import load_state, mutate_state
from amussis.engine._state.schema import CURRENT_VERSION, empty_state
from amussis.engine.state_api import load_state_preview, load_state_read_only
from amussis.engine._state.sqlite_store import save_state_sqlite, state_db_path
from amussis.engine.contracts.issues import ensure_work_item_semantics
from amussis.engine.plan_state import empty_plan

_FIXED_TIME = "2025-01-01T00:00:00+00:00"


def _item(
    fid: str,
    *,
    lang: str | None = None,
    summary: str = "finding",
    status: str = "open",
    tier: int | str = 1,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": fid,
        "detector": "unused",
        "file": "pkg/a.py",
        "tier": tier,
        "confidence": "high",
        "summary": summary,
        "detail": {},
        "status": status,
        "note": None,
        "first_seen": _FIXED_TIME,
        "last_seen": _FIXED_TIME,
        "resolved_at": None,
        "reopen_count": 0,
    }
    if lang is not None:
        item["lang"] = lang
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


def _real_copy(root: Path) -> Path:
    target = root.parent / f"{root.name}-real"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(root, target, symlinks=True)
    return target


def _comparable(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key != "created"}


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


class TestPlainPreviewNoWrites:
    def test_current_state_matches_real_load_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::foo")
        _write_json(
            state_path,
            _state(items=[item], plan=_plan(queue=[item["id"]])),
        )

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)
        assert "unused::pkg/a.py::foo" in preview["work_items"]

    def test_repairable_state_is_normalized_in_memory_without_quarantine(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        bad = _item("real-id", tier="2")
        document = _state(items=[])
        document["work_items"] = {"wrong-key": bad}
        document["issues"] = document["work_items"]
        _write_json(state_path, document)

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before

        assert list(preview["work_items"]) == ["real-id"]
        assert preview["work_items"]["real-id"]["tier"] == 2
        assert not list(state_path.parent.glob("state.json.corrupted*"))
        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_absent_state_previews_empty_without_creating_anything(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["work_items"] == {}

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_absent_state_reconstructs_legacy_plan_in_memory(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        _write_json(
            state_path.parent / "plan.json",
            _plan(queue=["review::a.py::issue-1"]),
        )

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["plan"]["queue_order"] == ["review::a.py::issue-1"]
        assert preview["scan_metadata"]["source"] == "plan_reconstruction"

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_absent_state_reconstructs_archived_plan_in_memory(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        _write_json(
            state_path.parent / "plan.json.pre-v7",
            _plan(queue=["review::a.py::issue-1"]),
        )

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["plan"]["queue_order"] == ["review::a.py::issue-1"]
        assert preview["scan_metadata"]["source"] == "plan_reconstruction"

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_legacy_plan_folds_into_v6_state_in_memory(self, tmp_path: Path) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::foo")
        _write_json(
            state_path,
            _state(items=[item], version=6, include_plan=False),
        )
        _write_json(
            state_path.parent / "plan.json",
            _plan(queue=[item["id"]]),
        )

        before = _snapshot(root)
        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["version"] == CURRENT_VERSION
        assert preview["plan"]["queue_order"] == [item["id"]]
        assert (state_path.parent / "plan.json").exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    @pytest.mark.parametrize("with_queue", [True, False])
    def test_absent_state_with_future_legacy_plan_marks_forward_without_writing(
        self, tmp_path: Path, with_queue: bool
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        queue = ["review::future::1"] if with_queue else []
        _write_json(
            state_path.parent / "plan.json",
            _plan(queue=queue, version=99),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert preview["plan"]["queue_order"] == queue
        if with_queue:
            assert preview["scan_metadata"]["source"] == "plan_reconstruction"
        assert (state_path.parent / "plan.json").exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)


class TestBackupAndArchiveRecoveryPreview:
    def test_corrupt_primary_recovers_valid_backup_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::foo")
        backup = state_path.with_name("state.json.bak")
        _write_json(
            backup,
            _state(items=[item], plan=_plan(queue=[item["id"]])),
        )
        state_path.write_bytes(b'{"version": 7, "broken": ')
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert "unused::pkg/a.py::foo" in preview["work_items"]
        assert preview["plan"]["queue_order"] == [item["id"]]
        assert not list(state_path.parent.glob("state.json.corrupted*"))

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_corrupt_primary_with_invalid_backup_starts_fresh_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(b"{ not json")
        state_path.with_name("state.json.bak").write_bytes(b"[1, 2, 3]")
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["work_items"] == {}

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_corrupt_primary_with_future_backup_loads_forward_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::foo")
        future = _state(items=[item], version=CURRENT_VERSION + 9)
        _write_json(state_path.with_name("state.json.bak"), future)
        state_path.write_bytes(b"{ not json")
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert "unused::pkg/a.py::foo" in preview["work_items"]

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_invalid_primary_recovers_valid_backup_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        item = _item("unused::pkg/a.py::foo")
        _write_json(state_path.with_name("state.json.bak"), _state(items=[item]))
        _write_json(state_path, _state(items=[_item("bad")], version=-1))
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert "unused::pkg/a.py::foo" in preview["work_items"]
        assert not list(state_path.parent.glob("state.json.corrupted*"))

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_corrupt_primary_reconstructs_archived_plan_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(b"{ not json")
        _write_json(
            state_path.parent / "plan.json.pre-v7",
            _plan(queue=["review::archive::1"]),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["plan"]["queue_order"] == ["review::archive::1"]
        assert preview["scan_metadata"]["source"] == "plan_reconstruction"
        assert not list(state_path.parent.glob("state.json.corrupted*"))

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    @pytest.mark.parametrize("version", [PLAN_VERSION, PLAN_VERSION + 91])
    def test_corrupt_primary_archived_plan_version_matches_real(
        self, tmp_path: Path, version: int
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(b"{ not json")
        _write_json(
            state_path.parent / "plan.json.pre-v7",
            _plan(queue=["review::archive::1"], version=version),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["plan"]["queue_order"] == ["review::archive::1"]
        assert preview["plan"]["version"] == PLAN_VERSION
        if version > PLAN_VERSION:
            assert preview["plan"].get("_forward_incompatible") == version
            assert preview.get("_forward_incompatible") is True
        else:
            assert preview["plan"].get("_forward_incompatible") is None
            assert not preview.get("_forward_incompatible")

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)


class TestSiblingPreview:
    def test_legacy_siblings_merge_with_recomputed_scores_and_no_rotation(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target", lang="python")
        sibling_item = _item("unused::pkg/b.py::sib", lang="python")
        _write_json(
            state_path,
            _state(
                items=[target_item],
                plan=_plan(queue=[target_item["id"]]),
            ),
        )
        sibling = state_path.with_name("state-python.json")
        _write_json(sibling, _state(items=[sibling_item], plan=_plan()))
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert set(preview["work_items"]) == {
            target_item["id"],
            sibling_item["id"],
        }
        assert preview["stats"]["total"] == 2
        assert sibling.exists()
        assert not sibling.with_name("state-python.json.bak").exists()
        assert not list(state_path.parent.glob("*.lock"))

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_colliding_sibling_keeps_target_record_without_writing(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        shared_id = "unused::pkg/a.py::shared"
        target = _state(
            items=[_item(shared_id, summary="target wins")],
            plan=_plan(queue=[shared_id]),
        )
        sibling = _state(
            items=[
                _item(shared_id, summary="sibling loses"),
                _item("unused::pkg/b.py::sib"),
            ],
            plan=_plan(),
        )
        _write_json(state_path, target)
        sibling_path = state_path.with_name("state-python.json")
        _write_json(sibling_path, sibling)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview["work_items"][shared_id]["summary"] == "target wins"
        assert "unused::pkg/b.py::sib" in preview["work_items"]
        assert sibling_path.exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    @pytest.mark.parametrize("version", [CURRENT_VERSION + 91, "99", 99.0])
    def test_future_sibling_versions_are_skipped_without_writing(
        self, tmp_path: Path, version: object
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        sibling = state_path.with_name("state-python.json")
        future = _state(items=[_item("unused::pkg/b.py::future")])
        future["version"] = version  # type: ignore[typeddict-item]
        _write_json(sibling, future)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert list(preview["work_items"]) == [target_item["id"]]
        assert sibling.exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_forward_incompatible_sibling_marks_preview_and_preserves_sibling(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        sibling_item = _item("unused::pkg/b.py::future")
        _write_json(
            state_path,
            _state(
                items=[target_item],
                plan=_plan(queue=[target_item["id"]]),
            ),
        )
        sibling = state_path.with_name("state-python.json")
        _write_json(
            sibling,
            _state(
                items=[sibling_item],
                plan=_plan(queue=["review::future::1"], version=99),
            ),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert target_item["id"] in preview["work_items"]
        assert sibling.exists()
        assert not sibling.with_name("state-python.json.bak").exists()
        assert not list(state_path.parent.glob("*.lock"))

        real_root = _real_copy(root)
        real_state_path = real_root / ".amussis" / "state.json"
        real_sibling_path = real_root / ".amussis" / "state-python.json"
        real_state_before = real_state_path.read_bytes()
        real_sibling_before = real_sibling_path.read_bytes()
        with pytest.raises(ForwardIncompatibleWriteRefused):
            mutate_state(lambda state: None, real_state_path)
        assert real_state_path.read_bytes() == real_state_before
        assert real_sibling_path.read_bytes() == real_sibling_before
        assert not list((real_root / ".amussis").glob("state-python.json.*"))
        assert not list((real_root / ".amussis").glob("state.json.corrupted*"))

    def test_forward_sibling_plan_copied_into_empty_target_marks_plan_forward(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        sibling = state_path.with_name("state-python.json")
        _write_json(
            sibling,
            _state(
                items=[_item("unused::pkg/b.py::future")],
                plan=_plan(queue=["review::future::1"], version=99),
            ),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert preview["plan"].get("_forward_incompatible") == 99
        assert preview["plan"]["queue_order"] == ["review::future::1"]
        assert sibling.exists()

    @pytest.mark.parametrize("kind", ["state", "plan"])
    def test_forward_base_never_merges_siblings(
        self, tmp_path: Path, kind: str
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        if kind == "state":
            base = _state(
                items=[target_item],
                plan=_plan(queue=[target_item["id"]]),
                version=CURRENT_VERSION + 9,
            )
        else:
            base = _state(
                items=[target_item],
                plan=_plan(queue=[target_item["id"]], version=99),
            )
        _write_json(state_path, base)
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[_item("unused::pkg/b.py::sib")]),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert "unused::pkg/b.py::sib" not in preview["work_items"]
        assert state_path.with_name("state-python.json").exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_oversized_sibling_is_skipped_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        sibling = state_path.with_name("state-python.json")
        payload = json.dumps(
            {"version": CURRENT_VERSION, "work_items": {}, "pad": "x" * 128}
        )
        sibling.write_text(payload, encoding="utf-8")
        monkeypatch.setattr(state_consolidation, "_SIBLING_MAX_BYTES", 32)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert list(preview["work_items"]) == [target_item["id"]]
        assert sibling.read_text(encoding="utf-8") == payload

    def test_unreadable_sibling_is_skipped_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        sibling = state_path.with_name("state-python.json")
        _write_json(sibling, _state(items=[_item("unused::pkg/b.py::sib")]))
        original_read_bounded = state_consolidation._read_bounded

        def _unreadable(path: Path) -> bytes | None:
            if path == sibling:
                raise OSError("simulated unreadable sibling")
            return original_read_bounded(path)

        monkeypatch.setattr(state_consolidation, "_read_bounded", _unreadable)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert list(preview["work_items"]) == [target_item["id"]]
        assert sibling.exists()

    def test_failed_merge_returns_unchanged_base_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        expected = copy.deepcopy(load_state_preview(state_path))
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[_item("unused::pkg/b.py::sib")]),
        )

        def _fail_merge(*args: object, **kwargs: object) -> object:
            raise RuntimeError("simulated merge failure")

        monkeypatch.setattr(sibling_merge, "merge_sibling_documents", _fail_merge)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview == expected

    def test_failed_merge_with_forward_sibling_still_marks_forward(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        _write_json(
            state_path,
            _state(items=[_item("unused::pkg/a.py::target")]),
        )
        sibling = state_path.with_name("state-python.json")
        _write_json(
            sibling,
            _state(
                items=[_item("unused::pkg/b.py::future")],
                plan=_plan(queue=["review::future::1"], version=99),
            ),
        )

        def _fail_merge(*args: object, **kwargs: object) -> object:
            raise RuntimeError("simulated merge failure")

        monkeypatch.setattr(sibling_merge, "merge_sibling_documents", _fail_merge)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview.get("_forward_incompatible") is True
        assert sibling.exists()

    def test_failed_post_merge_normalization_returns_base_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        expected = copy.deepcopy(load_state_preview(state_path))
        sibling_item = _item("unused::pkg/b.py::sib")
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[sibling_item]),
        )
        original_normalize = persistence._normalize_loaded_state

        def _fail_merged(data: object, **kwargs: object) -> Any:
            if (
                isinstance(data, dict)
                and kwargs.get("source_file") == state_path
                and sibling_item["id"] in data.get("work_items", {})
            ):
                raise ValueError("simulated post-merge normalization failure")
            return original_normalize(data, **kwargs)

        monkeypatch.setattr(persistence, "_normalize_loaded_state", _fail_merged)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert preview == expected


class TestSqlitePreview:
    def test_sqlite_valid_preview_matches_database_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_path = root / ".amussis" / "state.json"
        db_path = state_db_path(state_path)
        db_path.parent.mkdir(parents=True)
        item = _item("unused::pkg/a.py::foo")
        save_state_sqlite(db_path, _state(items=[item]))
        _checkpoint_and_remove_sidecars(db_path)
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert "unused::pkg/a.py::foo" in preview["work_items"]
        for suffix in ("-wal", "-shm", "-journal"):
            assert not Path(f"{db_path}{suffix}").exists()

        real = load_state(_real_copy(root) / ".amussis" / "state.json")
        assert _comparable(preview) == _comparable(real)

    def test_sqlite_corrupt_preview_raises_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_path = root / ".amussis" / "state.json"
        db_path = state_db_path(state_path)
        db_path.parent.mkdir(parents=True)
        save_state_sqlite(db_path, _state(items=[_item("unused::pkg/a.py::foo")]))
        _scramble_owned_pages(db_path)
        before = _snapshot(root)

        with pytest.raises(StateStorageCorruptError):
            load_state_preview(state_path)
        assert _snapshot(root) == before
        assert not list(db_path.parent.glob("state.db.corrupt.*"))

    def test_sqlite_forward_schema_preview_raises_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_path = root / ".amussis" / "state.json"
        db_path = state_db_path(state_path)
        db_path.parent.mkdir(parents=True)
        save_state_sqlite(db_path, _state(items=[_item("unused::pkg/a.py::foo")]))
        _set_pragma(db_path, "user_version", 99)
        _checkpoint_and_remove_sidecars(db_path)
        before = _snapshot(root)

        with pytest.raises(StateStorageForwardIncompatibleError):
            load_state_preview(state_path)
        assert _snapshot(root) == before
        assert not list(db_path.parent.glob("state.db.corrupt.*"))

    @pytest.mark.skipif(
        os.name == "nt",
        reason="POSIX read-only directory/file mode semantics are not portable",
    )
    def test_sqlite_read_only_database_preview_creates_no_sidecars(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_path = root / ".amussis" / "state.json"
        db_path = state_db_path(state_path)
        db_path.parent.mkdir(parents=True)
        save_state_sqlite(db_path, _state(items=[_item("unused::pkg/a.py::foo")]))
        _checkpoint_and_remove_sidecars(db_path)
        db_path.chmod(0o444)
        db_path.parent.chmod(0o555)
        try:
            before = _snapshot(root)
            preview = load_state_preview(state_path)
            assert _snapshot(root) == before
            assert "unused::pkg/a.py::foo" in preview["work_items"]
            for suffix in ("-wal", "-shm", "-journal"):
                assert not Path(f"{db_path}{suffix}").exists()
        finally:
            db_path.parent.chmod(0o755)
            db_path.chmod(0o644)

    def test_sqlite_json_mirror_divergence_prefers_sqlite_without_writing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
        root = tmp_path / "project"
        state_path = root / ".amussis" / "state.json"
        db_path = state_db_path(state_path)
        db_path.parent.mkdir(parents=True)
        save_state_sqlite(
            db_path,
            _state(items=[_item("unused::pkg/a.py::from-db")]),
        )
        _checkpoint_and_remove_sidecars(db_path)
        _write_json(
            state_path,
            _state(items=[_item("unused::pkg/a.py::from-mirror")]),
        )
        before = _snapshot(root)

        preview = load_state_preview(state_path)
        assert _snapshot(root) == before
        assert "unused::pkg/a.py::from-db" in preview["work_items"]
        assert "unused::pkg/a.py::from-mirror" not in preview["work_items"]
        assert "SQLite" in capsys.readouterr().err


class TestReadOnlyLoaderAndRuntime:
    def test_load_state_read_only_still_refuses_pending_siblings(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        _write_json(state_path, _state(items=[_item("unused::pkg/a.py::target")]))
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[_item("unused::pkg/b.py::sib")]),
        )
        before = _snapshot(root)

        with pytest.raises(StateConsolidationRequiredError):
            load_state_read_only(state_path)
        assert _snapshot(root) == before

    def test_load_state_read_only_still_refuses_corrupt_primary(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(b"{ not json")
        before = _snapshot(root)

        with pytest.raises(StateUnreadableError):
            load_state_read_only(state_path)
        assert _snapshot(root) == before

    def test_load_runtime_state_previews_only_plan_resolve(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[_item("unused::pkg/b.py::sib")]),
        )
        before = _snapshot(root)

        resolve_args = argparse.Namespace(command="plan", plan_action="resolve")
        state = command_runtime_mod.load_runtime_state(
            resolve_args, state_path, read_only=True
        )
        assert _snapshot(root) == before
        assert set(state["work_items"]) == {
            target_item["id"],
            "unused::pkg/b.py::sib",
        }

        reset_args = argparse.Namespace(command="plan", plan_action="reset")
        with pytest.raises(StateConsolidationRequiredError):
            command_runtime_mod.load_runtime_state(
                reset_args, state_path, read_only=True
            )
        assert _snapshot(root) == before

    def test_command_runtime_preview_recovery_uses_preview_without_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "project"
        root.mkdir()
        state_path = root / ".amussis" / "state.json"
        target_item = _item("unused::pkg/a.py::target")
        _write_json(state_path, _state(items=[target_item]))
        _write_json(
            state_path.with_name("state-python.json"),
            _state(items=[_item("unused::pkg/b.py::sib")]),
        )
        monkeypatch.setattr(command_runtime_mod, "state_path", lambda _args: state_path)
        monkeypatch.setattr(command_runtime_mod, "load_config", lambda **kwargs: {})
        args = argparse.Namespace(command="plan", plan_action="resolve")
        before = _snapshot(root)

        runtime = command_runtime_mod.command_runtime(
            args, read_only=True, preview_recovery=True
        )
        assert _snapshot(root) == before
        assert set(runtime.state["work_items"]) == {
            target_item["id"],
            "unused::pkg/b.py::sib",
        }

        with pytest.raises(StateConsolidationRequiredError):
            command_runtime_mod.command_runtime(args, read_only=True)
        assert _snapshot(root) == before
