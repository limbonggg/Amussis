"""Shared helper builders for Python detector tests."""

from __future__ import annotations

from pathlib import Path

from amussis.tests.lang.common._source_writer import write_source as _write_source


def graph_entry(*, imports: set[str] | None = None) -> dict:
    return {
        "imports": imports or set(),
        "importers": set(),
        "importer_count": 0,
        "import_count": 0,
    }


def write_source(path: Path, content: str) -> str:
    return _write_source(path.parent, path.name, content)
