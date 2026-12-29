"""Shared graph-entry and dummy-file fixtures for detector tests."""

from __future__ import annotations

from pathlib import Path


def graph_entry(
    *,
    imports: set[str] | None = None,
    importer_count: int = 0,
    importers: list[str] | None = None,
) -> dict:
    """Build a minimal graph node dict."""
    return {
        "imports": set(imports) if imports else set(),
        "importer_count": importer_count,
        "importers": list(importers) if importers else [],
    }


def write_file(path: Path, lines: int = 20) -> Path:
    """Write a dummy file with the given number of lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"line {index}" for index in range(lines))
    path.write_text(body)
    return path
