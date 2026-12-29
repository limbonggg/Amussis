"""Shared helpers for Python smell detector tests."""

from pathlib import Path

import pytest

from amussis.languages.python.tests._smell_helpers import (
    find_smell,
    smell_ids,
    write_smell_source as _write_smell_source,
)

__all__ = ["find_smell", "smell_ids", "write_py"]


@pytest.fixture()
def write_py(tmp_path: Path):
    """Fixture that returns a helper to write a Python file and get the directory."""

    def _write(code: str, filename: str = "test_mod.py") -> Path:
        return _write_smell_source(tmp_path, code, filename)

    return _write
