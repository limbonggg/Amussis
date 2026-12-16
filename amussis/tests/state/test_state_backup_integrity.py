"""Backup rotation must never destroy the only good copy.

When the primary state file cannot be parsed, the backup is the recovery path.
Recovery therefore preserves the corrupt primary under a quarantine name, and
the next write refuses to promote an unparseable document over the backup.
"""

from __future__ import annotations

from amussis.engine._state import persistence as state_persistence

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

import pytest

from amussis.base.discovery import backup_rotation
from amussis.base.discovery.backup_rotation import (
    DOCUMENT_MAX_BYTES,
    parses_as_json_object,
)
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.state_io import load_state, save_state


def _item(item_id: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "detector": "unused_import",
        "tier": 2,
        "status": "open",
        "file": "a.py",
        "confidence": "high",
        "summary": "s",
    }


def _good_state() -> dict[str, Any]:
    return {"version": CURRENT_VERSION, "work_items": {"a": _item("a")}}


def _quarantined(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("state.json.corrupted*"))


def _seed_corrupt_primary(tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good))
    path.write_text("{ not json")
    return path, backup, good


def test_recovery_preserves_the_corrupt_primary(tmp_path: Path) -> None:
    path, backup, good = _seed_corrupt_primary(tmp_path)

    state = load_state(path)

    assert "a" in state["work_items"]
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert quarantined[0].read_text() == "{ not json"
    assert json.loads(backup.read_text()) == good


def test_write_after_recovery_keeps_the_good_backup(tmp_path: Path) -> None:
    """Criterion 3: corrupt primary -> load -> write leaves the backup intact."""
    path, backup, good = _seed_corrupt_primary(tmp_path)
    state = load_state(path)

    save_state(state, path)

    assert json.loads(backup.read_text()) == good
    assert json.loads(path.read_text())["work_items"]["a"]["id"] == "a"
    assert len(_quarantined(tmp_path)) == 1


def test_backup_rotation_refuses_an_unparseable_primary(tmp_path: Path) -> None:
    path, backup, good = _seed_corrupt_primary(tmp_path)

    assert state_persistence._take_backup_once(path) is False

    assert json.loads(backup.read_text()) == good
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert quarantined[0].read_text() == "{ not json"


def test_save_with_a_corrupt_primary_writes_and_keeps_the_backup(
    tmp_path: Path,
) -> None:
    """Criterion 2 without a preceding load: the write still happens."""
    path, backup, good = _seed_corrupt_primary(tmp_path)
    state = _good_state()
    state["scan_count"] = 4

    save_state(state, path)

    assert json.loads(backup.read_text()) == good
    assert json.loads(path.read_text())["scan_metadata"]["unknown"]["scan_count"] == 4
    assert _quarantined(tmp_path)


def test_save_fails_closed_when_the_backup_cannot_be_rotated(tmp_path: Path) -> None:
    """A directory occupying state.json.bak must stop the write, fail closed.

    The backup is the recovery path: if rotation cannot replace it, saving
    would advance the primary with no good copy left behind. The save must
    raise before writing the new primary and leave the previous bytes alone.
    """
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    path.write_text(json.dumps(good))
    backup.write_text(json.dumps(good))
    backup.unlink()
    backup.mkdir()

    before = path.read_bytes()
    state = _good_state()
    state["scan_count"] = 4

    with pytest.raises(OSError):
        save_state(state, path)

    assert path.read_bytes() == before

def test_atomic_backup_refuses_a_non_object_root(tmp_path: Path) -> None:
    """A JSON list is still not a state document, so it must not be promoted."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good))
    path.write_text("[1, 2, 3]")

    assert state_persistence._atomic_backup(path, backup) is False

    assert json.loads(backup.read_text()) == good


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows cannot fsync a directory; fsync_dir is a documented no-op there.",
)
def test_atomic_backup_fsyncs_the_directory(tmp_path: Path, monkeypatch) -> None:
    """The rename must be flushed, like the primary write path already does."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    path.write_text(json.dumps(_good_state()))

    directory_syncs: list[int] = []
    real_fsync = os.fsync

    def _spy(fd: int) -> None:
        try:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                directory_syncs.append(fd)
        except OSError:
            pass
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy)

    assert state_persistence._atomic_backup(path, backup) is True

    assert directory_syncs, "the directory holding the backup was never flushed"
    assert json.loads(backup.read_text()) == _good_state()


def test_backup_temp_files_are_unique_per_write(tmp_path: Path, monkeypatch) -> None:
    """A fixed ``.tmp`` name let two concurrent writers share one file."""
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def _spy(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return fd, name

    monkeypatch.setattr(tempfile, "mkstemp", _spy)

    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    path.write_text(json.dumps(_good_state()))
    assert state_persistence._atomic_backup(path, backup) is True

    path.write_text(json.dumps({"version": CURRENT_VERSION, "work_items": {}}))
    assert state_persistence._atomic_backup(path, backup) is True

    assert len(created) == 2
    assert created[0] != created[1]
    assert all(Path(name).parent == tmp_path for name in created)
    assert not list(tmp_path.glob("*.tmp"))


def test_an_interrupted_backup_leaves_no_temp_file(tmp_path: Path, monkeypatch) -> None:
    """A ``KeyboardInterrupt`` mid-write must not strand the temp file.

    ``except OSError`` cleaned up after a failed write but not after an
    interrupted one — the same defect the plan backup had (see
    ``test_plan_backup_integrity``). The stranded ``state.json.bak.<rand>.tmp``
    then sits in the state directory forever.
    """
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    path.write_text(json.dumps(_good_state()))

    def _interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", _interrupt)

    with pytest.raises(KeyboardInterrupt):
        state_persistence._atomic_backup(path, backup)

    assert not list(tmp_path.glob("*.tmp"))
    assert not backup.exists()


def test_quarantine_copy_never_writes_through_a_symlink(tmp_path):
    """A repo-shipped ``state.json.corrupted`` link must not be followed.

    ``_quarantine_copy`` used ``Path.write_bytes`` on the quarantine name, which
    opens the destination for writing and therefore follows a symlink: a
    repository could ship a dangling ``state-python.json.corrupted -> ../../x``
    and get arbitrary bytes written there by a plain ``status``.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    outside = tmp_path / "outside.txt"
    state = state_dir / "state-python.json"
    state.write_text("not json", encoding="utf-8")
    (state_dir / "state-python.json.corrupted").symlink_to(outside)

    preserved = state_persistence._quarantine_copy(state)

    assert not outside.exists(), "the quarantine copy followed the symlink"
    assert preserved is not None
    assert preserved.parent == state_dir
    assert preserved.read_text(encoding="utf-8") == "not json"


def test_quarantine_copy_never_overwrites_a_link_target(tmp_path):
    """A link whose target exists is skipped, not written through.

    The shared name picker (``file_paths.quarantine_path``, reached through
    ``_quarantine_copy``) tests ``candidate.exists()``, which follows the link,
    so the occupied name is passed over and the copy lands on ``.1`` -- the
    forensic bytes still exist and the target is untouched.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state = state_dir / "state-python.json"
    state.write_text("not json", encoding="utf-8")
    inside = state_dir / "keep.json"
    inside.write_text("do not overwrite through the link", encoding="utf-8")
    (state_dir / "state-python.json.corrupted").symlink_to(inside)

    preserved = state_persistence._quarantine_copy(state)

    assert preserved is not None
    assert preserved.name == "state-python.json.corrupted.1"
    assert preserved.read_text(encoding="utf-8") == "not json"
    assert inside.read_text(encoding="utf-8") == "do not overwrite through the link"


def test_document_read_cap_is_64_mib() -> None:
    assert DOCUMENT_MAX_BYTES == 64 * 1024 * 1024


def test_read_document_bytes_enforces_exact_cap(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_bytes(b"x" * 64)

    assert backup_rotation.read_document_bytes(path, max_bytes=64) == b"x" * 64
    with pytest.raises(ValueError, match="63-byte"):
        backup_rotation.read_document_bytes(path, max_bytes=63)


def test_load_json_refuses_oversized_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    path.write_text('{"version": 7}', encoding="utf-8")
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 8)

    with pytest.raises(ValueError) as excinfo:
        state_persistence._load_json(path)

    assert str(path) in str(excinfo.value)
    assert "8" in str(excinfo.value)


def test_oversized_primary_recovers_from_backup_and_quarantines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cap-sized read must not parse a valid prefix of an oversized file."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good), encoding="utf-8")
    primary = {"version": CURRENT_VERSION, "work_items": {"b": _item("b")}}
    primary_json = json.dumps(primary).encode("utf-8")
    cap = len(primary_json) + 16
    raw = primary_json + b" " * cap
    path.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", cap)

    loaded = load_state(path)

    assert "a" in loaded["work_items"]
    assert "b" not in loaded["work_items"]
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert quarantined[0].read_bytes() == raw


def test_oversized_primary_is_not_promoted_and_quarantine_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good), encoding="utf-8")
    raw = b'{"version": 7, "work_items": {}}' + b" " * 512
    path.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 64)
    real_read_bytes = Path.read_bytes

    def _forbidden(self: Path) -> bytes:
        raise AssertionError(f"unbounded read_bytes on {self}")

    monkeypatch.setattr(Path, "read_bytes", _forbidden)

    assert state_persistence._take_backup_once(path) is False

    monkeypatch.setattr(Path, "read_bytes", real_read_bytes)
    assert json.loads(backup.read_text()) == good
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert quarantined[0].read_bytes() == raw
    assert not (tmp_path / "state.json.corrupted").is_symlink()
    assert not list(tmp_path.glob("*.tmp"))


def test_backup_is_current_rejects_oversized_identical_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    raw = b'{"version": 7, "work_items": {}}' + b" " * 512
    path.write_bytes(raw)
    backup.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 64)

    assert backup_rotation.backup_is_current(path, backup) is False


def test_parses_as_json_object_refuses_deeply_nested_bytes() -> None:
    """A deeply nested document is unparseable for promotion purposes.

    ``json.loads`` raises ``RecursionError`` (a ``RuntimeError``, not a
    ``ValueError``) on deep nesting; the promotion predicate must treat that
    like any other unparseable input instead of crashing the write path while
    the deep primary is still on disk.
    """
    assert parses_as_json_object(b"[" * 200_000 + b"]" * 200_000) is False
    assert parses_as_json_object(b"{}") is True


def test_invariant_invalid_primary_recovers_from_valid_backup(tmp_path: Path) -> None:
    """Valid JSON failing migration/invariants (``version=-1`` has no
    migration path) must try the backup through the same load checks
    before starting fresh, preserving the defective primary's bytes."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good))
    defective = {"version": -1, "work_items": {"b": _item("b")}}
    path.write_text(json.dumps(defective))

    state = load_state(path)

    assert set(state["work_items"]) == {"a"}
    assert json.loads(backup.read_text()) == good
    quarantined = _quarantined(tmp_path)
    assert quarantined and json.loads(quarantined[0].read_text()) == defective


def test_invariant_invalid_primary_and_backup_start_fresh(tmp_path: Path) -> None:
    """An invariant-invalid backup (unnormalised language key) is unusable,
    not fatal: load falls through to fresh state, primary preserved."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    backup.write_text(
        json.dumps(
            {
                "version": CURRENT_VERSION,
                "work_items": {},
                "scan_metadata": {"source": "scan", "Python": {"scan_count": 1}},
            }
        )
    )
    defective = {"version": -1, "work_items": {"b": _item("b")}}
    path.write_text(json.dumps(defective))

    state = load_state(path)

    assert state["work_items"] == {}
    quarantined = _quarantined(tmp_path)
    assert quarantined and json.loads(quarantined[0].read_text()) == defective


def test_primary_normalize_keyerror_recovers_from_backup(tmp_path: Path, monkeypatch) -> None:
    """A ``KeyError`` escaping primary normalisation takes the same backup
    recovery as a ``ValueError`` instead of crashing the load."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _good_state()
    backup.write_text(json.dumps(good))
    path.write_text(json.dumps(good))
    original = state_persistence._normalize_loaded_state

    def _raise_for_primary(data, *, source_file=None, **kwargs):
        if source_file == path:
            raise KeyError("version")
        return original(data, source_file=source_file, **kwargs)

    monkeypatch.setattr(state_persistence, "_normalize_loaded_state", _raise_for_primary)

    state = load_state(path)

    assert set(state["work_items"]) == {"a"}


def test_backup_normalize_keyerror_falls_through_to_fresh(tmp_path: Path, monkeypatch) -> None:
    """A backup whose normalisation raises ``KeyError`` is unusable, not
    fatal: load falls through to fresh state, defective primary preserved."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    backup.write_text(json.dumps(_good_state()))
    defective = {"version": -1, "work_items": {"b": _item("b")}}
    path.write_text(json.dumps(defective))
    original = state_persistence._normalize_loaded_state

    def _raise_for_backup(data, *, source_file=None, **kwargs):
        if source_file == backup:
            raise KeyError("work_items")
        return original(data, source_file=source_file, **kwargs)

    monkeypatch.setattr(state_persistence, "_normalize_loaded_state", _raise_for_backup)

    state = load_state(path)

    assert state["work_items"] == {}
    quarantined = _quarantined(tmp_path)
    assert quarantined and json.loads(quarantined[0].read_text()) == defective


def test_forward_backup_after_invalid_primary_loads_read_only(tmp_path: Path) -> None:
    """A newer-than-supported backup recovers read-only through the same
    forward-incompatible door a forward primary takes; the defective
    primary is preserved, never overwritten."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    backup.write_text(
        json.dumps(
            {"version": CURRENT_VERSION + 9, "work_items": {"a": _item("a")}}
        )
    )
    defective = {"version": -1, "work_items": {"b": _item("b")}}
    path.write_text(json.dumps(defective))

    state = load_state(path)

    assert state.get("_forward_incompatible") is True
    assert set(state["work_items"]) == {"a"}
    assert json.loads(path.read_text()) == defective
    quarantined = _quarantined(tmp_path)
    assert quarantined and json.loads(quarantined[0].read_text()) == defective


def test_failed_forward_backup_falls_through_to_plan_reconstruction(tmp_path: Path, monkeypatch) -> None:
    """An invariant-invalid primary whose future backup fails even the
    light forward normalize must decline that flagged-fresh substitute and
    take the intended fallthrough: defective primary quarantined-preserved,
    then saved-plan reconstruction -- not a flagged empty state that skips
    the plan. A genuine future backup still loads read-only (pin above)."""
    from amussis.engine._plan import persistence as plan_persistence

    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    future_version = CURRENT_VERSION + 9
    backup.write_text(
        json.dumps({"version": future_version, "work_items": {"a": _item("a")}})
    )
    defective = {"version": -1, "work_items": {"b": _item("b")}}
    path.write_text(json.dumps(defective))

    plan = plan_persistence.document.empty_plan()
    plan["queue_order"] = ["review::src/foo.ts::abcd1234"]
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    original_ensure = state_persistence.ensure_state_defaults

    def _fail_future(data, **kwargs):
        if isinstance(data, dict) and data.get("version") == future_version:
            raise ValueError("cannot default this payload")
        return original_ensure(data, **kwargs)

    monkeypatch.setattr(state_persistence, "ensure_state_defaults", _fail_future)

    state = load_state(path)

    assert not state.get("_forward_incompatible")
    assert "review::src/foo.ts::abcd1234" in state["work_items"]
    assert json.loads(path.read_text()) == defective
    quarantined = _quarantined(tmp_path)
    assert quarantined and json.loads(quarantined[0].read_text()) == defective


def test_failed_forward_backup_after_corrupt_primary_falls_through_to_plan(
    tmp_path: Path, monkeypatch
) -> None:
    """Parse-arm twin of the invariant-arm pin above: an unparseable primary
    whose future backup fails even the light forward normalize must decline
    that flagged-fresh substitute and fall through to quarantine plus
    saved-plan reconstruction. Latent defect class, same monkeypatched seam
    as the invariant pin -- no natural trigger is claimed."""
    from amussis.engine._plan import persistence as plan_persistence

    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    future_version = CURRENT_VERSION + 9
    backup.write_text(
        json.dumps({"version": future_version, "work_items": {"a": _item("a")}})
    )
    path.write_text("{ not json")

    plan = plan_persistence.document.empty_plan()
    plan["queue_order"] = ["review::src/foo.ts::abcd1234"]
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    original_ensure = state_persistence.ensure_state_defaults

    def _fail_future(data, **kwargs):
        if isinstance(data, dict) and data.get("version") == future_version:
            raise ValueError("cannot default this payload")
        return original_ensure(data, **kwargs)

    monkeypatch.setattr(state_persistence, "ensure_state_defaults", _fail_future)

    state = load_state(path)

    assert not state.get("_forward_incompatible")
    assert "review::src/foo.ts::abcd1234" in state["work_items"]
    quarantined = _quarantined(tmp_path)
    assert quarantined and quarantined[0].read_text() == "{ not json"
