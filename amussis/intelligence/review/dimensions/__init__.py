"""Review dimension name normalization.

The implementation lives in ``engine/contracts/review_dimensions/keys.py``
and is re-exported here so the intelligence layer keeps its historical import
path while there is exactly ONE definition of the canonical-name rule. All
review consumers import this package path.
"""

from __future__ import annotations

from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name

__all__ = [
    "normalize_dimension_name",
]
