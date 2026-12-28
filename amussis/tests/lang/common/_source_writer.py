"""Shared source-file writer for language-plugin tests."""

from __future__ import annotations

from pathlib import Path


def write_source(root: Path, rel_path: str, content: str) -> str:
    """Write *content* under *root* at *rel_path* and return its path string."""
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target)
