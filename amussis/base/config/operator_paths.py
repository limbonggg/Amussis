"""Operator-config location helpers.

Pure path resolution split out of :mod:`amussis.base.config.operator`:
the standard user-level location and the containment description make
no trust decision themselves -- whether a located file carries any
authority is decided by the caller in ``operator``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = ["_containment_root_text", "_default_operator_config_path"]


def _default_operator_config_path() -> Path:
    """Return the standard user-level location, ignoring the env override."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()
    return (base / "amussis" / "config.json").resolve()


def _containment_root_text() -> str:
    """Best-effort description of the tree the config was found inside."""
    try:
        from amussis.base.discovery.paths import get_project_root

        return str(get_project_root())
    except Exception:  # pragma: no cover - defensive
        return "the scanned tree"
