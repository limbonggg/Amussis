"""Regression tests for the SQLite state storage fixes.

Each test pins one failure class from the state-layer review: per-file DB
selection, schema-version/ownership checks, read-only access without sidecars,
fail-closed reads, mirror/forced-backend dual-store behavior, symlink/sidecar
containment, connection cleanup, and migration/export integrity.
"""

from __future__ import annotations

import contextlib
import gc
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from amussis.base.exception_sets import (
    StateMigrationConflictError,
    StateReservedKeyError,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    StateStorageReadOnlyError,
    UntrustedStateDirectoryError,
)
from amussis.engine._state import (
    persistence,
    sqlite_support as support,
    sqlite_transfer,
)
from amussis.engine._state.persistence import load_state, mutate_state, save_state
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import (
    SCHEMA_VERSION,
    export_sqlite_to_json,
    load_state_sqlite,
    migrate_json_to_sqlite,
    query_work_items_sqlite,
    read_content_sha256_sqlite,
    save_state_sqlite,
    state_db_path,
)
from amussis.tests._hermetic_state import child_sandbox_env

REPO_ROOT = Path(__file__).resolve().parents[3]


def _state(*extra_items: int, scan_count: int = 3) -> dict[str, object]:
    state = json.loads(json.dumps(empty_state()))
    state["scan_count"] = scan_count
    items = state["work_items"]
    assert isinstance(items, dict)
    items["unused::pkg/a.py::foo"] = {
        "id": "unused::pkg/a.py::foo",
        "status": "open",
        "detector": "unused",
        "file": "pkg/a.py",
        "tier": 1,
        "confidence": "high",
        "summary": "Unused foo",
        "detail": {"line": 10},
    }
    for index in extra_items:
        item_id = f"unused::pkg/extra_{index}.py::fn"
        items[item_id] = {
            "id": item_id,
            "status": "open",
            "detector": "unused",
            "file": f"pkg/extra_{index}.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Extra {index}",
        }
    state["issues"] = items
    return state


def _write_json(path: Path, state: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def _checkpoint_and_remove_sidecars(db_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def _stage_closed_wal_state(
    tmp_path: Path, target_db: Path
) -> tuple[bytes, bytes, bytes]:
    """Stage a valid database whose committed state lives in WAL frames."""
    source_db = tmp_path / "wal-source" / "state.db"
    save_state_sqlite(source_db, _state())
    reader = sqlite3.connect(str(source_db))
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM state_meta").fetchone()
        save_state_sqlite(source_db, _state(scan_count=4))
        db_bytes = source_db.read_bytes()
        wal_bytes = Path(f"{source_db}-wal").read_bytes()
        shm_bytes = Path(f"{source_db}-shm").read_bytes()
    finally:
        reader.close()
    target_db.parent.mkdir(parents=True, exist_ok=True)
    target_db.write_bytes(db_bytes)
    Path(f"{target_db}-wal").write_bytes(wal_bytes)
    Path(f"{target_db}-shm").write_bytes(shm_bytes)
    return db_bytes, wal_bytes, shm_bytes


def _install_second_sidecar_rename_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    real_replace = os.replace
    failed = {"count": 0}

    def failing_replace(src, dst, *args, **kwargs):
        if str(src).endswith("-shm"):
            failed["count"] += 1
            raise OSError("simulated ENOSPC parking a sidecar")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(sqlite_transfer.os, "replace", failing_replace)
    return failed


def _set_pragma(db_path: Path, pragma: str, value: int) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(f"PRAGMA {pragma} = {value}")


def _scramble_owned_pages(db_path: Path) -> None:
    """Scramble the pages of an existing owned database, keeping its header.

    The header (application_id/user_version) stays intact so ownership is
    still provable; only the body is damaged. This is what a real interrupted
    or damaged owned database looks like, and it is the case the write door is
    allowed to quarantine while reads fail closed.
    """
    _checkpoint_and_remove_sidecars(db_path)
    raw = bytearray(db_path.read_bytes())
    assert len(raw) > 4096
    raw[4096:] = b"\xAB" * (len(raw) - 4096)
    db_path.write_bytes(bytes(raw))


def _corrupt_owned_db(db_path: Path) -> None:
    save_state_sqlite(db_path, _state())
    _scramble_owned_pages(db_path)


def _corrupt_owned_db_for(db_path: Path, state: dict[str, object]) -> None:
    save_state_sqlite(db_path, state)
    _scramble_owned_pages(db_path)


def test_state_db_path_is_per_file_and_rejects_basename_state_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    assert state_db_path(state_dir / "state.json") == state_dir / "state.db"
    assert state_db_path(state_dir / "foo.json") == state_dir / "foo.db"
    assert state_db_path(state_dir / "state-python.json") == state_dir / "state-python.db"

    with pytest.raises(StateStoragePathError):
        state_db_path(state_dir / "state.db")
    with pytest.raises(StateStoragePathError):
        state_db_path(state_dir / "state")

    # A state file whose basename is already state.db must never be rewritten
    # as SQLite or backed up by the JSON fallback.
    state_dir.mkdir()
    raw_state_db = state_dir / "state.db"
    raw_state_db.write_text('{"keep": true}\n', encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    with pytest.raises(StateStoragePathError):
        save_state(_state(), raw_state_db)
    with pytest.raises(StateStoragePathError):
        load_state(raw_state_db)
    assert raw_state_db.read_text(encoding="utf-8") == '{"keep": true}\n'
    assert not raw_state_db.with_name("state.db.bak").exists()
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_foreign_state_db_is_untouched_by_explicit_custom_state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    data_json = state_dir / "data.json"
    _write_json(data_json, _state())
    foreign_state_db = state_dir / "state.db"
    foreign_bytes = b"unrelated state.db sentinel bytes"
    foreign_state_db.write_bytes(foreign_bytes)
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)

    loaded = load_state(data_json)
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    save_state(loaded, data_json)

    assert foreign_state_db.exists()
    assert foreign_state_db.read_bytes() == foreign_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))
    assert not (state_dir / "data.db").exists()


def test_per_file_migrations_do_not_collide_or_touch_foreign_state_db(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    foreign_state_db = state_dir / "state.db"
    foreign_bytes = b"do not touch this state.db"
    foreign_state_db.write_bytes(foreign_bytes)

    alpha_json = state_dir / "alpha.json"
    beta_json = state_dir / "beta.json"
    _write_json(alpha_json, _state(scan_count=11))
    beta_json_state = _state(scan_count=22)
    beta_json_state["work_items"] = {
        "smells::pkg/b.py::bar": {
            "id": "smells::pkg/b.py::bar",
            "status": "fixed",
            "detector": "smells",
            "file": "pkg/b.py",
            "tier": 2,
            "confidence": "medium",
            "summary": "Long bar",
        }
    }
    beta_json_state["issues"] = beta_json_state["work_items"]
    _write_json(beta_json, beta_json_state)

    alpha_db = migrate_json_to_sqlite(alpha_json)
    beta_db = migrate_json_to_sqlite(beta_json)
    assert alpha_db == state_dir / "alpha.db"
    assert beta_db == state_dir / "beta.db"
    assert load_state_sqlite(alpha_db)["scan_count"] == 11
    assert load_state_sqlite(beta_db)["scan_count"] == 22
    assert list(load_state_sqlite(alpha_db)["work_items"]) == ["unused::pkg/a.py::foo"]
    assert list(load_state_sqlite(beta_db)["work_items"]) == ["smells::pkg/b.py::bar"]
    assert foreign_state_db.read_bytes() == foreign_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_future_user_version_rejected_everywhere_without_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_db_path(state_dir / "state.json")
    save_state_sqlite(db_path, _state())
    _set_pragma(db_path, "user_version", 99)
    before_bytes = db_path.read_bytes()

    with pytest.raises(StateStorageForwardIncompatibleError):
        load_state_sqlite(db_path)
    with pytest.raises(StateStorageForwardIncompatibleError):
        save_state_sqlite(db_path, _state(1))
    with pytest.raises(StateStorageForwardIncompatibleError):
        query_work_items_sqlite(db_path, status="open")
    with pytest.raises(StateStorageForwardIncompatibleError):
        read_content_sha256_sqlite(db_path)
    export_target = tmp_path / "export.json"
    with pytest.raises(StateStorageForwardIncompatibleError):
        export_sqlite_to_json(db_path, export_target)
    assert not export_target.exists()

    # Auto-detected loads and persistence saves must fail closed too, without
    # quarantining or resetting the newer database.
    state_json = state_dir / "state.json"
    _write_json(state_json, _state(scan_count=77))
    state_json_bytes = state_json.read_bytes()
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
    with pytest.raises(StateStorageForwardIncompatibleError):
        load_state(state_json)
    assert state_json.read_bytes() == state_json_bytes
    state_json.unlink()
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    with pytest.raises(StateStorageForwardIncompatibleError):
        save_state(_state(2), state_json)

    assert db_path.read_bytes() == before_bytes
    assert not state_json.exists()
    assert not list(state_dir.glob("state.db.corrupt.*"))
    assert not list(state_dir.glob("state.json.bak"))
    assert _read_user_version(db_path) == 99


def _read_user_version(db_path: Path) -> int:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def test_wal_uncheckpointed_future_version_rejected_without_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_db_path(state_dir / "state.json")
    save_state_sqlite(db_path, _state())
    original_items = load_state_sqlite(db_path)["work_items"]

    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("PRAGMA user_version = 99")
        raw_header = support.read_sqlite_header(db_path)
        assert raw_header is not None
        # The main database header still says version 1: the version change
        # lives only in the -wal commit frame.
        assert raw_header.user_version == SCHEMA_VERSION
        assert Path(f"{db_path}-wal").exists()

        with pytest.raises(StateStorageForwardIncompatibleError):
            load_state_sqlite(db_path)
        with pytest.raises(StateStorageForwardIncompatibleError):
            query_work_items_sqlite(db_path)
        with pytest.raises(StateStorageForwardIncompatibleError):
            read_content_sha256_sqlite(db_path)
        with pytest.raises(StateStorageForwardIncompatibleError):
            save_state_sqlite(db_path, _state(1))
        with pytest.raises(StateStorageForwardIncompatibleError):
            export_sqlite_to_json(db_path, state_dir / "out.json")

        assert not list(state_dir.glob("state.db.corrupt.*"))
        rows = writer.execute(
            "SELECT payload_json FROM work_items ORDER BY rowid ASC"
        ).fetchall()
        assert [json.loads(row[0])["id"] for row in rows] == list(original_items)
    finally:
        writer.close()

    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    with pytest.raises(StateStorageForwardIncompatibleError):
        save_state(_state(2), state_dir / "state.json")
    assert _read_user_version(db_path) == 99
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_wal_uncheckpointed_schema_mismatch_fails_closed_and_save_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_db_path(state_dir / "state.json")
    save_state_sqlite(db_path, _state())

    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("ALTER TABLE state_meta RENAME TO state_meta_legacy")
        writer.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, wrong TEXT)")
        writer.execute("COMMIT")
        header = support.read_sqlite_header(db_path)
        assert header is not None
        assert header.application_id == support.SQLITE_APPLICATION_ID
        assert header.user_version == SCHEMA_VERSION

        with pytest.raises(StateStorageCorruptError):
            load_state_sqlite(db_path)
        with pytest.raises(StateStorageCorruptError):
            query_work_items_sqlite(db_path)
        with pytest.raises(StateStorageCorruptError):
            read_content_sha256_sqlite(db_path)
        with pytest.raises(StateStorageCorruptError):
            save_state_sqlite(db_path, _state(1))
        export_target = state_dir / "export.json"
        with pytest.raises(StateStorageCorruptError):
            export_sqlite_to_json(db_path, export_target)
        assert not export_target.exists()
        assert not list(state_dir.glob("state.db.corrupt.*"))
        count = writer.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]
        assert count == 1
    finally:
        writer.close()

    # A direct write does not quarantine; the persistence write door recovers
    # an owned corrupt DB by moving it aside and retrying a clean save.
    with pytest.raises(StateStorageCorruptError):
        save_state_sqlite(db_path, _state(1))
    state_json = state_dir / "state.json"
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    save_state(_state(42), state_json)
    quarantined = list(state_dir.glob("state.db.corrupt.*"))
    assert quarantined
    assert load_state_sqlite(db_path)["work_items"].get(
        "unused::pkg/extra_42.py::fn"
    ) is not None
    assert state_json.exists()


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX read-only directory/file mode semantics are not portable to Windows",
)
def test_read_only_db_in_read_only_dir_loads_and_queries_without_sidecars(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_db_path(state_dir / "state.json")
    original = _state()
    save_state_sqlite(db_path, original)
    _checkpoint_and_remove_sidecars(db_path)
    db_path.chmod(0o444)
    state_dir.chmod(0o555)
    try:
        before = sorted(path.name for path in state_dir.iterdir())
        loaded = load_state_sqlite(db_path)
        assert loaded == original
        items = query_work_items_sqlite(db_path, status="open")
        assert [item["id"] for item in items] == ["unused::pkg/a.py::foo"]
        after = sorted(path.name for path in state_dir.iterdir())
        assert after == before
        assert not any(
            Path(f"{db_path}{suffix}").exists()
            for suffix in ("-wal", "-shm", "-journal")
        )
    finally:
        state_dir.chmod(0o755)
        db_path.chmod(0o644)


def test_read_errors_are_typed_and_never_fall_back_to_stale_json(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    db_path = state_db_path(state_json)
    stale = _state(scan_count=1)
    _write_json(state_json, stale)
    stale_bytes = state_json.read_bytes()

    # Corrupt owned DB with a valid older JSON mirror: typed error, not the
    # stale JSON and no quarantine on the read path. Ownership is proven by
    # the intact header; only the pages are damaged.
    _corrupt_owned_db_for(db_path, stale)
    corrupt_bytes = db_path.read_bytes()
    with pytest.raises(StateStorageCorruptError):
        load_state(state_json)
    assert state_json.read_bytes() == stale_bytes
    assert db_path.read_bytes() == corrupt_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))

    # Unreadable permissions are a typed read-only error, never a JSON
    # fallback and never a sidecar-creating open. POSIX mode bits are the
    # portable way to make open(2) fail without relying on SQLite errors.
    if os.name == "posix" and os.geteuid() != 0:
        db_path.unlink()
        save_state_sqlite(db_path, _state())
        _checkpoint_and_remove_sidecars(db_path)
        _write_json(state_json, stale)
        stale_bytes = state_json.read_bytes()
        db_path.chmod(0o000)
        try:
            with pytest.raises(StateStorageReadOnlyError):
                load_state(state_json)
        finally:
            db_path.chmod(0o644)
        assert state_json.read_bytes() == stale_bytes
        assert not any(
            Path(f"{db_path}{suffix}").exists()
            for suffix in ("-wal", "-shm", "-journal")
        )
        assert not list(state_dir.glob("state.db.corrupt.*"))


def test_mirror_write_failure_warns_and_db_commit_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    db_path = state_db_path(state_json)
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    save_state(_state(), state_json)
    mirror_before = state_json.read_bytes()

    updated = load_state(state_json)
    updated["work_items"]["unused::pkg/mirror.py::fn"] = {
        "id": "unused::pkg/mirror.py::fn",
        "status": "open",
        "detector": "unused",
        "file": "pkg/mirror.py",
        "tier": 1,
        "confidence": "high",
        "summary": "New mirror failure item",
    }
    updated["issues"] = updated["work_items"]

    def _fail_mirror(*args: object, **kwargs: object) -> None:
        raise OSError("simulated disk full for JSON mirror")

    monkeypatch.setattr(persistence, "safe_write_text", _fail_mirror)
    save_state(updated, state_json)

    captured = capsys.readouterr()
    assert "SQLite state saved" in captured.err
    assert "JSON mirror" in captured.err
    assert state_json.read_bytes() == mirror_before
    committed = load_state_sqlite(db_path)
    assert "unused::pkg/mirror.py::fn" in committed["work_items"]


def test_forced_json_mutation_preserves_sqlite_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    db_path = state_db_path(state_json)
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    save_state(_state(), state_json)
    db_before = db_path.read_bytes()

    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "json")
    loaded = load_state(state_json)
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    mutate_state(
        lambda state: state["work_items"].__setitem__(
            "unused::pkg/json_only.py::fn",
            {
                "id": "unused::pkg/json_only.py::fn",
                "status": "open",
                "detector": "unused",
                "file": "pkg/json_only.py",
                "tier": 1,
                "confidence": "high",
                "summary": "JSON backend only",
            },
        ),
        state_json,
    )

    assert db_path.exists()
    assert db_path.read_bytes() == db_before
    assert "unused::pkg/json_only.py::fn" in json.loads(
        state_json.read_text(encoding="utf-8")
    )["work_items"]
    assert "unused::pkg/json_only.py::fn" not in load_state_sqlite(db_path)["work_items"]
    assert not list(state_dir.glob("state.db.corrupt.*"))


@pytest.mark.skipif(
    os.name == "nt",
    reason="creating symlinks needs a privilege Windows CI does not grant",
)
def test_symlinked_db_and_sidecar_refused_without_touching_victim(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.sqlite"
    with contextlib.closing(sqlite3.connect(str(victim))) as conn:
        conn.execute("CREATE TABLE victim_data (value TEXT)")
        conn.execute("INSERT INTO victim_data VALUES ('precious')")
        conn.commit()
    victim_bytes = victim.read_bytes()

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    db_path = state_db_path(state_json)
    db_path.symlink_to(victim)

    with pytest.raises(UntrustedStateDirectoryError):
        migrate_json_to_sqlite(state_json)
    with pytest.raises(UntrustedStateDirectoryError):
        save_state_sqlite(db_path, _state(1))
    with pytest.raises(UntrustedStateDirectoryError):
        load_state_sqlite(db_path)
    assert db_path.is_symlink()
    assert victim.read_bytes() == victim_bytes

    with contextlib.closing(sqlite3.connect(str(victim))) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        rows = conn.execute("SELECT value FROM victim_data").fetchall()
    assert tables == {"victim_data"}
    assert rows == [("precious",)]

    other_db = state_dir / "other.db"
    save_state_sqlite(other_db, _state())
    _checkpoint_and_remove_sidecars(other_db)
    other_victim = tmp_path / "victim-sidecar.txt"
    other_victim.write_text("sidecar target", encoding="utf-8")
    sidecar = Path(f"{other_db}-wal")
    sidecar.symlink_to(other_victim)
    with pytest.raises(UntrustedStateDirectoryError):
        save_state_sqlite(other_db, _state(2))
    with pytest.raises(UntrustedStateDirectoryError):
        load_state_sqlite(other_db)
    assert sidecar.is_symlink()
    assert other_victim.read_text(encoding="utf-8") == "sidecar target"


def test_corrupt_open_emits_no_resource_warning_subprocess(tmp_path: Path) -> None:
    """Corrupt reads and recovery writes close every SQLite connection.

    The child runs under ``-W error::ResourceWarning`` and turns any
    resource warning reported through ``sys.unraisablehook`` into a nonzero
    exit, so an unclosed connection cannot hide as an ignored message.
    """
    script = r"""
import contextlib
import gc
import os
import sys
import tempfile
from pathlib import Path

from amussis.base.exception_sets import CommandError
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state
from amussis.engine._state.sqlite_store import (
    load_state_sqlite,
    query_work_items_sqlite,
    read_content_sha256_sqlite,
)

warnings_seen = []
def hook(unraisable):
    problems = warnings_seen + [unraisable.exc_value]
    sys.stderr.write("UNRAISABLE:" + repr(problems) + "\n")
    os._exit(7)
sys.unraisablehook = hook

with tempfile.TemporaryDirectory() as td:
    state_dir = Path(td) / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    db_path = state_dir / "state.db"
    db_path.write_bytes(b"corrupt sqlite bytes")
    for call in (
        lambda: load_state_sqlite(db_path),
        lambda: query_work_items_sqlite(db_path),
        lambda: read_content_sha256_sqlite(db_path),
    ):
        try:
            call()
        except CommandError:
            pass
        gc.collect()
    try:
        save_state(empty_state(), state_json)
    except CommandError:
        pass
    gc.collect()
    db_path.write_bytes(b"corrupt again")
    try:
        load_state(state_json)
    except CommandError:
        pass
    gc.collect()
print("CLEAN")
"""
    env = {**os.environ, **child_sandbox_env()}
    result = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-W", "error::ResourceWarning", "-B", "-c", script],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "CLEAN", result.stdout + result.stderr
    assert "UNRAISABLE" not in result.stderr


def test_migration_sha_parity_and_reserved_key_rejection(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    original = _state()
    _write_json(state_json, original)

    db_path = migrate_json_to_sqlite(state_json)
    digest = read_content_sha256_sqlite(db_path)
    assert digest is not None
    assert digest == support.state_content_sha256(original)

    for reserved_key in (
        "__amussis_present_tables__",
        "__amussis_content_sha256__",
    ):
        bad = _state()
        bad[reserved_key] = []
        bad_json = state_dir / f"bad-{reserved_key}.json"
        _write_json(bad_json, bad)
        target_db = state_dir / f"bad-{reserved_key}.db"
        with pytest.raises(StateReservedKeyError):
            migrate_json_to_sqlite(bad_json, target_db)
        assert not target_db.exists()
        with pytest.raises(StateReservedKeyError):
            save_state_sqlite(state_dir / "direct-bad.db", bad)
        assert not (state_dir / "direct-bad.db").exists()


def test_migrate_recovers_owned_corrupt_db_and_refuses_unowned_or_future(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    state = _state()
    _write_json(state_json, state)
    db_path = state_db_path(state_json)
    _corrupt_owned_db(db_path)

    written = migrate_json_to_sqlite(state_json)
    assert written == db_path
    assert read_content_sha256_sqlite(db_path) == support.state_content_sha256(state)
    assert load_state_sqlite(db_path) == state
    assert list(state_dir.glob("state.db.corrupt.*"))

    # A headerless non-SQLite file is not an Amussis database: the migration
    # refuses instead of quarantining or overwriting it.
    headerless_dir = tmp_path / ".amussis-headerless"
    headerless_dir.mkdir()
    headerless_json = headerless_dir / "state.json"
    _write_json(headerless_json, state)
    headerless_db = state_db_path(headerless_json)
    headerless_bytes = b"corrupt owned state.db bytes"
    headerless_db.write_bytes(headerless_bytes)
    with pytest.raises(StateStorageOwnershipError):
        migrate_json_to_sqlite(headerless_json)
    assert headerless_db.read_bytes() == headerless_bytes
    assert not list(headerless_dir.glob("state.db.corrupt.*"))

    unowned_dir = tmp_path / "other"
    unowned_dir.mkdir()
    unowned_target = unowned_dir / "state.db"
    unowned_bytes = b"not an amussis database"
    unowned_target.write_bytes(unowned_bytes)
    other_json = unowned_dir / "data.json"
    _write_json(other_json, _state())
    with pytest.raises(StateStorageOwnershipError):
        migrate_json_to_sqlite(other_json, unowned_target)
    assert unowned_target.read_bytes() == unowned_bytes
    assert not list(unowned_dir.glob("state.db.corrupt.*"))

    future_json = state_dir / "future.json"
    future_db = state_db_path(future_json)
    _write_json(future_json, _state())
    save_state_sqlite(future_db, _state(scan_count=8))
    _set_pragma(future_db, "user_version", 99)
    future_bytes = future_db.read_bytes()
    with pytest.raises(StateStorageForwardIncompatibleError):
        migrate_json_to_sqlite(future_json)
    assert future_db.read_bytes() == future_bytes
    assert not list(state_dir.glob("future.db.corrupt.*"))


def test_canonical_migration_noop_mutation_skips_write_and_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)
    monkeypatch.delenv("AMUSSIS_COMPACT_STATE", raising=False)
    save_state(_state(), state_json)

    db_path = migrate_json_to_sqlite(state_json)
    assert db_path == state_db_path(state_json)
    assert read_content_sha256_sqlite(db_path) is not None
    state_before = state_json.read_bytes()
    json_mtime = state_json.stat().st_mtime_ns
    db_mtime = db_path.stat().st_mtime_ns
    backup = state_json.with_name("state.json.bak")
    assert not backup.exists()

    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    mutate_state(lambda state: None, state_json)

    assert state_json.read_bytes() == state_before
    assert state_json.stat().st_mtime_ns == json_mtime
    assert db_path.stat().st_mtime_ns == db_mtime
    assert not backup.exists()
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_migration_conflict_requires_force_and_backs_up_previous_db(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    json_a = state_dir / "a.json"
    json_b = state_dir / "b.json"
    state_a = _state(scan_count=1)
    state_b = _state(scan_count=2)
    _write_json(json_a, state_a)
    _write_json(json_b, state_b)
    db_path = migrate_json_to_sqlite(json_b)

    with pytest.raises(StateMigrationConflictError):
        migrate_json_to_sqlite(json_a, db_path)
    assert load_state_sqlite(db_path) == state_b
    backup = db_path.with_name(f"{db_path.name}.bak")
    assert not backup.exists()

    migrate_json_to_sqlite(json_a, db_path, force=True)
    assert load_state_sqlite(db_path) == state_a
    assert backup.exists()
    assert load_state_sqlite(backup) == state_b


def test_export_preserves_mode_and_lf_newline(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    original = _state()
    _write_json(state_json, original)
    db_path = migrate_json_to_sqlite(state_json)

    target = state_dir / "export.json"
    target.write_text('{"stale": true}\n', encoding="utf-8")
    target.chmod(0o640)
    backup = target.with_name("export.json.bak")

    export_sqlite_to_json(db_path, target, compact=False, force=True)
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o640
    payload = target.read_bytes()
    assert payload.endswith(b"\n")
    assert not payload.endswith(b"\r\n")
    assert b"\r" not in payload
    assert json.loads(payload.decode("utf-8")) == original
    assert backup.exists()
    assert json.loads(backup.read_text(encoding="utf-8")) == {"stale": True}


def test_headerless_file_at_state_slot_is_not_quarantined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ownership is proven by content, not by directory membership.

    A non-SQLite file sitting at ``.amussis/state.db`` is not an Amussis
    database: a write must refuse instead of renaming it aside and writing a
    fresh database over its slot.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    db_path = state_db_path(state_json)
    foreign_bytes = b"a foreign file that is not a sqlite database"
    db_path.write_bytes(foreign_bytes)
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")

    with pytest.raises(StateStorageOwnershipError):
        save_state(_state(), state_json)

    assert db_path.read_bytes() == foreign_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_foreign_table_bearing_sqlite_inside_state_dir_is_inactive_and_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreign SQLite database inside ``.amussis`` is never active or modified.

    ``application_id = 0`` with a table is somebody else's database even at the
    state slot: auto-detection must fall back to JSON (like ``state stats``)
    rather than failing closed on a file the command never claimed.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    db_path = state_db_path(state_json)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("CREATE TABLE other_app (value TEXT)")
        conn.execute("INSERT INTO other_app (value) VALUES ('foreign')")
        conn.commit()
    foreign_bytes = db_path.read_bytes()
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)

    loaded = load_state(state_json)
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    save_state(loaded, state_json)

    assert db_path.read_bytes() == foreign_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_pre_existing_uninitialized_sqlite_file_is_refused_not_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An uninitialized (application_id=0) database is refused, not adopted.

    SQLite created it and nobody claimed it. The header does not identify
    Amussis state, so a write must fail closed and leave the file alone --
    table-free or not -- rather than rewriting it in place.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    db_path = state_db_path(state_json)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("CREATE TABLE scratch (value TEXT)")
        conn.execute("DROP TABLE scratch")
        conn.commit()
    before_bytes = db_path.read_bytes()
    monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")

    with pytest.raises(StateStorageOwnershipError):
        save_state(_state(), state_json)

    assert db_path.read_bytes() == before_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_auto_mode_treats_uninitialized_sqlite_file_as_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auto-detection ignores an uninitialized database; JSON remains active."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    _write_json(state_json, _state())
    db_path = state_db_path(state_json)
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("CREATE TABLE scratch (value TEXT)")
        conn.commit()
    before_bytes = db_path.read_bytes()
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)

    loaded = load_state(state_json)
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    save_state(loaded, state_json)

    assert db_path.read_bytes() == before_bytes
    assert not list(state_dir.glob("state.db.corrupt.*"))


def test_sidecar_parking_restores_earlier_sidecars_when_a_later_rename_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-parked target is restored before the error propagates.

    The target has closed files, so the second-rename failure is simulated
    deterministically on every platform. Parking the ``-wal`` then failing on
    the ``-shm`` must not leave the committed WAL stranded under a hidden
    name: the target has to stay loadable and no hidden
    ``.state.db.old.*`` artifact may remain.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_dir / "state.db"
    db_before, wal_before, shm_before = _stage_closed_wal_state(tmp_path, db_path)
    wal = Path(f"{db_path}-wal")
    shm = Path(f"{db_path}-shm")
    assert wal.exists() and shm.exists()
    assert load_state_sqlite(db_path)["scan_count"] == 4
    db_path.write_bytes(db_before)
    wal.write_bytes(wal_before)
    shm.write_bytes(shm_before)
    assert wal.stat().st_size > 0
    assert shm.stat().st_size > 0

    failed = _install_second_sidecar_rename_failure(monkeypatch)
    with pytest.raises(OSError, match="simulated ENOSPC"):
        sqlite_transfer._park_sidecars(db_path)

    assert failed["count"] == 1
    assert db_path.read_bytes() == db_before
    assert wal.read_bytes() == wal_before
    assert shm.read_bytes() == shm_before
    assert not list(state_dir.glob(".state.db.old.*"))
    loaded = load_state_sqlite(db_path)
    assert loaded["scan_count"] == 4
    assert "unused::pkg/a.py::foo" in loaded["work_items"]


def test_live_wal_sidecar_parking_fails_closed_by_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live WAL parking fails closed without losing committed state.

    On Windows the open WAL handle makes the first rename fail with the real
    sharing violation. On POSIX the first rename succeeds and the simulated
    ``-shm`` failure rolls it back. Both must leave the sidecars, database
    bytes, and committed WAL state intact.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db_path = state_dir / "state.db"
    save_state_sqlite(db_path, _state())
    reader = sqlite3.connect(str(db_path))
    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM state_meta").fetchone()
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        save_state_sqlite(db_path, _state(scan_count=4))
        wal = Path(f"{db_path}-wal")
        shm = Path(f"{db_path}-shm")
        assert wal.exists() and shm.exists()
        assert wal.stat().st_size > 0
        db_before, wal_before, shm_before = (
            db_path.read_bytes(),
            wal.read_bytes(),
            shm.read_bytes(),
        )

        if os.name == "nt":
            with pytest.raises(PermissionError) as exc_info:
                sqlite_transfer._park_sidecars(db_path)
            assert getattr(exc_info.value, "winerror", None) == 32
        else:
            failed = _install_second_sidecar_rename_failure(monkeypatch)
            with pytest.raises(OSError, match="simulated ENOSPC"):
                sqlite_transfer._park_sidecars(db_path)
            assert failed["count"] == 1

        assert db_path.read_bytes() == db_before
        assert wal.read_bytes() == wal_before
        assert shm.read_bytes() == shm_before
        assert not list(state_dir.glob(".state.db.old.*"))
    finally:
        writer.close()
        reader.close()
    loaded = load_state_sqlite(db_path)
    assert loaded["scan_count"] == 4
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    assert not list(state_dir.glob(".state.db.old.*"))


def test_auto_mode_ignores_headerless_state_db_alongside_state_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A headerless file at the state slot never becomes the active store.

    With auto-detection (no ``AMUSSIS_STATE_BACKEND``), a valid JSON state
    file and a non-SQLite ``state.db`` must resolve to the JSON backend: the
    database is neither read nor claimed, and a write leaves its bytes alone.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_json = state_dir / "state.json"
    original = _state()
    _write_json(state_json, original)
    db_path = state_db_path(state_json)
    foreign_bytes = b"foreign bytes that are not sqlite"
    db_path.write_bytes(foreign_bytes)
    monkeypatch.delenv("AMUSSIS_STATE_BACKEND", raising=False)

    loaded = load_state(state_json)
    assert "unused::pkg/a.py::foo" in loaded["work_items"]
    loaded["work_items"]["unused::pkg/extra_1.py::fn"] = {
        "id": "unused::pkg/extra_1.py::fn",
        "status": "open",
    }
    save_state(loaded, state_json)

    assert db_path.read_bytes() == foreign_bytes
    assert "unused::pkg/extra_1.py::fn" in json.loads(
        state_json.read_text(encoding="utf-8")
    )["work_items"]
    assert not list(state_dir.glob("state.db.corrupt.*"))
