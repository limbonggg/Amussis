"""Read-only SQLite connections: correct under writers, immutable only when proven."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from amussis.engine._state.sqlite_support import open_sqlite_connection

_SIDECARS = ("-wal", "-shm", "-journal")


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
