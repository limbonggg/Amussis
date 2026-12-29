"""Shared hook-module fixture writer for review context tests."""

from __future__ import annotations

from pathlib import Path


def write_hook_modules(tmp_path: Path, template: str) -> list[str]:
    """Create four ``hook*.ts`` modules from *template* (``{i}`` is the index)."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    paths = [hooks / f"hook{index}.ts" for index in range(4)]
    for index, path in enumerate(paths):
        path.write_text(template.replace("{i}", str(index)))
    return [str(path) for path in paths]
