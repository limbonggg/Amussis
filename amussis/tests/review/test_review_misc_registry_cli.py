"""Pytest collection wrapper for review registry/CLI test cases."""

from __future__ import annotations

from . import review_misc_cases_registry_cli as _cases
from ._case_wrapper import export_cases

export_cases(globals(), _cases)
