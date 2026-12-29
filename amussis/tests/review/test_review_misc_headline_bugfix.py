"""Pytest collection wrapper for review headline bugfix test cases."""

from __future__ import annotations

from . import review_misc_cases_headline_bugfix as _cases
from ._case_wrapper import export_cases

export_cases(globals(), _cases)
