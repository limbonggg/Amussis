"""Review dimension name normalization.

The implementation lives in ``base`` (beside the legacy dimension constants)
and is re-exported here so the intelligence layer keeps its historical import
path while there is exactly ONE definition of the canonical-name rule. All
review consumers import this package path; base stays self-contained.
"""

from __future__ import annotations

from amussis.base.subjective_dimensions_constants import normalize_dimension_name

__all__ = [
    "normalize_dimension_name",
]
