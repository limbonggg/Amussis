"""Runtime query payload path helpers."""

from __future__ import annotations

from pathlib import Path

from amussis.base.runtime_state import current_runtime_context
from amussis.base.discovery.paths import get_project_root


def query_file_path() -> Path:
    """Return the active query payload file path."""
    runtime = current_runtime_context()
    if isinstance(runtime.query_file, Path):
        return runtime.query_file
    return get_project_root() / ".amussis" / "query.json"


__all__ = ["query_file_path"]
