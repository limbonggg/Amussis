"""Shared helpers for the ruff-backed Python detector tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from amussis.base.discovery.source import set_exclusions
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors import unused as unused_mod
from amussis.tests.lang.common._source_writer import write_source


def write_py(project: Path, relative: str, code: str) -> Path:
    return Path(write_source(project, relative, code))


def unused_project(project: Path) -> Path:
    """A tree where every file has an unused import."""
    write_py(project, "app.py", "import sys\n\nprint('app')\n")
    write_py(project, "core.py", "import sys\n\nprint('core')\n")
    write_py(project, "billing/core.py", "import os\n\nprint('billing')\n")
    return project


@contextmanager
def project_scope(project: Path) -> Iterator[None]:
    """Scan *project* with none of amussis's own exclusions in play."""
    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions([])
        yield


def unused_entry(file: str, *, col: int = 0) -> dict:
    """One parsed unused-import finding in detector output shape."""
    return {
        "file": file,
        "line": 1,
        "col": col,
        "name": "os",
        "category": "imports",
    }


def stub_ruff_refusal_with_pyflakes(monkeypatch, entry: dict) -> None:
    """Make ruff refuse and pyflakes return *entry*, exercising the fallback."""
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
    monkeypatch.setattr(
        unused_mod, "_try_pyflakes", lambda path, category: [dict(entry)]
    )
