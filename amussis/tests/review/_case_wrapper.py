"""Shared pytest collection wrapper for split test-case modules."""

from __future__ import annotations

from types import ModuleType
from typing import Any


def export_cases(namespace: dict[str, Any], cases: ModuleType) -> None:
    """Expose a case module's test/Test symbols through *namespace*."""
    for name in dir(cases):
        if not (name.startswith("Test") or name.startswith("test_")):
            continue
        namespace[name] = getattr(cases, name)
    namespace["__all__"] = [
        name
        for name in namespace
        if name.startswith("Test") or name.startswith("test_")
    ]
