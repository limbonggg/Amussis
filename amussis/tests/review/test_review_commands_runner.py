"""Pytest collection wrapper for review prepare runner helper test cases."""

from __future__ import annotations

from . import review_commands_runner_cases as _cases

for _name in dir(_cases):
    if not (_name.startswith("Test") or _name.startswith("test_")):
        continue
    globals()[_name] = getattr(_cases, _name)

__all__ = [name for name in globals() if name.startswith("Test") or name.startswith("test_")]
