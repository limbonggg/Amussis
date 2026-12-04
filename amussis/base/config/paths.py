"""Project config file location.

Kept in its own module so the hermetic state sandbox has exactly one
rebind target (``amussis.tests._hermetic_state.STATE_PATH_RESOLVERS``) and
``load``/``settings``/``scope_migration`` share one definition instead of
importing each other for the path.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.paths import get_project_root


def _default_config_file() -> Path:
    """Resolve config path from the active runtime project root."""
    return get_project_root() / ".amussis" / "config.json"


__all__ = ["_default_config_file"]
