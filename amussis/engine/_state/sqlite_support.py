"""Support primitives for the SQLite state backend.

Pure-stdlib helpers plus the shared exception taxonomy: path/ownership checks,
SQLite header validation, read-only connection policy, row codecs and the
canonical state digest. Kept separate from ``sqlite_store`` so the public
store module stays within the repository file-size budget.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import math
import os
import sqlite3
import stat
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from amussis.base.coercions import json_default
from amussis.base.exception_sets import (
    StateReservedKeyError,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    StateStorageReadOnlyError,
    UntrustedStateDirectoryError,
)
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.engine._state.persistence_paths import is_in_state_dir
from amussis.engine._state.sqlite_connection import (
    SIDECAR_SUFFIXES,
    has_sqlite_sidecars,
    open_sqlite_connection,
)
from amussis.engine._state.sqlite_index import (
    decode_index_text,
    encode_index_text,
    prefix_upper_bound,
)

logger = logging.getLogger(__name__)

SQLITE_APPLICATION_ID = 0x414D5553
SCHEMA_VERSION = 1
STATE_DB_FILENAME = "state.db"
PRESENT_TABLES_META_KEY = "__amussis_present_tables__"
CONTENT_SHA256_META_KEY = "__amussis_content_sha256__"
RESERVED_META_KEYS = frozenset({PRESENT_TABLES_META_KEY, CONTENT_SHA256_META_KEY})
ALL_NORMALIZED_TABLES = frozenset({"work_items", "scan_history", "dimension_scores"})
_SQLITE_MAGIC = b"SQLite format 3\x00"
_REQUIRED_SCHEMA: dict[str, frozenset[str]] = {
    "state_meta": frozenset({"key", "value_json"}),
    "work_items": frozenset(
        {"id", "status", "detector", "file", "tier", "confidence", "payload_json"}
    ),
    "scan_history": frozenset({"idx", "timestamp", "payload_json"}),
    "dimension_scores": frozenset({"name", "score", "strict_score", "payload_json"}),
}


@dataclasses.dataclass(frozen=True)
class SqliteHeader:
    application_id: int
    user_version: int


def dump_compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=json_default, allow_nan=False)


def dump_pretty(value: Any) -> str:
    return json.dumps(value, indent=2, default=json_default, allow_nan=False)


def canonical_state_text(state: Mapping[str, Any]) -> str:
    return json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=json_default,
        allow_nan=False,
    )


def state_content_sha256(state: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_state_text(state).encode("utf-8")).hexdigest()


def reject_reserved_keys(state: Mapping[str, Any]) -> None:
    for key in state:
        if key in RESERVED_META_KEYS:
            raise StateReservedKeyError(
                f"State key {key!r} is reserved for SQLite metadata"
            )


def state_db_path(state_path: Path) -> Path:
    path = Path(state_path)
    if not is_sqlite_eligible(path):
        raise StateStoragePathError(
            f"SQLite state requires a .json state path: {path}"
        )
    return path.with_suffix(".db")


def is_sqlite_eligible(state_path: Path) -> bool:
    path = Path(state_path)
    return path.suffix == ".json" and bool(path.stem)


def _assert_sibling_sqlite_slot(path: Path, state_path: Path) -> None:
    expected = state_db_path(state_path)
    if path.name != expected.name or path.parent.resolve() != expected.parent.resolve():
        raise UntrustedStateDirectoryError(
            f"SQLite state path {path} escapes the sibling slot for {state_path}"
        )


def _assert_regular_sqlite_target(path: Path) -> None:
    if path.is_symlink():
        raise UntrustedStateDirectoryError(
            f"Refusing symlinked SQLite state database: {path}"
        )
    for suffix in SIDECAR_SUFFIXES:
        sidecar = Path(f"{path}{suffix}")
        if sidecar.is_symlink():
            raise UntrustedStateDirectoryError(
                f"Refusing symlinked SQLite state sidecar: {sidecar}"
            )
    if path.exists() and path.is_dir():
        raise UntrustedStateDirectoryError(
            f"SQLite state target is a directory: {path}"
        )


def assert_safe_sqlite_target(db_path: Path, *, state_path: Path | None = None) -> None:
    path = Path(db_path)
    if state_path is not None:
        _assert_sibling_sqlite_slot(path, state_path)
    _assert_regular_sqlite_target(path)


def read_sqlite_header(db_path: Path) -> SqliteHeader | None:
    path = Path(db_path)
    try:
        with path.open("rb") as handle:
            header = handle.read(100)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise StateStorageReadOnlyError(
            f"Could not read SQLite state header {path}: {exc}"
        ) from exc
    if len(header) < 100 or not header.startswith(_SQLITE_MAGIC):
        return None
    return SqliteHeader(
        application_id=int.from_bytes(header[68:72], "big", signed=False),
        user_version=int.from_bytes(header[60:64], "big", signed=False),
    )


def is_owned_sqlite_file(db_path: Path) -> bool:
    """True when the file's own header proves it is an Amussis state database.

    Ownership is proven by content, never by directory: a foreign SQLite file
    (uninitialized ``application_id`` or another application's id) placed in a
    state directory is not ours to move, rewrite or quarantine. A headerless
    file is not a SQLite database at all and is likewise not owned, so
    quarantine paths fail closed on it instead of displacing it.
    """
    path = Path(db_path)
    try:
        if path.is_symlink():
            return False
        header = read_sqlite_header(path)
    except (OSError, StateStorageReadOnlyError):
        return False
    return header is not None and header.application_id == SQLITE_APPLICATION_ID


def require_owned_sqlite_header(db_path: Path) -> SqliteHeader:
    path = Path(db_path)
    header = read_sqlite_header(path)
    if header is None:
        if is_in_state_dir(path):
            raise StateStorageCorruptError(
                f"SQLite state at {path} is corrupt (not a SQLite database)"
            )
        raise StateStorageOwnershipError(
            f"Refusing to touch unowned SQLite target at {path}: "
            "it is not an Amussis SQLite state database"
        )
    if header.application_id != SQLITE_APPLICATION_ID:
        raise StateStorageOwnershipError(
            f"Refusing to touch foreign SQLite database at {path}: "
            "application_id does not identify Amussis state"
        )
    if header.user_version > SCHEMA_VERSION:
        raise StateStorageForwardIncompatibleError(
            f"SQLite state at {path} has schema version {header.user_version}; "
            f"this build supports {SCHEMA_VERSION}. Upgrade amussis before writing."
        )
    if header.user_version != SCHEMA_VERSION:
        raise StateStorageCorruptError(
            f"SQLite state at {path} has unsupported schema version "
            f"{header.user_version} (expected {SCHEMA_VERSION})"
        )
    return header


def validate_connection_header(
    conn: sqlite3.Connection, db_path: Path
) -> SqliteHeader:
    """Validate ownership and schema version from the connection's view.

    The main database header can lag behind committed WAL frames while another
    connection is open, so reads and writes must trust SQLite's PRAGMAs rather
    than only the raw header bytes.
    """
    try:
        app_id = conn.execute("PRAGMA application_id").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error as exc:
        raise translate_read_error(exc, db_path) from exc
    if app_id != SQLITE_APPLICATION_ID:
        raise StateStorageOwnershipError(
            f"Refusing to touch foreign SQLite database at {db_path}: "
            "application_id does not identify Amussis state"
        )
    if version > SCHEMA_VERSION:
        raise StateStorageForwardIncompatibleError(
            f"SQLite state at {db_path} has schema version {version}; "
            f"this build supports {SCHEMA_VERSION}. Upgrade amussis before writing."
        )
    if version != SCHEMA_VERSION:
        raise StateStorageCorruptError(
            f"SQLite state at {db_path} has unsupported schema version "
            f"{version} (expected {SCHEMA_VERSION})"
        )
    return SqliteHeader(int(app_id), int(version))


def probe_sqlite_header(db_path: Path) -> SqliteHeader:
    """Read ownership/version through a read-only connection without judging it."""
    try:
        with contextlib.closing(
            open_sqlite_connection(db_path, read_only=True)
        ) as conn:
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error as exc:
        raise translate_read_error(exc, db_path) from exc
    return SqliteHeader(int(app_id), int(version))


def _required_table_columns(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Read every required table's column names in one catalog query."""
    tables = tuple(_REQUIRED_SCHEMA)
    placeholders = ", ".join("?" for _ in tables)
    rows = conn.execute(
        "SELECT m.name, p.name FROM sqlite_master AS m "
        "JOIN pragma_table_info(m.name) AS p "
        f"WHERE m.type = 'table' AND m.name IN ({placeholders})",
        tables,
    ).fetchall()
    present: dict[str, set[str]] = {}
    for table, column in rows:
        present.setdefault(str(table), set()).add(str(column))
    return present


def validate_schema(conn: sqlite3.Connection, db_path: Path) -> None:
    tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    present_columns = _required_table_columns(conn)
    for table, columns in _REQUIRED_SCHEMA.items():
        if table not in tables:
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} is missing table {table!r}"
            )
        missing = columns - present_columns.get(table, set())
        if missing:
            raise StateStorageCorruptError(
                f"SQLite state at {db_path} table {table!r} is missing columns: "
                + ", ".join(sorted(missing))
            )


def translate_read_error(exc: BaseException, db_path: Path) -> BaseException:
    if isinstance(exc, sqlite3.DatabaseError):
        if isinstance(exc, sqlite3.OperationalError):
            message = str(exc).lower()
            corrupt_markers = (
                "no such table",
                "no such column",
                "malformed",
                "not a database",
                "file is encrypted",
                "database disk image is malformed",
            )
            if any(marker in message for marker in corrupt_markers):
                return StateStorageCorruptError(
                    f"SQLite state at {db_path} is corrupt: {exc}"
                )
            return StateStorageReadOnlyError(
                f"SQLite state at {db_path} is unavailable: {exc}"
            )
        return StateStorageCorruptError(
            f"SQLite state at {db_path} is corrupt: {exc}"
        )
    if isinstance(exc, OSError):
        return StateStorageReadOnlyError(
            f"SQLite state at {db_path} could not be read without writing: {exc}"
        )
    return StateStorageCorruptError(f"SQLite state at {db_path} is invalid: {exc}")


def as_optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


def as_optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if -(2**63) <= value <= 2**63 - 1 else None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if -(2**63) <= parsed <= 2**63 - 1 else None


def as_optional_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:

        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def quarantine_presence(db_path: Path) -> bool:
    path = Path(db_path)
    return path.exists() or path.is_symlink() or any(
        Path(f"{path}{suffix}").exists() or Path(f"{path}{suffix}").is_symlink()
        for suffix in SIDECAR_SUFFIXES
    )


def quarantine_owned_sqlite(db_path: Path) -> Path | None:
    """Park an owned corrupt database and its sidecars under one name.

    A file whose header does not prove Amussis ownership is never moved, so a
    foreign or headerless file at the state slot stays exactly where it is.
    Parking is all-or-nothing: if a later rename fails, the artifacts already
    moved are put back and the destination keeps its single-stamp naming, so
    a failed quarantine leaves no half-empty slot and no hidden WAL frames.
    """
    path = Path(db_path)
    if not is_owned_sqlite_file(path):
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = path.with_name(f"{path.name}.corrupt.{stamp}")
    moved: list[tuple[Path, Path]] = []
    try:
        for suffix in ("",) + SIDECAR_SUFFIXES:
            source = Path(f"{path}{suffix}")
            if source.is_symlink():
                raise UntrustedStateDirectoryError(
                    f"Refusing symlinked SQLite state artifact: {source}"
                )
            if not source.exists():
                continue
            parked = Path(f"{destination}{suffix}")
            os.replace(source, parked)
            moved.append((parked, source))
    except BaseException:
        _restore_parked(moved)
        raise
    return destination if moved else None


def _restore_parked(moved: list[tuple[Path, Path]]) -> None:
    """Put parked artifacts back in reverse order, best effort."""
    for parked, source in reversed(moved):
        try:
            if parked.exists() and not source.exists():
                os.replace(parked, source)
        except OSError as exc:
            log_best_effort_failure(logger, "restore a parked SQLite artifact", exc)


def preserve_mode_after_replace(target: Path, staged: Path) -> None:
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        return
    except OSError:
        return
    os.chmod(staged, mode)


def fsync_directory(path: Path) -> None:
    if os.name == "nt":  # pragma: no cover - platform dependent
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError as exc:
        log_best_effort_failure(logger, "open a directory for fsync", exc)
        return
    try:
        os.fsync(fd)
    except OSError as exc:
        log_best_effort_failure(logger, "fsync a directory after rename", exc)
    finally:
        os.close(fd)


__all__ = [
    "ALL_NORMALIZED_TABLES",
    "CONTENT_SHA256_META_KEY",
    "PRESENT_TABLES_META_KEY",
    "RESERVED_META_KEYS",
    "SCHEMA_VERSION",
    "SQLITE_APPLICATION_ID",
    "STATE_DB_FILENAME",
    "SqliteHeader",
    "as_optional_float",
    "as_optional_int",
    "as_optional_str",
    "assert_safe_sqlite_target",
    "canonical_state_text",
    "decode_index_text",
    "dump_compact",
    "dump_pretty",
    "encode_index_text",
    "fsync_directory",
    "has_sqlite_sidecars",
    "is_owned_sqlite_file",
    "is_sqlite_eligible",
    "json_default",
    "open_sqlite_connection",
    "preserve_mode_after_replace",
    "prefix_upper_bound",
    "probe_sqlite_header",
    "quarantine_owned_sqlite",
    "quarantine_presence",
    "read_sqlite_header",
    "reject_reserved_keys",
    "require_owned_sqlite_header",
    "state_content_sha256",
    "state_db_path",
    "translate_read_error",
    "validate_connection_header",
    "validate_schema",
]
