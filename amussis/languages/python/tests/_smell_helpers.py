"""Shared helpers for Python smell detector tests."""

from __future__ import annotations

import textwrap
from pathlib import Path


def write_smell_source(tmp_path: Path, code: str, filename: str = "test_mod.py") -> Path:
    """Write a dedented Python file and return the directory containing it."""
    target = tmp_path / filename
    target.write_text(textwrap.dedent(code), encoding="utf-8")
    return tmp_path


def smell_ids(entries: list[dict]) -> set[str]:
    """Extract the set of smell IDs from detect_smells output."""
    return {entry["id"] for entry in entries}


def find_smell(entries: list[dict], smell_id: str) -> dict | None:
    """Find a specific smell entry by ID."""
    return next(
        (entry for entry in entries if entry["id"] == smell_id),
        None,
    )
