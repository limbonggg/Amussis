"""State write helper: rotate the backup, then replace the primary atomically.

Split out of ``engine._state.persistence``. This module stays a leaf — it
imports only stdlib; its two seams are injected by the persistence module — so it cannot join the
static import cycle the state package participates in. The two seams that
tests patch (``take_backup_once`` and ``safe_write_text``) are passed in by
the persistence module, which keeps looking them up where callers patch them.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


def _write_state_file(
    state_path: Path,
    content: str,
    *,
    rotate_backup: bool,
    take_backup_once: Callable[[Path], bool],
    safe_write_text: Callable[..., None],
) -> None:
    """Write already-serialized state bytes atomically, rotating the backup first.

    A rotation ``OSError`` propagates from ``take_backup_once`` before the
    primary write starts: a save that cannot leave a good ``state.json.bak``
    behind must not replace the primary either. It goes through the same
    warning, logged error and re-raise as a failed primary write -- the
    rotation read is exactly where an unreadable primary surfaces, and a raw
    traceback there told the user nothing.
    """
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        if rotate_backup and state_path.exists():
            take_backup_once(state_path)
        safe_write_text(state_path, content, durable=True)
    except OSError as ex:
        logger.error("Failed to write state to %s: %s", state_path, ex)
        print(f"  Warning: Could not save state: {ex}", file=sys.stderr)
        raise


def _content_is_on_disk(state_path: Path, content: str) -> bool:
    """True when ``content`` is already exactly what the file holds.

    ``safe_write_text`` writes through a text handle, so on Windows the file
    carries CRLF while ``content`` has LF. ``read_text`` opens in universal-newline
    mode and normalizes both back to LF, which is what makes this comparable.
    """
    try:
        with state_path.open("r", encoding="utf-8", newline=None) as handle:
            return handle.read(len(content) + 1) == content
    except (OSError, UnicodeDecodeError):
        return False
