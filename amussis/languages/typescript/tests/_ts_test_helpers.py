"""Shared helpers for TypeScript detector test modules."""

from __future__ import annotations

from amussis.languages.typescript.tests._detector_support import (
    _root as _root,
    write_source as write_fixture,
)

__all__ = ["_root", "write_fixture"]
