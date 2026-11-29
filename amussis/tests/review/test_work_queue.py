"""Pytest collection wrapper for work-queue test cases."""

from __future__ import annotations

from . import work_queue_cases as _cases

for _name in dir(_cases):
    if not (_name.startswith("Test") or _name.startswith("test_")):
        continue
    globals()[_name] = getattr(_cases, _name)

__all__ = [name for name in globals() if name.startswith("Test") or name.startswith("test_")]
