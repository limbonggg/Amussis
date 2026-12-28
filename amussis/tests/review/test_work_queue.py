"""Pytest collection wrapper for work-queue test cases."""

from __future__ import annotations

from . import work_queue_cases as _cases
from ._case_wrapper import export_cases

export_cases(globals(), _cases)
