"""Shared backup-rotation mechanics for durable JSON artifacts.

A state file and a plan file are both "a primary document plus a ``.bak``
recovery copy", and both rotate that copy under the same rules: the backup is
written atomically, an unparseable primary is never promoted over the last
good copy, and a rotation that cannot happen stops the write that follows it.

The mechanics live here because the two layers cannot share a module between
them: ``amussis.engine._state.persistence`` imports ``amussis.engine.plan_state``
(which re-exports ``amussis.engine._plan.persistence``), so a helper placed in
either persistence module -- or anywhere else in that import cone -- would close
an import cycle.  This module sits below both of them: it imports nothing from
``amussis.engine`` and knows nothing about plans or states.

What a layer supplies is data, not behaviour: the predicate that says whether
the primary's bytes are a document this layer may promote, the artifact's own
diagnostic templates, and the logger that records them.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import atomic_write_bytes, quarantine_copy
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.base.log_fallbacks import log_best_effort

DocumentPredicate = Callable[[bytes], bool]

#: Shared byte ceiling for one persisted state/plan document read. Oversized
#: documents fail closed as unreadable instead of loading a partial prefix or
#: materialising an unbounded payload in memory.
DOCUMENT_MAX_BYTES = 64 * 1024 * 1024


class DocumentTooLargeError(ValueError):
    """A bounded document read refused a document over the byte cap.

    A ``ValueError`` so parse/corruption recovery handles it as one more
    unusable document, but a named one so the recovery message says why.
    """


def read_document_bytes(path: Path, *, max_bytes: int | None = None) -> bytes:
    """Read one document under the shared byte cap.

    Reads at most ``limit + 1`` bytes so an oversized file is refused without
    loading it whole. ``DocumentTooLargeError`` names the path and limit so
    callers' parse/corruption recovery treats it like any other unusable
    document while the message says why.
    """
    limit = DOCUMENT_MAX_BYTES if max_bytes is None else max_bytes
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise DocumentTooLargeError(
            f"Document {path} exceeds the {limit}-byte read cap"
        )
    return data


def read_document_text(path: Path, *, max_bytes: int | None = None) -> str:
    """Read one UTF-8 document under the shared byte cap."""
    return read_document_bytes(path, max_bytes=max_bytes).decode("utf-8")


@dataclass(frozen=True)
class QuarantineMessages:
    """A layer's own words for the two preservation outcomes.

    ``failure`` is formatted with ``path`` and ``error_kind`` (the exception
    type name, never its message -- see ``quarantine_copy_best_effort``);
    ``preserved`` is formatted with ``target``.  Keeping these as data lets
    each layer retain its exact diagnostic wording while the mechanics stay
    shared.
    """

    failure: str
    preserved: str


def parses_as_json_object(data: bytes) -> bool:
    """True when ``data`` decodes to a JSON object.

    The root a state or plan document must have.  Anything else -- a torn
    write, a JSON list, a file that is not UTF-8 -- is not a document a layer
    may promote over its last good copy.
    """
    try:
        parsed = json.loads(data.decode("utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return False
    return isinstance(parsed, dict)


def backup_path(primary: Path) -> Path:
    """Return the recovery copy's path for *primary*."""
    return primary.with_suffix(".json.bak")


def backup_is_current(primary: Path, backup: Path) -> bool:
    """True when the backup already holds exactly the primary's bytes.

    This is the "once per transaction" guard: a rotation that would copy the
    same bytes over the same backup is not a rotation, and churning the backup
    loses the copy worth keeping.
    """
    try:
        primary_size = primary.stat().st_size
        if backup.stat().st_size != primary_size:
            return False
        if primary_size > DOCUMENT_MAX_BYTES:
            return False
        return read_document_bytes(backup) == read_document_bytes(primary)
    except (OSError, ValueError):
        return False


def atomic_backup(primary: Path, backup: Path, *, loadable: DocumentPredicate | None = None) -> bool:
    """Write *backup* from *primary* via temp+fsync+rename; report whether it was written.

    ``shutil.copy2`` truncated the destination first, so a crash mid-copy left
    a truncated file where the last good copy used to be.  The backup is the
    recovery path for the primary file; it must be at least as atomic as the
    primary.

    Returns ``False`` without touching *backup* when the primary does not load:
    promoting a corrupt document would overwrite the only good copy, which is
    exactly the state a recovery is trying to escape.  *loadable* is the
    layer's own document predicate; the default is the JSON-object check,
    which layers that validate deeper than the root shape must override.

    ``OSError`` propagates: a rotation that failed mid-flight (unreadable
    primary, a backup that cannot be replaced -- a directory occupying the
    name, permissions, disk full) must abort the surrounding save.  Only the
    unusable-primary case is a deliberate refusal; the fail-closed decision
    is made once, in :func:`take_backup_once`.
    """
    try:
        data = read_document_bytes(primary)
    except ValueError:
        return False
    predicate = loadable or parses_as_json_object
    if not predicate(data):
        return False
    atomic_write_bytes(backup, data)
    return True


def quarantine_copy_best_effort(
    path: Path, *, messages: QuarantineMessages, logger: logging.Logger
) -> Path | None:
    """Copy *path* aside under a quarantine name; report the archive, or ``None``.

    Copy, not rename: a rename is the one operation that *takes a path away*,
    and nothing here has established that this tool wrote the file -- the
    loaders accept a path, so a caller can point them at anybody's file.  A
    copy keeps the bytes and leaves the file where its owner left it.

    The name, the no-follow write and the byte-identical reuse are the shared
    quarantine core's job (:func:`file_paths.quarantine_copy`), so one glob
    finds every archive the tool has kept.

    A preservation that fails is logged and reported as ``None``, never
    raised: the caller is mid-load or mid-repair and has to hand back a usable
    document either way.  The WARNING is logged on every preservation,
    including a reuse of an identical archive -- the caller reports the repair
    to stderr each time it happens, so the log line stays in step with what
    the user sees.
    """
    try:
        target = quarantine_copy(path)
    except OSError as exc:
        log_best_effort(
            logger,
            logging.ERROR,
            messages.failure.format(path=path, error_kind=type(exc).__name__),
        )
        return None
    log_best_effort(logger, logging.WARNING, messages.preserved.format(target=target))
    return target


def take_backup_once(
    primary: Path,
    backup: Path,
    *,
    loadable: DocumentPredicate | None = None,
    label: str,
    messages: QuarantineMessages,
    logger: logging.Logger,
) -> bool:
    """Refresh *backup* from *primary*, unless the backup is already current.

    Fail closed: the backup is the recovery path, so when it cannot be
    refreshed (an ``OSError`` from reading the primary or replacing the
    backup), the error propagates and the caller must not write the new
    primary -- saving would otherwise advance the document with no good copy
    left behind.  The one deliberate non-raise is the primary that does not
    load: promoting it would overwrite the only good copy, so it is
    quarantined instead and the rotation is refused.  *loadable* is the
    layer's own document predicate; the default is the JSON-object check.
    """
    if backup_is_current(primary, backup):
        return False
    promoted = atomic_backup(primary, backup, loadable=loadable)
    if not promoted:
        quarantine_copy_best_effort(primary, messages=messages, logger=logger)
        logger.warning(
            "Refusing to rotate %s backup %s: %s is not a loadable %s document",
            label,
            backup,
            primary,
            label,
        )
        return False
    return True


__all__ = [
    "DOCUMENT_MAX_BYTES",
    "DocumentTooLargeError",
    "DocumentPredicate",
    "QuarantineMessages",
    "atomic_backup",
    "backup_is_current",
    "backup_path",
    "parses_as_json_object",
    "quarantine_copy_best_effort",
    "read_document_bytes",
    "read_document_text",
    "take_backup_once",
]
