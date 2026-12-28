"""Connection policy for the SQLite state backend.

Read-only connections keep SQLite's ordinary locking; ``immutable=1`` is
reserved for media SQLite itself proves read-only. Writer connections set the
WAL journal mode and durability pragmas. Kept separate from
``sqlite_support`` so the support facade stays within the repository
file-size budget.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from amussis.base.exception_sets import StateStorageReadOnlyError

__all__ = [
    "SIDECAR_SUFFIXES",
    "has_sqlite_sidecars",
    "open_sqlite_connection",
]

#: Suffixes SQLite appends to a database for its journal/WAL artifacts.
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def has_sqlite_sidecars(db_path: Path) -> bool:
    path = Path(db_path)
    return any(Path(f"{path}{suffix}").exists() for suffix in SIDECAR_SUFFIXES)


#: Primary SQLite result code shared by every ``SQLITE_READONLY`` variant.
_SQLITE_READONLY = 8
#: First read that forces the WAL index to initialise.
_READ_PROBE_SQL = "SELECT count(*) FROM sqlite_master"


def _connect_read_only(path: Path, *, immutable: bool) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)


def _configure_read_only(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA foreign_keys = ON")


def _is_readonly_failure(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and code & 0xFF == _SQLITE_READONLY


def _open_immutable_read_only(path: Path) -> sqlite3.Connection:
    try:
        conn = _connect_read_only(path, immutable=True)
    except (sqlite3.Error, OSError) as exc:
        raise StateStorageReadOnlyError(
            f"Could not open SQLite state {path} read-only: {exc}"
        ) from exc
    try:
        _configure_read_only(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _open_read_only_connection(path: Path) -> sqlite3.Connection:
    try:
        conn = _connect_read_only(path, immutable=False)
    except (sqlite3.Error, OSError) as exc:
        raise StateStorageReadOnlyError(
            f"Could not open SQLite state {path} read-only: {exc}"
        ) from exc
    try:
        _configure_read_only(conn)
        conn.execute(_READ_PROBE_SQL).fetchone()
    except sqlite3.OperationalError as exc:
        conn.close()
        if not _is_readonly_failure(exc) or has_sqlite_sidecars(path):
            raise
        return _open_immutable_read_only(path)
    except BaseException:
        conn.close()
        raise
    return conn


def _open_read_write_connection(path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    except (sqlite3.Error, OSError) as exc:
        raise StateStorageReadOnlyError(
            f"Could not open SQLite state {path} for writing: {exc}"
        ) from exc
    try:
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            raise StateStorageReadOnlyError(
                f"SQLite WAL journal mode is unavailable for {path}"
            )
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA foreign_keys = ON")
    except BaseException:
        conn.close()
        raise
    return conn


def open_sqlite_connection(db_path: Path, *, read_only: bool) -> sqlite3.Connection:
    """Open a validated connection, closing it if any PRAGMA setup fails.

    A read-only connection is opened with ``mode=ro`` and ``query_only``, not
    ``immutable=1``: ``immutable`` promises the database file never changes,
    and the absence of ``-wal``/``-shm``/``-journal`` sidecars does not prove
    that.  The sidecar check races a writer that can create a WAL right after
    it, and an immutable connection skips locking and change detection, so it
    could read a torn page or silently miss committed frames.  The ordinary
    connection keeps SQLite's shared locks, which serialize a concurrent
    writer; the cost is one extra lock acquisition per open, on
    header/probe/backup paths rather than a hot loop.

    Proven read-only media is the one case that needs ``immutable``: SQLite
    cannot create the WAL index there and fails the first read with
    ``SQLITE_READONLY``.  That failure is the precondition we can actually
    prove -- this process cannot write, so no writer can start here -- and it
    is the documented use of the flag.  The fallback runs only when no sidecar
    exists: a ``-wal`` holds committed frames an immutable reader would ignore.
    """
    path = Path(db_path)
    if read_only:
        return _open_read_only_connection(path)
    return _open_read_write_connection(path)
