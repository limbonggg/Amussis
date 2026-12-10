"""Leaf resolution of the active project root, below both paths and text_utils."""

from __future__ import annotations

import os
from pathlib import Path

from amussis.base.runtime_state import RuntimeContext, resolve_runtime_context

_default_project_root_cache: tuple[tuple[str, str], Path] | None = None


def _default_project_root() -> Path:
    """Resolve default project root from current environment and CWD.

    Memoized per (input path, cwd): a scan issues thousands of
    ``get_project_root()`` calls against an unchanged environment, and
    ``Path.resolve()`` stats every path component. Keying by the inputs keeps
    the cache correct when a caller changes directory or the env override.
    """
    global _default_project_root_cache
    base = Path(os.environ.get("AMUSSIS_ROOT", Path.cwd()))
    key = (str(base), str(Path.cwd()))
    cached = _default_project_root_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    resolved = base.resolve()
    _default_project_root_cache = (key, resolved)
    return resolved


def get_project_root(
    *,
    project_root: Path | str | None = None,
    runtime: RuntimeContext | None = None,
) -> Path:
    """Return the active project root.

    Priority order:
    1. Explicit ``project_root`` argument
    2. Explicit/ambient ``RuntimeContext.project_root``
    3. Environment/CWD default
    """
    if project_root is not None:
        return Path(project_root).resolve()

    override = resolve_runtime_context(runtime).project_root
    if override is not None:
        return Path(override).resolve()
    return _default_project_root()


__all__ = ["get_project_root"]
