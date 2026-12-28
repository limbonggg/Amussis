"""Shared helpers for TypeScript detector test modules."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _root(tmp_path, set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def write_fixture(tmp_path: Path, name: str, content: str) -> Path:
    """Write *content* to *tmp_path*/*name*, creating parents, and return it."""
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path
