"""state command: migrate, inspect stats, and verify state storage backends."""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.state import state_path
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    EXIT_USAGE,
    CommandError,
    StateStorageReadOnlyError,
    UntrustedStateDirectoryError,
    UsageError,
)
from amussis.base.file_lock import exclusive_file_lock
from amussis.base.output.emit import emit_document
from amussis.engine.state_api import state_backend_is_sqlite
from amussis.state_io import (
    export_sqlite_to_json,
    json_default,
    load_state_sqlite,
    migrate_json_to_sqlite,
    state_db_path,
)

_STATE_IO_ERRORS = (
    UnicodeDecodeError,
    UnicodeError,
    json.JSONDecodeError,
    OverflowError,
    sqlite3.Error,
    ValueError,
    OSError,
)
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _active_backend(json_path: Path) -> str:
    """Return active backend name matching persistence_io without touching files.

    Delegates to the canonical state facade so backend selection cannot drift
    from load/save: JSON-forced and explicit-SQLite env decisions, the missing
    database, and the header-ownership rule (an owned Amussis header activates
    the database; headerless, foreign, or uninitialized files stay inactive)
    all come from the same place persistence uses. A read failure keeps the
    fail-closed behavior: the database is reported active and the caller's
    read raises instead of silently falling back to JSON.
    """
    try:
        active = state_backend_is_sqlite(json_path)
    except StateStorageReadOnlyError:
        return "sqlite"
    return "sqlite" if active else "json"


def _path_present(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return path.is_symlink()
    except OSError as exc:
        raise CommandError(
            f"Failed to inspect state path {path}: {exc}", exit_code=EXIT_FAILURE
        ) from exc
    return True


def _path_size_or_none(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CommandError(
            f"Failed to inspect state path {path}: {exc}", exit_code=EXIT_FAILURE
        ) from exc


def _format_savings(before_bytes: int, after_bytes: int) -> str:
    delta = before_bytes - after_bytes
    pct = (-delta / before_bytes * 100.0) if before_bytes else 0.0
    diff = after_bytes - before_bytes
    return f"{before_bytes:,} B -> {after_bytes:,} B ({diff:+,} B, {pct:+.1f}%)"


def _canonical_state_text(state: Mapping[str, Any]) -> str:
    return json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=json_default,
        allow_nan=False,
    )


def _same_state(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    try:
        return _canonical_state_text(left) == _canonical_state_text(right)
    except (TypeError, ValueError):
        return False


def _migrate_to_sqlite(json_path: Path, db_path: Path, *, force: bool) -> None:
    if not _path_present(json_path):
        raise UsageError(f"State JSON file not found: {json_path}")
    try:
        before_bytes = json_path.stat().st_size
        written_db = migrate_json_to_sqlite(json_path, db_path, force=force)
        after_bytes = written_db.stat().st_size
    except _STATE_IO_ERRORS as exc:
        raise CommandError(
            f"Failed to migrate {json_path} to SQLite: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc
    print(f"Migrated {json_path} -> {written_db}")
    print(f"  Size: {_format_savings(before_bytes, after_bytes)}")


def _migrate_to_json(
    json_path: Path, db_path: Path, *, compact: bool, force: bool
) -> None:
    if not _path_present(db_path):
        raise UsageError(f"State SQLite database not found: {db_path}")
    try:
        before_bytes = db_path.stat().st_size
        written_json = export_sqlite_to_json(
            db_path, json_path, compact=compact, force=force
        )
        after_bytes = written_json.stat().st_size
    except _STATE_IO_ERRORS as exc:
        raise CommandError(
            f"Failed to migrate {db_path} to JSON: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc
    mode = "compact" if compact else "pretty"
    print(f"Migrated {db_path} -> {written_json} ({mode} JSON)")
    print(f"  Size: {_format_savings(before_bytes, after_bytes)}")
    print(
        f"  Note: {db_path} was preserved on disk and stays authoritative while "
        "it exists. To switch to JSON, remove (or rename) it after confirming "
        f"{written_json} holds the state you want; AMUSSIS_STATE_BACKEND=json "
        "alone only writes the JSON mirror and loses JSON-only writes when "
        f"{db_path} is read again."
    )


def _cmd_migrate(args: argparse.Namespace, json_path: Path, db_path: Path) -> None:
    target = str(getattr(args, "to", "") or "").strip().lower()
    compact = bool(getattr(args, "compact", False))
    force = bool(getattr(args, "force", False))
    if target not in {"sqlite", "json"}:
        raise UsageError("Usage: amussis state migrate --to {sqlite|json} [--compact]")

    with exclusive_file_lock(json_path.with_suffix(".json.lock"), timeout=30.0, label="state"):
        if target == "sqlite":
            _migrate_to_sqlite(json_path, db_path, force=force)
            return
        _migrate_to_json(json_path, db_path, compact=compact, force=force)


def _stats_state(
    backend: str,
    json_path: Path,
    db_path: Path,
    *,
    json_exists: bool,
    db_exists: bool,
) -> Mapping[str, Any] | None:
    if backend == "sqlite" and db_exists:
        return _read_sqlite_state(db_path)
    if json_exists:
        return _read_json_state(json_path)
    return None


def _state_counts(state: Mapping[str, Any] | None) -> tuple[int, int, int]:
    if state is None:
        return 0, 0, 0
    work_items = state.get("work_items")
    scan_history = state.get("scan_history")
    dimension_scores = state.get("dimension_scores")
    work_item_count = len(work_items) if isinstance(work_items, Mapping) else 0
    scan_history_count = len(scan_history) if isinstance(scan_history, list) else 0
    dimension_score_count = (
        len(dimension_scores) if isinstance(dimension_scores, Mapping) else 0
    )
    return work_item_count, scan_history_count, dimension_score_count


def _wants_json_output(args: argparse.Namespace) -> bool:
    if bool(getattr(args, "json", False)):
        return True
    return str(getattr(args, "format", "") or "").strip().lower() == "json"


def _cmd_stats(args: argparse.Namespace, json_path: Path, db_path: Path) -> None:
    backend = _active_backend(json_path)
    json_size = _path_size_or_none(json_path)
    db_size = _path_size_or_none(db_path)
    json_exists, db_exists = json_size is not None, db_size is not None
    json_bytes = json_size or 0
    db_bytes = db_size or 0

    state = _stats_state(
        backend, json_path, db_path, json_exists=json_exists, db_exists=db_exists
    )
    work_item_count, scan_history_count, dimension_score_count = _state_counts(state)

    payload = {
        "backend": backend,
        "state_json": str(json_path),
        "state_db": str(db_path),
        "state_json_exists": json_exists,
        "state_db_exists": db_exists,
        "state_json_bytes": json_bytes,
        "state_db_bytes": db_bytes,
        "work_item_count": work_item_count,
        "scan_history_count": scan_history_count,
        "dimension_score_count": dimension_score_count,
    }
    if _wants_json_output(args):
        emit_document(payload)
        return

    print(f"State backend: {backend}")
    print(f"  state.json: {json_bytes:,} B ({'present' if json_exists else 'absent'})")
    print(f"  state.db:   {db_bytes:,} B ({'present' if db_exists else 'absent'})")
    print(f"  Work items:       {work_item_count}")
    print(f"  Scan history:     {scan_history_count}")
    print(f"  Dimension scores: {dimension_score_count}")


def _read_json_state(json_path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
    except _STATE_IO_ERRORS as exc:
        raise CommandError(
            f"Failed to read JSON state from {json_path}: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc
    if not isinstance(raw, dict):
        raise CommandError(
            f"State JSON root must be an object: {json_path}", exit_code=EXIT_FAILURE
        )
    return raw


def _read_sqlite_state(
    db_path: Path, *, verify_integrity: bool = False
) -> dict[str, Any]:
    try:
        return load_state_sqlite(db_path, verify_integrity=verify_integrity)
    except _STATE_IO_ERRORS as exc:
        raise CommandError(
            f"Failed to load SQLite state from {db_path}: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc


def _raise_round_trip_failure(source: Path, exc: BaseException) -> CommandError:
    raise CommandError(
        f"Lossless round-trip verification failed for {source}: {exc}",
        exit_code=EXIT_FAILURE,
    ) from exc


def _verify_sqlite_state(
    json_path: Path, db_path: Path, *, compare_json: bool
) -> None:
    db_state = _read_sqlite_state(db_path, verify_integrity=True)
    if compare_json:
        if not _path_present(json_path):
            raise UsageError(
                f"State JSON file not found for comparison: {json_path}"
            )
        if not _same_state(db_state, _read_json_state(json_path)):
            raise CommandError(
                f"State mismatch between {db_path} and {json_path}",
                exit_code=EXIT_FAILURE,
            )
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_json = export_sqlite_to_json(
                db_path, Path(tmp_dir) / "state.json", compact=True
            )
            tmp_db = migrate_json_to_sqlite(tmp_json, Path(tmp_dir) / "state.db")
            round_tripped = load_state_sqlite(tmp_db)
    except _STATE_IO_ERRORS as exc:
        _raise_round_trip_failure(db_path, exc)
    if not _same_state(round_tripped, db_state):
        raise CommandError(
            f"Lossless round-trip verification failed for {db_path}",
            exit_code=EXIT_FAILURE,
        )
    print(f"OK: {db_path} (PRAGMA integrity_check=ok, lossless round-trip verified)")


def _verify_json_state(
    json_path: Path, db_path: Path, *, compare_json: bool
) -> None:
    json_state = _read_json_state(json_path)
    if compare_json:
        if not _path_present(db_path):
            raise UsageError(
                f"State SQLite database not found for comparison: {db_path}"
            )
        db_state = _read_sqlite_state(db_path, verify_integrity=True)
        if not _same_state(db_state, json_state):
            raise CommandError(
                f"State mismatch between {db_path} and {json_path}",
                exit_code=EXIT_FAILURE,
            )
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_db = migrate_json_to_sqlite(json_path, Path(tmp_dir) / "state.db")
            round_tripped = load_state_sqlite(tmp_db)
    except _STATE_IO_ERRORS as exc:
        _raise_round_trip_failure(json_path, exc)
    if not _same_state(round_tripped, json_state):
        raise CommandError(
            f"Lossless round-trip verification failed for {json_path}",
            exit_code=EXIT_FAILURE,
        )
    print(f"OK: {json_path} (lossless round-trip verified)")


def _cmd_verify(args: argparse.Namespace, json_path: Path, db_path: Path) -> None:
    if not _path_present(json_path) and not _path_present(db_path):
        raise UsageError(f"No state file found at {json_path} or {db_path}")
    backend = _active_backend(json_path)
    compare_json = bool(getattr(args, "compare_json", False))

    if backend == "sqlite" and _path_present(db_path):
        _verify_sqlite_state(json_path, db_path, compare_json=compare_json)
        return

    if not _path_present(json_path):
        raise UsageError(f"State JSON file not found: {json_path}")
    _verify_json_state(json_path, db_path, compare_json=compare_json)


def _refuse_symlinked_db(db_path: Path) -> None:
    if db_path.is_symlink():
        raise UntrustedStateDirectoryError(
            f"Refusing symlinked SQLite state database: {db_path}"
        )
    for suffix in _SIDECAR_SUFFIXES:
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.is_symlink():
            raise UntrustedStateDirectoryError(
                f"Refusing symlinked SQLite state sidecar: {sidecar}"
            )


def cmd_state(args: argparse.Namespace) -> None:
    """Handle state storage subcommands: migrate, stats, verify."""
    action = getattr(args, "state_action", None)
    if action not in {"migrate", "stats", "verify"}:
        raise CommandError("Usage: amussis state {migrate|stats|verify}", exit_code=EXIT_USAGE)
    json_path = state_path(args)
    db_path = state_db_path(json_path)
    _refuse_symlinked_db(db_path)
    if action == "migrate":
        _cmd_migrate(args, json_path, db_path)
    elif action == "stats":
        _cmd_stats(args, json_path, db_path)
    else:
        _cmd_verify(args, json_path, db_path)


__all__ = ["cmd_state"]
