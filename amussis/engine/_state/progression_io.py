"""Progression log I/O — load, append, and trim under the advisory file lock.

Owns the concurrency seam of the progression log: every write to
``progression.jsonl`` acquires the advisory lock here, torn tails are
repaired before appending, and the trim policy lives beside the lock it
serializes on.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_sequence
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.file_lock import _open_lock_file
from amussis.engine._state.progression_events import build_command_attempt_event
from amussis.engine._state.schema import get_state_dir

logger = logging.getLogger(__name__)

def progression_path() -> Path:
    """Return the canonical progression log path."""
    return get_state_dir() / "progression.jsonl"


def load_progression(path: Path | None = None) -> list[dict[str, Any]]:
    """Read all events from the progression log.

    Unparseable and non-object lines are skipped with a warning — the file is
    never erased, and only JSON objects are returned. An unreadable file is a
    best-effort read too: it returns the events parsed so far (possibly none)
    and logs a warning, because crashing a scan over a degraded audit log
    would lose more than the log itself.
    """
    target = path or progression_path()
    if not target.exists():
        return []
    events: list[dict[str, Any]] = []
    try:
        with open(target, encoding="utf-8", errors="replace") as fh:
            for lineno, raw_line in enumerate(fh, 1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, ValueError, RecursionError):
                    logger.warning(
                        "progression.jsonl line %d corrupt — skipped", lineno
                    )
                    continue
                if not isinstance(event, dict):
                    logger.warning(
                        "progression.jsonl line %d is not a JSON object — skipped",
                        lineno,
                    )
                    continue
                events.append(event)
    except OSError as exc:
        logger.warning("Could not read progression log: %s", exc)
    return events


def last_plan_checkpoint_timestamp(path: Path | None = None) -> str | None:
    """Return the most recent plan-checkpoint timestamp from the progression log."""
    for event in reversed(load_progression(path)):
        if event.get("event_type") != "plan_checkpoint":
            continue
        timestamp = event.get("timestamp")
        if isinstance(timestamp, str):
            return timestamp
    return None


def append_progression_event(
    event: dict[str, Any],
    *,
    path: Path | None = None,
    quiet_lock_warning: bool = False,
) -> None:
    """Append a single event to the progression log with advisory file lock.

    A failed write raises ``OSError``: every caller wraps this in
    ``except Exception`` as a best-effort audit seam, so swallowing the error
    here would make a lost event indistinguishable from a recorded one.  Only
    lock *acquisition* degrades (with a warning) to an unlocked append, since
    the event itself is still written.  A failed *trim* never raises: the
    event is already durable by then, so trim degradation logs its own
    warning instead of masquerading as an append failure.
    """
    target = path or progression_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, separators=(",", ":"), default=str) + "\n"
    _refuse_symlinked_progression_path(target)

    lock_path = target.with_suffix(".jsonl.lock")
    lock_fd = _try_acquire_progression_lock(
        lock_path, event, quiet_lock_warning
    )
    try:
        _append_progression_line(target, line)
    finally:
        if lock_fd is not None:
            _release_lock(lock_fd)
            _safe_close(lock_fd)

    _maybe_trim_progression(target, event)


def _append_progression_line(target: Path, line: str) -> None:
    """Append one complete line with O_APPEND semantics and an fsync."""
    _refuse_symlinked_progression_path(target)
    flags = os.O_CREAT | os.O_APPEND | os.O_RDWR
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    fd = os.open(str(target), flags, 0o600)
    try:
        size = os.fstat(fd).st_size
        if size > 0:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":
                os.lseek(fd, 0, os.SEEK_END)
                os.write(fd, b"\n")
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _maybe_trim_progression(target: Path, event: dict[str, Any]) -> None:
    """Trim on every 50th scan, warning instead of failing the append."""
    scan_count = event.get("scan_count")
    if not (isinstance(scan_count, int) and scan_count > 0 and scan_count % 50 == 0):
        return
    try:
        _trim_if_needed(target)
    except OSError as exc:
        # The event is already durably appended; a failed trim is log
        # maintenance degrading, not an append failure.  Propagating it
        # would let callers mislabel it as a lost event (or swallow it in
        # their best-effort except), so it surfaces here as its own warning.
        logger.warning(
            "Progression trim failed after a successful append: %s", exc
        )


def _refuse_symlinked_progression_path(target: Path) -> None:
    """Refuse a symlinked state dir, log file, or lock sidecar.

    ``record_command_attempt`` already enforced this for its own appends;
    hoisting the refusals into :func:`append_progression_event` itself
    makes every caller inherit them, so a non-CLI/library caller, a
    parent swap after the containment walk, or a cross-tree ``--state``
    layout cannot turn the audit log into a write through a repo-shipped
    link (``progression.jsonl -> ~/.bashrc``). ``is_symlink()`` also
    catches dangling links, which ``exists()`` misses.
    """
    # Refuse any symlinked component at or below the nearest existing
    # ancestor (an intermediate ``linkdir/sub/`` link must refuse, not
    # only the immediate parent). Components above that ancestor are the
    # operator's own layout (``/tmp`` is a symlink on macOS) and are not
    # judged here.
    # Judge components lexically: a leading run of symlinked components
    # is operator layout (``/tmp``/``/var`` on macOS); after the first
    # real component, any symlinked component refuses — this catches an
    # intermediate ``linkdir/sub/`` link, not only the immediate parent.
    parts = target.parent.parts
    cursor = Path(parts[0]) if parts else target.parent
    seen_real = False
    for part in parts[1:]:
        cursor = cursor / part
        if cursor.is_symlink():
            if seen_real:
                raise OSError(
                    f"Refusing to follow symlinked progression directory: {cursor}"
                )
        elif cursor.exists():
            seen_real = True
    if target.is_symlink():
        raise OSError(f"Refusing to follow symlinked progression log: {target}")
    if target.with_suffix(".jsonl.lock").is_symlink():
        raise OSError(
            f"Refusing to follow symlinked progression lock: {target.with_suffix('.jsonl.lock')}"
        )


_MAX_LINES = 2000


def _trim_if_needed(path: Path, max_lines: int = _MAX_LINES) -> None:
    """Keep the last *max_lines* when the file grows too large.

    The read-modify-write runs under the same advisory lock as
    ``append_progression_event``, so a concurrent append is serialized rather
    than overwritten, and the rewrite goes through ``safe_write_text``
    (temp file + ``os.replace``), so an interrupted write cannot truncate the
    log.  ``OSError`` propagates to the caller instead of being swallowed.
    """
    _refuse_symlinked_progression_path(path)
    lock_fd = _open_lock_file(path.with_suffix(".jsonl.lock"))
    try:
        _acquire_lock(lock_fd)
        _trim_locked(path, max_lines)
    except OSError as exc:
        logger.warning("Progression trim failed: %s", exc)
        raise
    finally:
        _release_lock(lock_fd)
        _safe_close(lock_fd)


def _trim_locked(path: Path, max_lines: int) -> None:
    """Keep the last *max_lines* while the advisory lock is held."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.readlines()
    if len(lines) > max_lines:
        safe_write_text(path, "".join(lines[-max_lines:]))


_LOCK_TIMEOUT = 2.0

_LOCK_FALLBACK_MESSAGE = (
    "Could not acquire progression lock for %s — appending without lock"
)


_LOCK_RETRY_ERRNOS = frozenset({
    getattr(__import__("errno"), "EACCES", 13),
    getattr(__import__("errno"), "EAGAIN", 11),
    getattr(__import__("errno"), "EDEADLK", 35),
})


def _try_acquire_progression_lock(
    lock_path: Path,
    event: dict[str, Any],
    quiet_lock_warning: bool,
) -> int | None:
    """Open and lock the sidecar; degrade to an unlocked append if refused."""
    lock_fd: int | None = None
    try:
        lock_fd = _open_lock_file(lock_path)
        _acquire_lock(lock_fd)
    except Exception:
        if lock_fd is not None:
            _safe_close(lock_fd)
            lock_fd = None
        if lock_path.is_symlink():
            raise OSError(
                f"Refusing to follow symlinked progression lock: {lock_path}"
            ) from None
        event_type = event.get("event_type", "unknown")
        if quiet_lock_warning:
            logger.debug(_LOCK_FALLBACK_MESSAGE, event_type)
            return None
        logger.warning(_LOCK_FALLBACK_MESSAGE, event_type)
        return None
    return lock_fd


def _acquire_lock(lock_fd: int) -> None:
    deadline = time.monotonic() + _LOCK_TIMEOUT
    while True:
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in _LOCK_RETRY_ERRNOS:
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Could not acquire progression lock within {_LOCK_TIMEOUT}s"
                ) from None
            time.sleep(0.05)


def _release_lock(lock_fd: int) -> None:
    with contextlib.suppress(OSError):
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


def _safe_close(fd: int) -> None:
    with contextlib.suppress(OSError):
        os.close(fd)


def _recordable_command_attempt_target(state_dir: Path | None) -> Path | None:
    """Return the progression path only when its state dir is safe to write."""
    target_dir = Path(state_dir) if state_dir is not None else progression_path().parent
    if not target_dir.is_dir() or target_dir.is_symlink():
        return None
    target = target_dir / "progression.jsonl"
    if target.is_symlink():
        return None
    if target.with_suffix(".jsonl.lock").is_symlink():
        return None
    return target


def record_command_attempt(
    *,
    command: str,
    subcommand: str | None,
    outcome: str,
    exit_code: int,
    error_code: str | None = None,
    state_dir: Path | None = None,
    timestamp: str | None = None,
) -> None:
    """Best-effort append of one ``command_attempt`` friction signal.

    Observability must never break the product: every failure here —
    including a malformed envelope — is swallowed at debug level, so the
    caller's exit code and output are untouched. Three guards run before
    the append itself:

    * no state directory, no record: ``.amussis`` is never created for
      observability alone (scan's own preflight owns creation semantics);
    * a symlinked state directory, progression file, or lock sidecar is
      never followed — a bare ``is_symlink()`` also catches dangling
      links, which ``exists()`` misses — so a repository-shipped link
      cannot turn friction logging into a write outside the project;
    * the append runs through :func:`append_progression_event`, i.e. the
      same single-line O_APPEND path and advisory lock as every other
      progression event, outside any state lock.
    """
    try:
        if not isinstance(command, str) or not command:
            return
        target = _recordable_command_attempt_target(state_dir)
        if target is None:
            return
        append_progression_event(
            build_command_attempt_event(
                command=command,
                subcommand=subcommand,
                outcome=outcome,
                exit_code=exit_code,
                error_code=error_code,
                timestamp=timestamp,
            ),
            path=target,
            quiet_lock_warning=True,
        )
    except Exception as exc:  # observability never breaks the product
        logger.debug("command_attempt observability write failed: %s", exc)
        return


def _execution_entry_since(entry: dict[str, Any], since: str | None) -> bool:
    """Return whether *entry* falls at or after *since* (or no cutoff is set)."""
    if not since:
        return True
    timestamp = entry.get("timestamp", "")
    return not (isinstance(timestamp, str) and timestamp < since)


def execution_log_ids_since(
    plan: dict[str, Any],
    since: str | None,
) -> tuple[list[str], list[str]]:
    """Extract resolved and skipped issue IDs from execution log since *since*."""
    resolved: list[str] = []
    skipped: list[str] = []
    for entry in coerce_sequence(plan.get("execution_log")):
        if not isinstance(entry, dict):
            continue
        if not _execution_entry_since(entry, since):
            continue
        action = entry.get("action", "")
        ids = coerce_sequence(entry.get("issue_ids"))
        if not ids:
            continue
        if action in ("resolve", "done"):
            resolved.extend(ids)
        elif action == "skip":
            skipped.extend(ids)
    return resolved, skipped


__all__ = [
    "append_progression_event",
    "execution_log_ids_since",
    "last_plan_checkpoint_timestamp",
    "load_progression",
    "progression_path",
    "record_command_attempt",
]
