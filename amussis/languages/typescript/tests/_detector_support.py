"""Shared fixture and helpers for TypeScript detector tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from amussis.languages.typescript.detectors.contracts import DetectorResult
from amussis.tests.lang.common._source_writer import write_source as _write_source_file


@pytest.fixture(autouse=True)
def _root(set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def write_source(tmp_path: Path, name: str, content: str) -> Path:
    """Write one TypeScript fixture file under *tmp_path* and return its path."""
    return Path(_write_source_file(tmp_path, name, content))


def detect_entries(
    detector: Callable[[Path], DetectorResult[dict]], path: Path
) -> tuple[list[dict], int]:
    """Run *detector* on *path* and return its ``(entries, population_size)``."""
    result = detector(path)
    return result.entries, result.population_size
