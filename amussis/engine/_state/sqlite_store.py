"""Opt-in ACID SQLite WAL-mode state storage backend for Amussis.

Public store operations live here; path/header/connection policy and atomic
migration/export live in the sibling ``sqlite_support`` and ``sqlite_transfer``
modules. All connections are closed via ``contextlib.closing``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NoReturn

from amussis.base.exception_sets import (
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStorageReadOnlyError,
)
from amussis.engine._state import sqlite_codec
from amussis.engine._state import sqlite_support as support
from amussis.engine._state import sqlite_transfer

STATE_DB_FILENAME = support.STATE_DB_FILENAME
SCHEMA_VERSION = support.SCHEMA_VERSION
_PRESENT_TABLES_META_KEY = support.PRESENT_TABLES_META_KEY
_CONTENT_SHA256_META_KEY = support.CONTENT_SHA256_META_KEY
_RESERVED_META_KEYS = support.RESERVED_META_KEYS
_ALL_NORMALIZED_TABLES = support.ALL_NORMALIZED_TABLES
_SCHEMA_DDL = (
    "CREATE TABLE IF NOT EXISTS state_meta ("
    "key TEXT PRIMARY KEY, value_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS work_items ("
    "id TEXT PRIMARY KEY, status TEXT, detector TEXT, file TEXT, "
    "tier INTEGER, confidence TEXT, payload_json TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_work_items_status ON work_items(status)",
    "CREATE INDEX IF NOT EXISTS idx_work_items_detector ON work_items(detector)",
    "CREATE INDEX IF NOT EXISTS idx_work_items_file ON work_items(file)",
    "CREATE TABLE IF NOT EXISTS scan_history ("
    "idx INTEGER PRIMARY KEY, timestamp TEXT, payload_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS dimension_scores ("
    "name TEXT PRIMARY KEY, score REAL, strict_score REAL, payload_json TEXT NOT NULL)",
)
_ALL_TABLES = ("state_meta", "work_items", "scan_history", "dimension_scores")
_MISSING = object()


def state_db_path(state_path: Path) -> Path:
    """Return the sibling SQLite database path for a ``.json`` state path."""
    return support.state_db_path(state_path)


def is_sqlite_backend_enabled() -> bool:
    """Return True when the opt-in SQLite state backend is enabled via env."""
    return os.environ.get("AMUSSIS_STATE_BACKEND", "").strip().lower() == "sqlite"


def is_compact_json_enabled() -> bool:
    """Return True when compact JSON state serialization is enabled via env."""
    return os.environ.get("AMUSSIS_COMPACT_STATE", "").strip().lower() in {"1", "true", "yes"}


_json_default = support.json_default
_dump_compact = support.dump_compact
_as_optional_str = support.as_optional_str
_as_optional_int = support.as_optional_int
_as_optional_float = support.as_optional_float
_prefix_upper_bound = support.prefix_upper_bound


def _open_connection(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    return support.open_sqlite_connection(db_path, read_only=read_only)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    for stmt in _SCHEMA_DDL:
        conn.execute(stmt)
    conn.execute(f"PRAGMA application_id = {support.SQLITE_APPLICATION_ID}")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _prepare_rows(state: Mapping[str, Any], content_sha256: str | None):
    return sqlite_codec.prepare_rows(state, content_sha256)


def _empty_file_write_mode(db_path: Path) -> bool:
    """A zero-byte file at the state slot is an interrupted save, not data."""
    if support.is_in_state_dir(db_path):
        return True
    raise StateStorageOwnershipError(f"Refusing to claim empty file at {db_path}")


def _raise_unreadable_header(db_path: Path) -> NoReturn:
    """Refuse a non-SQLite file rather than adopting or rewriting it.

    A header that is not a SQLite header is not an Amussis database. The write
    path never converts a pre-existing foreign file into a state database: a
    caller that wants SQLite state must place it at an absent or provably
    Amussis-owned slot first, and the operator decides what happens to the
    stranger.
    """
    if support.is_in_state_dir(db_path):
        raise StateStorageOwnershipError(
            f"Refusing to claim non-SQLite file at {db_path}: "
            "it is not an Amussis SQLite state database"
        )
    raise StateStorageOwnershipError(f"Refusing to overwrite unowned file at {db_path}")


def _unclaimed_header_is_empty(db_path: Path) -> bool:
    """Refuse a pre-existing SQLite file whose header carries no identity.

    ``application_id = user_version = 0`` is an uninitialized database:
    SQLite created it but nobody claimed it. Amussis will not adopt or
    rewrite such a file -- the operator decides what happens to it -- because
    only a header carrying Amussis's application id proves the file is ours.
    A zero-byte file (not a database at all) is handled earlier as an
    interrupted save.
    """
    live_header = support.probe_sqlite_header(db_path)
    if live_header.application_id == 0 and live_header.user_version == 0:
        raise StateStorageOwnershipError(
            f"Refusing to claim uninitialized SQLite file at {db_path}: "
            "its header does not identify Amussis state"
        )
    return False


def _existing_write_mode(db_path: Path) -> bool:
    """Return True when an existing file is fresh/uninitialized and needs DDL."""
    if not db_path.exists():
        return True
    try:
        size = db_path.stat().st_size
    except OSError as exc:
        raise StateStorageReadOnlyError(
            f"Could not inspect SQLite state {db_path}: {exc}"
        ) from exc
    if size == 0:
        return _empty_file_write_mode(db_path)
    header = support.read_sqlite_header(db_path)
    if header is None:
        _raise_unreadable_header(db_path)
    if header.application_id == 0 and header.user_version == 0:
        return _unclaimed_header_is_empty(db_path)
    support.require_owned_sqlite_header(db_path)
    return False


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }


def _cleanup_created_db(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(OSError):
            Path(f"{db_path}{suffix}").unlink()


def _initialize_fresh(conn: sqlite3.Connection, db_path: Path) -> None:
    tables = _table_names(conn)
    if tables:
        message = f"SQLite target {db_path} already contains unexpected tables"
        if support.is_in_state_dir(db_path):
            raise StateStorageCorruptError(message)
        raise StateStorageOwnershipError(message)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    app_id = conn.execute("PRAGMA application_id").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise StateStorageForwardIncompatibleError(
            f"SQLite state at {db_path} has schema version {version}"
        )
    if version not in (0, SCHEMA_VERSION):
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} has unsupported schema version {version}"
        )
    if app_id not in (0, support.SQLITE_APPLICATION_ID):
        raise StateStorageOwnershipError(
            f"Refusing to claim foreign SQLite database at {db_path}"
        )
    _ensure_schema(conn)


def _cleanup_created_db_if(created: bool, path: Path) -> None:
    if created:
        _cleanup_created_db(path)


def _insert_row_batch(conn: sqlite3.Connection, sql: str, rows) -> None:
    if rows:
        conn.executemany(sql, rows)


def _write_state_rows(conn: sqlite3.Connection, rows) -> None:
    meta_rows, work_item_rows, history_rows, score_rows = rows
    for table in _ALL_TABLES:
        conn.execute(f"DELETE FROM {table}")
    _insert_row_batch(
        conn,
        "INSERT INTO state_meta(key, value_json) VALUES (?, ?)",
        meta_rows,
    )
    _insert_row_batch(
        conn,
        "INSERT INTO work_items"
        "(id, status, detector, file, tier, confidence, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        work_item_rows,
    )
    _insert_row_batch(
        conn,
        "INSERT INTO scan_history(idx, timestamp, payload_json) VALUES (?, ?, ?)",
        history_rows,
    )
    _insert_row_batch(
        conn,
        "INSERT INTO dimension_scores(name, score, strict_score, payload_json) "
        "VALUES (?, ?, ?, ?)",
        score_rows,
    )


def _write_state_transaction(path: Path, fresh: bool, rows) -> None:
    conn = _open_connection(path, read_only=False)
    with contextlib.closing(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            if fresh:
                _initialize_fresh(conn, path)
            else:
                support.validate_connection_header(conn, path)
                support.validate_schema(conn, path)
            _write_state_rows(conn, rows)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
            raise


def save_state_sqlite(
    db_path: Path, state: Mapping[str, Any], *, content_sha256: str | None = None
) -> None:
    """Atomically persist ``state`` to ``db_path`` in WAL mode with FULL sync."""
    path = Path(db_path)
    rows = _prepare_rows(state, content_sha256)
    support.assert_safe_sqlite_target(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    support.assert_safe_sqlite_target(path)
    fresh = _existing_write_mode(path)
    created = not path.exists()
    try:
        _write_state_transaction(path, fresh, rows)
    except (
        StateStorageCorruptError,
        StateStorageForwardIncompatibleError,
        StateStorageOwnershipError,
        StateStorageReadOnlyError,
    ):
        _cleanup_created_db_if(created, path)
        raise
    except sqlite3.DatabaseError as exc:
        _cleanup_created_db_if(created, path)
        if isinstance(exc, sqlite3.OperationalError):
            raise
        raise StateStorageCorruptError(
            f"SQLite state at {path} failed to write: {exc}"
        ) from exc
    except BaseException:
        _cleanup_created_db_if(created, path)
        raise


@contextlib.contextmanager
def _read_connection(db_path: Path):
    try:
        conn = _open_connection(db_path, read_only=True)
    except (StateStorageReadOnlyError,):
        raise
    except (sqlite3.Error, OSError) as exc:
        raise support.translate_read_error(exc, db_path) from exc
    with contextlib.closing(conn):
        try:
            yield conn
        except (sqlite3.Error, OSError) as exc:
            raise support.translate_read_error(exc, db_path) from exc


def load_state_sqlite(db_path: Path, *, verify_integrity: bool = False) -> dict[str, Any]:
    """Reconstruct state losslessly; validate ownership, schema and digest read-only."""
    path = Path(db_path)
    support.assert_safe_sqlite_target(path)
    if not path.exists():
        raise FileNotFoundError(path)
    support.require_owned_sqlite_header(path)
    with _read_connection(path) as conn:
        try:
            conn.execute("BEGIN")
            support.validate_connection_header(conn, path)
            if verify_integrity:
                sqlite_codec.verify_integrity(conn, path)
            support.validate_schema(conn, path)
            return sqlite_codec.decode_state(conn, path)
        except sqlite3.Error as exc:
            raise support.translate_read_error(exc, path) from exc
        except OSError as exc:
            raise support.translate_read_error(exc, path) from exc
        except (ValueError, UnicodeError, OverflowError) as exc:
            raise StateStorageCorruptError(
                f"SQLite state at {path} contains invalid JSON data: {exc}"
            ) from exc
        finally:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")


def read_content_sha256_sqlite(db_path: Path) -> str | None:
    """Return the stored content SHA-256 hash from ``state_meta``, if present."""
    path = Path(db_path)
    support.assert_safe_sqlite_target(path)
    if not path.exists():
        return None
    support.require_owned_sqlite_header(path)
    with _read_connection(path) as conn:
        try:
            support.validate_connection_header(conn, path)
            row = conn.execute(
                "SELECT value_json FROM state_meta WHERE key = ?",
                (_CONTENT_SHA256_META_KEY,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise support.translate_read_error(exc, path) from exc
    if not row:
        return None
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError) as exc:
        raise StateStorageCorruptError(
            f"SQLite state at {path} has invalid content SHA-256 metadata"
        ) from exc
    return value if isinstance(value, str) else None


def _append_file_prefix_filter(
    file_prefix: str,
    clauses: list[str],
    params: list[Any],
) -> None:
    encoded_prefix = support.encode_index_text(file_prefix)
    if not encoded_prefix:
        clauses.append("file IS NOT NULL")
        return
    upper_bound = support.prefix_upper_bound(encoded_prefix)
    if upper_bound is not None:
        clauses.append("file >= ? AND file < ?")
        params.extend((encoded_prefix, upper_bound))
        return
    clauses.append("file >= ?")
    params.append(encoded_prefix)


def _work_item_filter_clauses(
    *,
    status: str | None,
    detector: str | None,
    file_prefix: str | None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(support.encode_index_text(status))
    if detector is not None:
        clauses.append("detector = ?")
        params.append(support.encode_index_text(detector))
    if file_prefix is not None:
        _append_file_prefix_filter(file_prefix, clauses, params)
    return clauses, params


def _work_items_query_sql(clauses: list[str]) -> str:
    sql = "SELECT payload_json FROM work_items"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    return sql + " ORDER BY rowid ASC"


def query_work_items_sqlite(
    db_path: Path,
    *,
    status: str | None = None,
    detector: str | None = None,
    file_prefix: str | None = None,
) -> list[dict[str, Any]]:
    """Query work items using encoded SQLite indexes on status/detector/file."""
    path = Path(db_path)
    support.assert_safe_sqlite_target(path)
    if not path.exists():
        raise FileNotFoundError(path)
    support.require_owned_sqlite_header(path)
    clauses, params = _work_item_filter_clauses(
        status=status,
        detector=detector,
        file_prefix=file_prefix,
    )
    sql = _work_items_query_sql(clauses)
    with _read_connection(path) as conn:
        try:
            support.validate_connection_header(conn, path)
            support.validate_schema(conn, path)
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise support.translate_read_error(exc, path) from exc
    try:
        return [json.loads(payload_json) for (payload_json,) in rows]
    except (TypeError, ValueError) as exc:
        raise StateStorageCorruptError(
            f"SQLite state at {path} has invalid work item payload: {exc}"
        ) from exc


def migrate_json_to_sqlite(
    json_path: Path, db_path: Path | None = None, *, force: bool = False
) -> Path:
    """Atomically migrate a JSON state file into a sibling SQLite database."""
    source = Path(json_path)
    target = Path(db_path) if db_path is not None else state_db_path(source)
    return sqlite_transfer.migrate_json_to_sqlite(
        source,
        target,
        force=force,
        save_state_sqlite=save_state_sqlite,
        load_state_sqlite=load_state_sqlite,
    )


def export_sqlite_to_json(
    db_path: Path,
    json_path: Path | None = None,
    *,
    compact: bool = False,
    force: bool = False,
) -> Path:
    """Atomically export validated SQLite state back to a JSON state file."""
    source = Path(db_path)
    target = Path(json_path) if json_path is not None else source.with_suffix(".json")
    return sqlite_transfer.export_sqlite_to_json(
        source,
        target,
        compact=compact,
        force=force,
        load_state_sqlite=load_state_sqlite,
    )


__all__ = [
    "SCHEMA_VERSION",
    "STATE_DB_FILENAME",
    "export_sqlite_to_json",
    "is_compact_json_enabled",
    "is_sqlite_backend_enabled",
    "load_state_sqlite",
    "migrate_json_to_sqlite",
    "query_work_items_sqlite",
    "read_content_sha256_sqlite",
    "save_state_sqlite",
    "state_db_path",
]
