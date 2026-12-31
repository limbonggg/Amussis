"""Connection policy for the SQLite state backend.

Read-only inspection of a quiescent database opens it with ``immutable=1`` so
it creates no ``-shm``/``-wal`` sidecars in a writable state directory; the
ordinary ``mode=ro`` connection is used when a sidecar proves unmerged frames
exist. Writer connections set the WAL journal mode and durability pragmas.
Kept separate from ``sqlite_support`` so the support facade stays within the
repository file-size budget.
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


def _connect_read_only_or_raise(path: Path, *, immutable: bool) -> sqlite3.Connection:
    try:
        return _connect_read_only(path, immutable=immutable)
    except (sqlite3.Error, OSError) as exc:
        raise StateStorageReadOnlyError(
            f"Could not open SQLite state {path} read-only: {exc}"
        ) from exc


def _open_immutable_read_only(path: Path) -> sqlite3.Connection:
    conn = _connect_read_only_or_raise(path, immutable=True)
    try:
        _configure_read_only(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _open_ordinary_read_only(path: Path) -> sqlite3.Connection:
    conn = _connect_read_only_or_raise(path, immutable=False)
    try:
        _configure_read_only(conn)
        conn.execute(_READ_PROBE_SQL).fetchone()
    except sqlite3.OperationalError as exc:
        conn.close()
        raise StateStorageReadOnlyError(
            f"SQLite state {path} has sidecars but cannot be read: {exc}"
        ) from exc
    except BaseException:
        conn.close()
        raise
    return conn


def _open_quiescent_read_only(path: Path) -> sqlite3.Connection:
    """Open without touching the directory, falling back when media forbids it.

    ``immutable=1`` is exact for a checkpointed database: a WAL writer creates
    ``-wal`` before committing, so a sidecar-free file needs no journal read
    and ``immutable`` skips the shared-memory index that would otherwise be
    created. Media that refuses the immutable open (a filesystem without the
    required locking, an unusual mount) is retried with the ordinary
    connection, which is the previous behaviour.
    """
    try:
        conn = _open_immutable_read_only(path)
        conn.execute(_READ_PROBE_SQL).fetchone()
        return conn
    except (StateStorageReadOnlyError, sqlite3.Error) as exc:
        if isinstance(exc, sqlite3.Error) and not _is_readonly_failure(exc):
            raise
        return _open_ordinary_read_only(path)
    except OSError:
        return _open_ordinary_read_only(path)


def _open_read_only_connection(path: Path) -> sqlite3.Connection:
    """Open read-only without creating sidecars for a quiescent database.

    The documented contract is that read-only inspection leaves the project
    byte-identical (``docs/reference/stability.md``): ``state stats`` and
    ``state verify`` must not materialize ``-wal``/``-shm`` in a writable
    ``.amussis``. A database with no sidecar is checkpointed, so an immutable
    reader returns the committed content and creates nothing.

    A ``-wal`` is the opposite case: it may hold committed frames an immutable
    reader would silently skip, so the ordinary connection (which joins the WAL
    machinery) is used instead. Creating the shared-memory index there is the
    correct behaviour -- the frames must be read.
    """
    if has_sqlite_sidecars(path):
        return _open_ordinary_read_only(path)
    return _open_quiescent_read_only(path)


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

    Read-only opens depend on what the sidecars prove, not on trial and error:
    a quiescent (sidecar-free, therefore checkpointed) database is read with
    ``immutable=1`` so inspection creates nothing in a writable state
    directory, and a database with a ``-wal``/``-shm``/``-journal`` joins the
    ordinary ``mode=ro`` WAL path so committed frames are seen. ``query_only``
    is set either way. See :func:`_open_read_only_connection` for the trade-off
    between change detection and sidecar creation.

    Writer opens establish WAL mode and ``synchronous = FULL`` before
    returning.
    """
    path = Path(db_path)
    if read_only:
        return _open_read_only_connection(path)
    return _open_read_write_connection(path)
