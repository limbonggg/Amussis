"""State rollback helper for post-scan plan reconciliation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from amussis.base.exception_sets import (
    JSON_PARSE_EXCEPTIONS,
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    StateStorageReadOnlyError,
    UntrustedStateDirectoryError,
)
from amussis.engine.state_api import load_state_raw, state_document_exists

if TYPE_CHECKING:
    from amussis.state_io import StateModel

logger = logging.getLogger(__name__)

#: Typed storage failures the state door raises around a load. A rollback is a
#: best-effort recovery of an already-failed save, so an unreadable store means
#: "no usable checkpoint" (False), never a second exception that hides the
#: original save failure. Deliberately not ``CommandError`` wholesale: an
#: unrelated command error is a programming mistake and must stay visible.
_STATE_STORAGE_ERRORS = (
    StateStorageCorruptError,
    StateStorageForwardIncompatibleError,
    StateStorageOwnershipError,
    StateStoragePathError,
    StateStorageReadOnlyError,
    UntrustedStateDirectoryError,
)

#: Everything the restore read may raise without invalidating its contract:
#: the shared parse/IO tuple plus the typed storage family above. Kept as one
#: annotated constant because a starred tuple inline in ``except`` is not a
#: valid exception expression for the type checker.
_RESTORE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    *JSON_PARSE_EXCEPTIONS,
    *_STATE_STORAGE_ERRORS,
)


def restore_persisted_state(state: StateModel, target_path: Path | None) -> bool:
    """Adopt the last good disk document; False when no checkpoint is usable.

    Restoring in place makes the enclosing ``mutate_state`` write a no-op.

    Never raises a storage or parse error: this runs after a plan
    reconciliation save already failed, so an unreadable checkpoint is
    reported as ``False`` and the caller keeps the original failure. Only
    programming errors (``TypeError`` and the like) escape.
    """
    if target_path is None:
        return False
    try:
        # Ask the state door whether a document exists (state.json or the
        # SQLite companion), and read the same store the ordinary load uses:
        # when ``state.db`` is active it is authoritative and ``state.json``
        # is only a best-effort mirror, so adopting the mirror would let the
        # enclosing mutation write it back over the database.
        if not state_document_exists(target_path):
            return False
        payload = load_state_raw(target_path)
    except _RESTORE_EXCEPTIONS as exc:
        logger.warning(
            "Could not restore persisted state from %s after failed plan "
            "reconciliation save: %s",
            target_path,
            exc,
        )
        return False
    if not isinstance(payload, dict) or not isinstance(
        payload.get("work_items"), dict
    ):
        logger.warning(
            "Could not restore persisted state from %s after failed plan "
            "reconciliation save: not a state document",
            target_path,
        )
        return False
    cast(dict[str, Any], state).clear()
    cast(dict[str, Any], state).update(payload)
    return True


__all__ = ["restore_persisted_state"]
