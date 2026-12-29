"""Pytest collection wrapper for review submodule test cases."""

from __future__ import annotations

from . import review_submodules_cases as _cases
from ._case_wrapper import export_cases

export_cases(globals(), _cases)
