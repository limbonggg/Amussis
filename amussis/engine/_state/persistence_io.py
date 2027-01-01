"""State write helper: rotate the backup, then replace the primary atomically.

Split out of ``engine._state.persistence``. When SQLite is active, ``state.db``
is committed first; ``state.json`` is a best-effort mirror written afterwards.
A failed mirror write warns but does not turn a committed SQLite save into a
reported failure. Reads never quarantine or fall back: SQLite corruption and
forward-incompatible schemas fail closed with typed storage errors.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from amussis.base.discovery.backup_rotation import read_document_text
from amussis.base.exception_sets import (
    JSON_PARSE_EXCEPTIONS,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    StateStorageReadOnlyError,
)
from amussis.engine._state import sqlite_store
from amussis.engine._state import sqlite_support as support
from amussis.engine._state.persistence_paths import is_in_state_dir

logger = logging.getLogger(__name__)


def _is_json_backend_forced() -> bool:
    return os.environ.get("AMUSSIS_STATE_BACKEND", "").strip().lower() == "json"


def _path_present(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return path.is_symlink()
    except NotADirectoryError:
        return False
    except OSError as exc:
        raise StateStorageReadOnlyError(
            f"Could not inspect state path {path}: {exc}"
        ) from exc
    return True


def _existing_sqlite_db_path(db_path: Path) -> Path | None:
    """Return the db path only when its content proves it is Amussis state.

    Directory membership is not proof: a foreign SQLite file (another
    application's id, a table-bearing uninitialized file), or a headerless
    non-SQLite file parked inside ``.amussis`` must not become the active
    store, or a read would fail closed on a file the command never claimed
    while ``state stats`` reported JSON. The header decides, so every command
    agrees the database is foreign and leaves it untouched.

    A positive decision is required -- an owned Amussis header -- before an
    in-state-dir path is accepted. Merely living in the state directory is
    never sufficient: an uninitialized file (``application_id = 0``) or a
    headerless non-SQLite file is inactive and untouched, so auto-detection
    agrees with ``state stats`` that the store is JSON.
    """
    try:
        header = support.read_sqlite_header(db_path)
    except FileNotFoundError:
        return None
    if header is None:
        return None
    if header.application_id == support.SQLITE_APPLICATION_ID:
        return db_path
    return None


def _active_sqlite_db_path(state_path: Path) -> Path | None:
    """Resolve the active SQLite database for ``state_path``, or None for JSON."""
    if _is_json_backend_forced():
        return None
    if not support.is_sqlite_eligible(state_path):
        if sqlite_store.is_sqlite_backend_enabled():
            raise StateStoragePathError(
                f"SQLite state requires a .json state path: {state_path}"
            )
        return None
    db_path = sqlite_store.state_db_path(state_path)
    support.assert_safe_sqlite_target(db_path, state_path=state_path)
    if sqlite_store.is_sqlite_backend_enabled():
        return db_path
    if not _path_present(db_path):
        return None
    return _existing_sqlite_db_path(db_path)


def _use_sqlite_for(state_path: Path) -> bool:
    """True when ``state_path`` should use the sibling SQLite WAL backend."""
    return _active_sqlite_db_path(state_path) is not None


def _dumps_state(
    serialized_state: Mapping[str, Any],
    *,
    default: Callable[[Any], Any],
) -> str:
    """Serialize state JSON in compact or pretty-printed form."""
    if sqlite_store.is_compact_json_enabled():
        return json.dumps(serialized_state, separators=(",", ":"), default=default, allow_nan=False) + "\n"
    return json.dumps(serialized_state, indent=2, default=default, allow_nan=False) + "\n"


def _state_exists(state_path: Path) -> bool:
    """True when ``state_path`` or an active sibling ``state.db`` exists."""
    if _path_present(state_path):
        return True
    db_path = _active_sqlite_db_path(state_path)
    return db_path is not None and _path_present(db_path)


def _warn_if_json_mirror_diverges(
    state_path: Path, state: Mapping[str, Any]
) -> None:
    """Warn when the JSON mirror disagrees with the authoritative SQLite store.

    ``state.db`` is the active store whenever present; ``state.json`` is only
    a best-effort mirror. A failed mirror write, or a stale copy restored by
    hand, otherwise leaves the recovery copy silently wrong: every load takes
    the db, and deleting the db later regresses to the stale JSON with no
    warning. Read bounded and never fail the load.
    """
    if not _path_present(state_path):
        return
    try:
        mirror = json.loads(read_document_text(state_path))
        if not isinstance(mirror, Mapping):
            raise ValueError("mirror root is not an object")
        agrees = support.state_content_sha256(mirror) == support.state_content_sha256(state)
    except JSON_PARSE_EXCEPTIONS + (TypeError,):
        # A crafted mirror must never fail the load: deep nesting raises
        # RecursionError, and a malformed payload can raise TypeError from
        # the canonical hash. Both mean "cannot verify", not "state is bad".
        agrees = False
    if agrees:
        return
    # No interpolated path here: the mirror is always the state JSON document,
    # and logging a filesystem path trips the clear-text-logging query.
    message = (
        "  Warning: the state.json mirror disagrees with the SQLite state; "
        "the SQLite store is authoritative. Reconcile with `amussis state verify` "
        "or remove the stale copy."
    )
    logger.warning(message)
    print(message, file=sys.stderr)


def load_state_json(path: Path) -> dict[str, object]:
    """Read one state JSON document under the shared byte cap.

    The backup path always read under the cap; the primary did not, so a
    multi-GB or hostile document was materialized before parsing. Oversize
    raises ``ValueError``, which the load's corruption recovery already
    treats as unreadable.
    """
    data = json.loads(read_document_text(path))
    if not isinstance(data, dict):
        raise ValueError("state file root must be a JSON object")
    return data


def _load_state_raw(
    state_path: Path,
    load_json: Callable[[Path], dict[str, object]],
) -> dict[str, object]:
    """Load raw state from ``state.db`` when active, else JSON; never fall back."""
    db_path = _active_sqlite_db_path(state_path)
    if db_path is not None and _path_present(db_path):
        state = sqlite_store.load_state_sqlite(db_path)
        _warn_if_json_mirror_diverges(state_path, state)
        return state
    return load_json(state_path)


def _save_sqlite_state(
    db_path: Path,
    parsed_state: Mapping[str, Any],
    digest: str,
) -> None:
    try:
        sqlite_store.save_state_sqlite(db_path, parsed_state, content_sha256=digest)
    except StateStorageCorruptError:
        # Only a database whose own header identifies it as Amussis state is
        # moved aside; a foreign or headerless file at the slot is left alone
        # and the corruption error stands.
        if not support.is_owned_sqlite_file(db_path):
            raise
        quarantined = support.quarantine_owned_sqlite(db_path)
        if quarantined is not None:
            logger.warning(
                "Quarantined corrupt SQLite state and retrying with a "
                "fresh database."
            )
        sqlite_store.save_state_sqlite(db_path, parsed_state, content_sha256=digest)


def _write_json_mirror(
    state_path: Path,
    content: str,
    safe_write_text: Callable[..., None],
) -> None:
    try:
        safe_write_text(state_path, content, durable=True)
    except OSError:
        logger.warning(
            "SQLite state committed, but JSON mirror could not be written."
        )
        print(
            "  Warning: SQLite state saved, but JSON mirror could not be written.",
            file=sys.stderr,
        )


def _write_sqlite_state(
    state_path: Path,
    content: str,
    db_path: Path,
    safe_write_text: Callable[..., None],
) -> None:
    parsed_state = json.loads(content)
    if not isinstance(parsed_state, Mapping):
        raise ValueError("state JSON root must be an object")
    digest = support.state_content_sha256(parsed_state)
    _save_sqlite_state(db_path, parsed_state, digest)
    _write_json_mirror(state_path, content, safe_write_text)


def _write_state_file(
    state_path: Path,
    content: str,
    *,
    rotate_backup: bool,
    take_backup_once: Callable[[Path], bool],
    safe_write_text: Callable[..., None],
) -> None:
    """Write already-serialized state atomically, rotating the backup first."""
    try:
        db_path = _active_sqlite_db_path(state_path)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        if rotate_backup and state_path.exists():
            take_backup_once(state_path)
        if db_path is not None:
            _write_sqlite_state(state_path, content, db_path, safe_write_text)
        else:
            safe_write_text(state_path, content, durable=True)
    except (OSError, sqlite3.Error) as ex:
        logger.error("Failed to write state to %s: %s", state_path, ex)
        print(f"  Warning: Could not save state: {ex}", file=sys.stderr)
        raise


def _sqlite_content_digest(db_path: Path, content: str) -> str | None:
    try:
        parsed = json.loads(content)
        if not isinstance(parsed, Mapping):
            return None
        target_digest = support.state_content_sha256(parsed)
        stored_hash = sqlite_store.read_content_sha256_sqlite(db_path)
    except StateStorageForwardIncompatibleError:
        raise
    except (
        StateStorageCorruptError,
        StateStorageOwnershipError,
        StateStorageReadOnlyError,
        OSError,
        sqlite3.Error,
        ValueError,
    ):
        return None
    if stored_hash != target_digest:
        return None
    return target_digest


def _json_mirror_matches(state_path: Path, target_digest: str) -> bool:
    try:
        mirror = json.loads(read_document_text(state_path))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not isinstance(mirror, Mapping):
        return False
    try:
        return support.state_content_sha256(mirror) == target_digest
    except (TypeError, ValueError):
        return False


def _content_is_on_disk(state_path: Path, content: str) -> bool:
    """True when the active store(s) already hold the same canonical state."""
    db_path = _active_sqlite_db_path(state_path)
    if db_path is None:
        try:
            return read_document_text(state_path) == content
        except (OSError, UnicodeDecodeError, ValueError):
            return False
    if not _path_present(db_path):
        return False
    digest = _sqlite_content_digest(db_path, content)
    if digest is None:
        return False
    return _json_mirror_matches(state_path, digest)
