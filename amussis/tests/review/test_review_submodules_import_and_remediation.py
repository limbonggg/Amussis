"""Pytest collection wrapper for review import/remediation submodule cases."""

from __future__ import annotations

from . import review_submodules_import_and_remediation_cases as _cases
from ._case_wrapper import export_cases

export_cases(globals(), _cases)
