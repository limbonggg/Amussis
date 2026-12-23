"""Read-only SQLite connections: correct under writers, immutable only when proven."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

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


def test_read_only_connection_sees_commit_written_after_open(tmp_path: Path) -> None:
    """The sidecar check races a writer, so it cannot justify ``immutable``.

    A reader opened when no sidecar exists, followed by a writer that starts
    afterwards: ``immutable=1`` skips change detection and returns only the
    pre-open snapshot. The ordinary ``mode=ro`` connection keeps SQLite's
    shared locks and sees the committed frame.
    """
    db = tmp_path / "state.db"
    _make_wal_db(db)
    assert _sidecars(db) == []
    reader = open_sqlite_connection(db, read_only=True)
    writer = sqlite3.connect(str(db))
    try:
        writer.execute("INSERT INTO t (value) VALUES ('after')")
        writer.commit()
        values = [row[0] for row in reader.execute("SELECT value FROM t ORDER BY id")]
    finally:
        reader.close()
        writer.close()
    assert values == ["before", "after"]


def test_readonly_probe_falls_back_to_immutable_without_sidecars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proven read-only medium retries with ``immutable=1`` once."""
    db = tmp_path / "state.db"
    db.write_bytes(b"")
    first = _ProbeFailingConnection(_readonly_error())
    second = sqlite3.connect(":memory:")
    attempts: list[bool] = []

    def fake_connect(path: Path, *, immutable: bool) -> sqlite3.Connection:
        attempts.append(immutable)
        return second if immutable else first

    monkeypatch.setattr(sqlite_connection, "_connect_read_only", fake_connect)
    conn = open_sqlite_connection(db, read_only=True)
    try:
        assert conn is second
        assert attempts == [False, True]
        assert first.closed
    finally:
        conn.close()


def test_readonly_probe_refuses_immutable_when_a_sidecar_exists(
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
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        open_sqlite_connection(db, read_only=True)
    assert attempts == [False]
    assert first.closed
