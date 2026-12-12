"""Engine-internal facade for state schema access (L4 public door).

The ROOT-level ``state_io``/``state_ops`` shims are the operator-facing
compatibility surface and their edges are budgeted per source layer — engine
modules consuming them inflate the L4 root-edge budget. This module is the
sanctioned engine-local door for the small set of state symbols engine
packages legitimately share across `_`-private package boundaries inside L4
(and for L5 intelligence consumers). It is registered as a facade in
``tools/arch/facade_lint.py``; importing ``amussis.engine._state`` internals
directly from outside that package remains a ratcheted bypass.

Long-term direction (architecture audit): this narrow port is where the
dict-typed boundary graduates into a typed one — extend it deliberately,
never by accident.
"""

from __future__ import annotations

from amussis.engine._state.issue_semantics import is_review_work_item
from amussis.engine._state.schema import (
    Issue,
    ScanDiff,
    StateModel,
    utc_now,
    work_items_of,
)

__all__ = [
    "Issue",
    "ScanDiff",
    "StateModel",
    "is_review_work_item",
    "utc_now",
    "work_items_of",
]
