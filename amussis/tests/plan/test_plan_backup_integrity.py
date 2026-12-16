"""Plan backup rotation must never destroy the only good copy.

``plan.json.bak`` is the recovery path for a corrupt ``plan.json``. The state
layer got these guarantees first (``tests/state/test_state_backup_integrity.py``);
the plan layer writes the same kind of artifact, so its rotation needs the same
atomic write, directory flush and promotion guard.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from pathlib import Path

import pytest

from amussis.base.discovery import backup_rotation
from amussis.engine._plan import persistence as plan_persistence
from amussis.engine._plan.schema import empty_plan

def _plan(queue: list[str]) -> dict:
    return {"queue_order": queue}

def _quarantined(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("state.json.corrupted*"))


def _oversized_document(payload: dict, *, cap: int = 2048) -> bytes:
    encoded = json.dumps(payload).encode("utf-8")
    return encoded + b" " * (cap * 2)


def _seed_corrupt_primary(tmp_path: Path) -> tuple[Path, Path, dict]:
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _plan(["review::a.py::issue-1"])
    backup.write_text(json.dumps(good), encoding="utf-8")
    path.write_text("{ not json", encoding="utf-8")
    return path, backup, good

def test_backup_rotation_refuses_an_unparseable_primary(tmp_path: Path) -> None:
    path, backup, good = _seed_corrupt_primary(tmp_path)

    assert plan_persistence._take_backup_once(path) is False

    assert json.loads(backup.read_text(encoding="utf-8")) == good
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert quarantined[0].read_text(encoding="utf-8") == "{ not json"

def test_read_plan_payload_refuses_oversized_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(_plan(["a"])), encoding="utf-8")
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 8)

    with pytest.raises(ValueError) as excinfo:
        plan_persistence._read_plan_payload(path)

    assert str(path) in str(excinfo.value)
    assert "8" in str(excinfo.value)


def test_plan_load_recovers_oversized_primary_from_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid prefix of an oversized primary is never loaded in place."""
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    good = _plan(["review::a.py::issue-1"])
    backup.write_text(json.dumps(good), encoding="utf-8")
    primary = _plan(["review::b.py::issue-2"])
    raw = _oversized_document(primary)
    path.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 2048)

    status = plan_persistence.resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == ["review::a.py::issue-1"]


def test_oversized_legacy_plan_uses_corruption_recovery_not_silent_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    path = tmp_path / "state.json"
    raw = _oversized_document(_plan(["review::a.py::issue-1"]))
    path.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 2048)

    from amussis.engine._plan.persistence.write import _is_legacy_plan_file

    assert _is_legacy_plan_file(path) is False
    plan_persistence.mutate_plan(
        lambda plan: plan["queue_order"].append("review::b.py::issue-2"), path
    )
    err = capsys.readouterr().err

    quarantined = sorted(tmp_path.glob("state.json.corrupted*"))
    assert quarantined
    assert quarantined[0].read_bytes() == raw
    assert "corrupted" in err.lower() or "degraded" in err.lower()
    saved = plan_persistence.load_plan(path)
    assert saved["queue_order"] == ["review::b.py::issue-2"]


def test_atomic_backup_and_quarantine_refuse_oversized_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    good = _plan(["review::a.py::issue-1"])
    backup.write_text(json.dumps(good), encoding="utf-8")
    raw = b'{"queue_order": []}' + b" " * 1024
    path.write_bytes(raw)
    monkeypatch.setattr(backup_rotation, "DOCUMENT_MAX_BYTES", 128)
    real_read_bytes = Path.read_bytes

    def _forbidden(self: Path) -> bytes:
        raise AssertionError(f"unbounded read_bytes on {self}")

    monkeypatch.setattr(Path, "read_bytes", _forbidden)
    assert plan_persistence._take_backup_once(path) is False

    monkeypatch.setattr(Path, "read_bytes", real_read_bytes)
    assert json.loads(backup.read_text(encoding="utf-8")) == good
    quarantined = sorted(tmp_path.glob("plan.json.corrupted*"))
    assert quarantined
    assert quarantined[0].read_bytes() == raw
    assert not list(tmp_path.glob("*.tmp"))


def test_atomic_backup_refuses_a_truncated_primary(tmp_path: Path) -> None:
    """A torn write is exactly the document a backup must not adopt."""
    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    good = _plan(["review::a.py::issue-1"])
    backup.write_text(json.dumps(good), encoding="utf-8")
    full = json.dumps(_plan(["review::a.py::issue-1", "review::b.py::issue-2"]))
    path.write_text(full[: len(full) // 2], encoding="utf-8")

    assert plan_persistence._atomic_backup(path, backup) is False

    assert json.loads(backup.read_text(encoding="utf-8")) == good

def test_atomic_backup_refuses_a_non_object_root(tmp_path: Path) -> None:
    """A JSON list is still not a plan document, so it must not be promoted."""
    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    good = _plan(["review::a.py::issue-1"])
    backup.write_text(json.dumps(good), encoding="utf-8")
    path.write_text("[1, 2, 3]", encoding="utf-8")

    assert plan_persistence._atomic_backup(path, backup) is False

    assert json.loads(backup.read_text(encoding="utf-8")) == good

def test_save_with_a_corrupt_primary_writes_and_keeps_the_backup(
    tmp_path: Path,
) -> None:
    """The write still happens; only the backup rotation is refused."""
    path, backup, good = _seed_corrupt_primary(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = ["review::c.py::issue-3"]

    plan_persistence.save_plan(plan, path)

    assert json.loads(backup.read_text(encoding="utf-8")) == good
    written = plan_persistence.load_plan(path)
    assert written["queue_order"] == ["review::c.py::issue-3"]
    assert _quarantined(tmp_path)

def test_save_fails_closed_when_the_backup_cannot_be_rotated(tmp_path: Path) -> None:
    """A directory occupying plan.json.bak must stop the write, fail closed.

    The backup is the recovery path: if rotation cannot replace it, saving
    would advance the primary with no good copy left behind. The save must
    raise before writing the new primary and leave the previous bytes alone.
    """
    path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    plan_persistence.save_plan(_plan(["review::a.py::issue-1"]), path)
    backup.mkdir()

    before = path.read_bytes()
    plan = empty_plan()
    plan["queue_order"] = ["review::c.py::issue-3"]

    with pytest.raises(OSError):
        plan_persistence.save_plan(plan, path)

    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows cannot fsync a directory; fsync_dir is a documented no-op there.",
)
def test_atomic_backup_fsyncs_the_directory(tmp_path: Path, monkeypatch) -> None:
    """The rename must be flushed, like the primary write path already does."""
    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    path.write_text(json.dumps(_plan(["review::a.py::issue-1"])), encoding="utf-8")

    events: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def _fsync_spy(fd: int) -> None:
        try:
            is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        except OSError:
            is_dir = False
        events.append("dir-fsync" if is_dir else "file-fsync")
        real_fsync(fd)

    def _replace_spy(src, dst, *args, **kwargs):
        events.append("replace")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", _fsync_spy)
    monkeypatch.setattr(os, "replace", _replace_spy)

    assert plan_persistence._atomic_backup(path, backup) is True

    assert events == ["file-fsync", "replace", "dir-fsync"], events
    assert json.loads(backup.read_text(encoding="utf-8")) == _plan(
        ["review::a.py::issue-1"]
    )

@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows cannot fsync a directory; fsync_dir is a documented no-op there.",
)
def test_save_plan_fsyncs_the_directory(tmp_path: Path, monkeypatch) -> None:
    """The primary write must stay durable, not just the backup rotation.

    This is a guard on pre-existing behaviour (``safe_write_text(durable=True)``
    already flushed the directory); it exists so a future change to
    ``save_plan`` cannot quietly drop the flag the plan file's crash safety
    depends on.
    """
    path = tmp_path / "plan.json"
    plan = empty_plan()
    plan["queue_order"] = ["review::a.py::issue-1"]

    events: list[str] = []
    real_fsync = os.fsync

    def _spy(fd: int) -> None:
        try:
            is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        except OSError:
            is_dir = False
        events.append("dir-fsync" if is_dir else "file-fsync")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy)

    plan_persistence.save_plan(plan, path)

    assert events.count("file-fsync") >= 1, events
    assert events[-1] == "dir-fsync", events

def test_mutate_plan_quarantines_a_corrupt_plan_once(tmp_path: Path) -> None:
    """Load and the refused rotation must share one forensic copy.

    ``mutate_plan`` quarantines on a degraded load, and the save that follows
    meets the same unparseable bytes again in the refused rotation. Copying
    twice would leave two identical files for one corruption.
    """
    path, backup, good = _seed_corrupt_primary(tmp_path)

    plan_persistence.mutate_plan(
        lambda current: current["queue_order"].append("review::d.py::issue-4"),
        path,
    )

    quarantined = _quarantined(tmp_path)
    assert len(quarantined) == 1, quarantined
    assert quarantined[0].read_text(encoding="utf-8") == "{ not json"
    assert json.loads(backup.read_text(encoding="utf-8")) == good
    written = plan_persistence.load_plan(path)
    assert "review::d.py::issue-4" in written["queue_order"]

def test_backup_temp_files_are_unique_per_write(tmp_path: Path, monkeypatch) -> None:
    """A fixed ``.tmp`` name let two concurrent writers share one file."""
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def _spy(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return fd, name

    monkeypatch.setattr(tempfile, "mkstemp", _spy)

    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    path.write_text(json.dumps(_plan(["from-a"])), encoding="utf-8")
    assert plan_persistence._atomic_backup(path, backup) is True

    path.write_text(json.dumps(_plan(["from-b"])), encoding="utf-8")
    assert plan_persistence._atomic_backup(path, backup) is True

    assert len(created) == 2
    assert created[0] != created[1]
    assert all(Path(name).parent == tmp_path for name in created)
    assert not list(tmp_path.glob("*.tmp"))

def test_an_interrupted_backup_leaves_no_temp_file(tmp_path: Path, monkeypatch) -> None:
    """A ``KeyboardInterrupt`` mid-write must not strand the temp file.

    ``except OSError`` cleaned up after a failed write but not after an
    interrupted one, and interruption is the likelier case here: the write is
    short and it happens inside a long scan, which is exactly when a user hits
    Ctrl-C. The stranded ``plan.json.bak.<rand>.tmp`` then sits in the state
    directory forever, and the next scan reports it as unexplained residue.
    """
    path = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    path.write_text(json.dumps(_plan(["from-a"])), encoding="utf-8")

    def _interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", _interrupt)

    with pytest.raises(KeyboardInterrupt):
        plan_persistence._atomic_backup(path, backup)

    assert not list(tmp_path.glob("*.tmp"))
    assert not backup.exists()


def test_two_writers_do_not_share_one_temp_file(tmp_path: Path, monkeypatch) -> None:
    """Two rotations of one backup path must not fight over a single temp file.

    Writer A is parked inside its ``fsync`` while writer B runs a complete
    rotation against the same backup. With a fixed ``plan.json.bak.tmp`` name,
    B opens and truncates the file A is still writing, renames it into place,
    and A's own rename then fails because the temp file it named is gone. With
    a per-write temp file both rotations succeed and the backup holds one
    complete document.
    """
    primary_a = tmp_path / "a" / "plan.json"
    primary_b = tmp_path / "b" / "plan.json"
    primary_a.parent.mkdir()
    primary_b.parent.mkdir()
    primary_a.write_text(json.dumps(_plan(["from-a"])), encoding="utf-8")
    primary_b.write_text(json.dumps(_plan(["from-b"])), encoding="utf-8")
    backup = tmp_path / "plan.json.bak"

    a_entered_fsync = threading.Event()
    release_a = threading.Event()
    real_fsync = os.fsync
    parked = {"a": False}

    def _fsync_spy(fd: int) -> None:
        if threading.current_thread().name == "writer-a" and not parked["a"]:
            parked["a"] = True
            a_entered_fsync.set()
            assert release_a.wait(10), "writer A was never released"
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fsync_spy)

    results: dict[str, object] = {}

    def writer_a() -> None:
        try:
            results["a"] = plan_persistence._atomic_backup(primary_a, backup)
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion
            results["a"] = exc

    thread = threading.Thread(target=writer_a, name="writer-a")
    thread.start()
    assert a_entered_fsync.wait(10), "writer A never reached its fsync"

    results["b"] = plan_persistence._atomic_backup(primary_b, backup)
    release_a.set()
    thread.join(10)

    assert not thread.is_alive()
    assert results == {"a": True, "b": True}, results
    assert json.loads(backup.read_text(encoding="utf-8")) == _plan(["from-a"])
    assert not list(tmp_path.glob("*.tmp"))


def test_plan_quarantine_never_writes_through_a_symlink(tmp_path):
    """A repo-shipped ``plan.json.corrupted`` link must not be followed."""
    from amussis.engine._plan import persistence as plan_persistence

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    outside = tmp_path / "outside.txt"
    plan = state_dir / "plan.json"
    plan.write_text("not json", encoding="utf-8")
    (state_dir / "plan.json.corrupted").symlink_to(outside)

    preserved = plan_persistence._quarantine_copy(plan)

    assert not outside.exists(), "the quarantine copy followed the symlink"
    assert preserved is not None
    assert preserved.read_text(encoding="utf-8") == "not json"
