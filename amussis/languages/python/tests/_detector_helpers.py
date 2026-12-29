"""Shared helper builders for Python detector tests."""

from __future__ import annotations

from pathlib import Path


def graph_entry(*, imports: set[str] | None = None) -> dict:
    return {
        "imports": imports or set(),
        "importers": set(),
        "importer_count": 0,
        "import_count": 0,
    }


def write_source(path: Path, content: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return str(path)
