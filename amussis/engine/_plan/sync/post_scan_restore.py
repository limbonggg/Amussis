"""State rollback helper for post-scan plan reconciliation."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from amussis.base.discovery.backup_rotation import read_document_text
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS

if TYPE_CHECKING:
    from amussis.state_io import StateModel

logger = logging.getLogger(__name__)


def restore_persisted_state(state: StateModel, target_path: Path | None) -> bool:
    """Adopt the last good disk document; False when no checkpoint is usable.

    Restoring in place makes the enclosing ``mutate_state`` write a no-op.
    """
    if target_path is None or not target_path.exists():
        return False
    try:
        payload = json.loads(read_document_text(target_path))
    except JSON_PARSE_EXCEPTIONS as exc:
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
