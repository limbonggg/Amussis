"""Atomic migration and export operations for the SQLite state backend.

Staging happens beside the target so a failed write never replaces an existing
database or JSON file. Destination conflicts require ``force``; conflicting
databases are backed up to ``<name>.bak`` first.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import atomic_write_bytes, safe_write_text
from amussis.base.exception_sets import (
    StateMigrationConflictError,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    UntrustedStateDirectoryError,
)
from amussis.engine._state import sqlite_support as support

SaveState = Callable[..., None]
LoadState = Callable[..., dict[str, Any]]


def _read_json_source(json_path: Path) -> dict[str, Any]:
    text = json_path.read_text(encoding="utf-8")
    raw = json.loads(text)
    if not isinstance(raw, Mapping):
        raise ValueError("state JSON root must be an object")
    state = dict(raw)
    support.reject_reserved_keys(state)
    return state


def _same_state(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    try:
        return support.state_content_sha256(left) == support.state_content_sha256(right)
    except (TypeError, ValueError):
        return False


def _park_sidecars(target: Path) -> list[tuple[Path, Path]]:
    parked: list[tuple[Path, Path]] = []
    stamp = os.urandom(4).hex()
    for suffix in ("-wal", "-shm", "-journal"):
        source = Path(f"{target}{suffix}")
        if source.is_symlink():
            raise UntrustedStateDirectoryError(
                f"Refusing symlinked SQLite state sidecar: {source}"
            )
        if not source.exists():
            continue
        destination = target.with_name(f".{target.name}.old.{stamp}{suffix}")
        os.replace(source, destination)
        parked.append((source, destination))
    return parked


def _restore_parked(parked: list[tuple[Path, Path]]) -> None:
    for source, destination in parked:
        with contextlib.suppress(OSError):
            if destination.exists() and not source.exists():
                os.replace(destination, source)


def _drop_parked(parked: list[tuple[Path, Path]]) -> None:
    for _, destination in parked:
        with contextlib.suppress(OSError):
            destination.unlink()


def _checkpoint_staged(staged: Path) -> None:
    conn = support.open_sqlite_connection(staged, read_only=False)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{staged}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def _backup_sqlite(target: Path, backup: Path) -> None:
    parent = backup.parent
    temp_dir = Path(tempfile.mkdtemp(dir=str(parent), prefix=f".{backup.name}."))
    staged = temp_dir / backup.name
    try:
        source = support.open_sqlite_connection(target, read_only=True)
        try:
            destination = sqlite3.connect(str(staged))
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        os.replace(staged, backup)
        support.fsync_directory(parent)
    finally:
        for child in temp_dir.glob("*"):
            with contextlib.suppress(OSError):
                child.unlink()
        with contextlib.suppress(OSError):
            temp_dir.rmdir()


def _backup_json(target: Path) -> Path:
    backup = target.with_name(f"{target.name}.bak")
    atomic_write_bytes(backup, target.read_bytes(), durable=True)
    return backup


def _prepare_existing_target(
    target_db: Path,
    digest: str,
    *,
    force: bool,
    load_state_sqlite: LoadState,
) -> bool:
    """Return True when the existing target already holds the same state."""
    if not target_db.exists():
        return False
    if target_db.stat().st_size == 0:
        if not support.is_in_state_dir(target_db):
            raise StateStorageOwnershipError(
                f"Refusing to replace unowned empty file at {target_db}"
            )
        support.quarantine_owned_sqlite(target_db)
        return False
    header = support.read_sqlite_header(target_db)
    if header is None:
        if not support.is_in_state_dir(target_db):
            raise StateStorageOwnershipError(
                f"Refusing to replace unowned file at {target_db}: "
                "it is not an Amussis SQLite state database"
            )
        support.quarantine_owned_sqlite(target_db)
        return False
    if header.application_id != support.SQLITE_APPLICATION_ID:
        raise StateStorageOwnershipError(
            f"Refusing to replace foreign SQLite database at {target_db}: "
            "application_id does not identify Amussis state"
        )
    if header.user_version > support.SCHEMA_VERSION:
        raise StateStorageForwardIncompatibleError(
            f"SQLite state at {target_db} has schema version "
            f"{header.user_version}; upgrade amussis before migrating"
        )
    if header.user_version != support.SCHEMA_VERSION:
        if not support.is_in_state_dir(target_db):
            raise StateStorageCorruptError(
                f"SQLite state at {target_db} has unsupported schema version "
                f"{header.user_version}"
            )
        support.quarantine_owned_sqlite(target_db)
        return False
    try:
        existing = load_state_sqlite(target_db)
    except StateStorageCorruptError:
        if not support.is_owned_sqlite_file(target_db):
            raise
        support.quarantine_owned_sqlite(target_db)
        return False
    if support.state_content_sha256(existing) == digest:
        return True
    if not force:
        raise StateMigrationConflictError(
            f"SQLite state at {target_db} already contains different data; "
            "pass --force to replace it (a .bak backup is written first)"
        )
    _backup_sqlite(target_db, target_db.with_name(f"{target_db.name}.bak"))
    return False


def migrate_json_to_sqlite(
    json_path: Path,
    target_db: Path,
    *,
    force: bool = False,
    save_state_sqlite: SaveState,
    load_state_sqlite: LoadState,
) -> Path:
    source_path = Path(json_path)
    target = Path(target_db)
    if source_path.resolve() == target.resolve():
        raise StateStoragePathError(
            f"Migration source and SQLite target are the same path: {target}"
        )
    raw = _read_json_source(source_path)
    digest = support.state_content_sha256(raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    support.assert_safe_sqlite_target(target)
    if _prepare_existing_target(
        target, digest, force=force, load_state_sqlite=load_state_sqlite
    ):
        return target

    old_mode = None
    if target.exists():
        try:
            old_mode = target.stat().st_mode & 0o7777
        except OSError:
            old_mode = None
    temp_dir = Path(
        tempfile.mkdtemp(dir=str(target.parent), prefix=f".{target.name}.")
    )
    staged = temp_dir / target.name
    parked: list[tuple[Path, Path]] = []
    replaced = False
    try:
        save_state_sqlite(staged, raw, content_sha256=digest)
        loaded = load_state_sqlite(staged)
        if support.state_content_sha256(loaded) != digest:
            raise StateStorageCorruptError(
                f"Staged migration at {staged} did not round-trip byte-equally"
            )
        _checkpoint_staged(staged)
        if old_mode is not None:
            os.chmod(staged, old_mode)
        parked = _park_sidecars(target)
        os.replace(staged, target)
        replaced = True
        _drop_parked(parked)
        parked = []
        support.fsync_directory(target.parent)
    except BaseException:
        if not replaced:
            _restore_parked(parked)
        raise
    finally:
        for child in temp_dir.glob("*"):
            with contextlib.suppress(OSError):
                child.unlink()
        with contextlib.suppress(OSError):
            temp_dir.rmdir()
    return target


def export_sqlite_to_json(
    db_path: Path,
    target_json: Path | None,
    *,
    compact: bool = False,
    force: bool = False,
    load_state_sqlite: LoadState,
) -> Path:
    source_db = Path(db_path)
    target = (
        Path(target_json)
        if target_json is not None
        else source_db.with_suffix(".json")
    )
    if source_db.resolve() == target.resolve():
        raise StateStoragePathError(
            f"Export target and SQLite source are the same path: {target}"
        )
    if target.is_symlink():
        raise UntrustedStateDirectoryError(
            f"Refusing symlinked JSON state export target: {target}"
        )
    if target.exists() and not target.is_file():
        raise UntrustedStateDirectoryError(
            f"JSON state export target is not a regular file: {target}"
        )
    state = load_state_sqlite(source_db)
    content = (support.dump_compact(state) if compact else support.dump_pretty(state)) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        existing: object = None
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            existing = None
        if not (isinstance(existing, Mapping) and _same_state(existing, state)):
            if not force:
                raise StateMigrationConflictError(
                    f"JSON state at {target} already contains different data; "
                    "pass --force to replace it (a .bak backup is written first)"
                )
            _backup_json(target)
    safe_write_text(target, content, durable=True)
    return target


__all__ = ["export_sqlite_to_json", "migrate_json_to_sqlite"]
