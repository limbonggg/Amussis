"""Read-only SQLite connections: correct under writers, immutable only when proven."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from amussis.base.exception_sets import StateStorageReadOnlyError
from amussis.engine._state import sqlite_connection
from amussis.engine._state.sqlite_support import open_sqlite_connection

_SIDECARS = ("-wal", "-shm", "-journal")


def _readonly_error() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("attempt to write a readonly database")
    exc.sqlite_errorcode = sqlite3.SQLITE_READONLY
    return exc


class _ProbeFailingConnection:
    """Delegate PRAGMA setup to a real connection, fail the WAL read probe."""

    def __init__(self, error: sqlite3.OperationalError) -> None:
        self._inner = sqlite3.connect(":memory:")
        self._error = error
        self.closed = False

    def execute(self, sql: str, *args: object):
        if sql == sqlite_connection._READ_PROBE_SQL:
            raise self._error
        return self._inner.execute(sql, *args)

    def close(self) -> None:
        self.closed = True
        self._inner.close()


def _make_wal_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO t (value) VALUES ('before')")
        conn.commit()
    finally:
        conn.close()
    for suffix in _SIDECARS:
        with contextlib.suppress(OSError):
            Path(f"{path}{suffix}").unlink()


def _sidecars(path: Path) -> list[str]:
    return [f"{path.name}{suffix}" for suffix in _SIDECARS if Path(f"{path}{suffix}").exists()]


def test_read_only_connection_reads_committed_frames_from_a_wal(
    tmp_path: Path,
) -> None:
    """A ``-wal`` is read through the ordinary connection, never ``immutable``.

    A sidecar proves unmerged committed frames exist. The immutable reader
    would ignore them, so a database with a sidecar must take the ordinary
    ``mode=ro`` path and see the newer row.
    """
    db = tmp_path / "state.db"
    _make_wal_db(db)
    writer = sqlite3.connect(str(db))
    try:
        writer.execute("INSERT INTO t (value) VALUES ('after')")
        writer.commit()
        assert _sidecars(db), "the writer leaves a -wal behind"
        reader = open_sqlite_connection(db, read_only=True)
        try:
            values = [
                row[0] for row in reader.execute("SELECT value FROM t ORDER BY id")
            ]
        finally:
            reader.close()
    finally:
        writer.close()
    assert values == ["before", "after"]


def test_quiescent_read_only_open_creates_no_sidecars_in_writable_dir(
    tmp_path: Path,
) -> None:
    """Read-only inspection must leave a writable state directory unchanged.

    ``state stats``/``state verify`` inspect owned databases without creating
    sidecars (``docs/reference/stability.md``); the immutable open is what
    keeps that true in a writable ``.amussis``.
    """
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    db = state_dir / "state.db"
    _make_wal_db(db)
    assert _sidecars(db) == []
    before = sorted(path.name for path in state_dir.iterdir())

    conn = open_sqlite_connection(db, read_only=True)
    try:
        assert conn.execute("SELECT value FROM t ORDER BY id").fetchall() == [
            ("before",)
        ]
    finally:
        conn.close()

    assert sorted(path.name for path in state_dir.iterdir()) == before


def test_quiescent_open_falls_back_to_ordinary_when_immutable_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Media that refuses the immutable open still gets a working read."""
    db = tmp_path / "state.db"
    _make_wal_db(db)
    plain = sqlite3.connect(":memory:")
    attempts: list[bool] = []

    def fake_connect(path: Path, *, immutable: bool) -> sqlite3.Connection:
        attempts.append(immutable)
        if immutable:
            raise sqlite3.OperationalError("immutable open unsupported")
        return plain

    monkeypatch.setattr(sqlite_connection, "_connect_read_only", fake_connect)
    conn = open_sqlite_connection(db, read_only=True)
    try:
        assert conn is plain
        assert attempts == [True, False]
    finally:
        conn.close()


def test_readonly_wal_open_refuses_immutable_when_a_sidecar_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``-wal`` may hold committed frames an immutable reader would skip."""
    db = tmp_path / "state.db"
    db.write_bytes(b"")
    Path(f"{db}-wal").write_bytes(b"")
    first = _ProbeFailingConnection(_readonly_error())
    attempts: list[bool] = []

    def fake_connect(path: Path, *, immutable: bool) -> sqlite3.Connection:
        attempts.append(immutable)
        return first

    monkeypatch.setattr(sqlite_connection, "_connect_read_only", fake_connect)
    with pytest.raises(StateStorageReadOnlyError):
        open_sqlite_connection(db, read_only=True)
    assert attempts == [False]
    assert first.closed
