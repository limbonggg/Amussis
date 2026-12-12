"""Engine-internal facade for state/scoring access (L4 public door).

The ROOT-level ``state_io``/``state_ops`` shims are the operator-facing
compatibility surface and their edges are budgeted per source layer — engine
modules consuming them inflate the L4 root-edge budget. This module is the
sanctioned engine-local door for the state and scoring symbols packages
legitimately share across `_`-private package boundaries inside L4 (and for
L5 intelligence consumers with no root edge to spend). It is registered as a
facade for both rules in ``tools/arch/facade_lint.py``; importing
``amussis.engine._state`` or ``amussis.engine._scoring`` internals directly
from outside those packages remains a ratcheted bypass.

Long-term direction (architecture audit): this narrow port is where the
dict-typed boundary graduates into a typed one — extend it deliberately,
never by accident.
"""

from __future__ import annotations

from amussis.engine._state.filtering import (
    merge_group_adjacency,
    merge_group_representative,
    path_scoped_issues,
)
from amussis.engine._state.issue_semantics import (
    is_assessment_request,
    is_review_work_item,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.resolution import coerce_assessment_score
from amussis.engine._state.schema import (
    Issue,
    ScanDiff,
    StateModel,
    scan_metrics_available,
    utc_now,
    work_items_of,
)
from amussis.engine._state.schema_scores import (
    ScoreSnapshot,
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine._state.schema_types_review import AssessmentImportAuditEntry
from amussis.engine._scoring.policy.core import (
    HOLISTIC_POTENTIAL,
    SUBJECTIVE_TARGET_MATCH_TOLERANCE,
    detector_policy,
    matches_target_score,
)
from amussis.engine._scoring.results.core import (
    compute_score_impact,
    get_dimension_for_detector,
)
from amussis.engine._scoring.results.health import compute_health_score
from amussis.engine._scoring.detection import merge_potentials

__all__ = [
    "AssessmentImportAuditEntry",
    "HOLISTIC_POTENTIAL",
    "Issue",
    "MergeScanOptions",
    "SUBJECTIVE_TARGET_MATCH_TOLERANCE",
    "ScanDiff",
    "ScoreSnapshot",
    "StateModel",
    "coerce_assessment_score",
    "compute_health_score",
    "compute_score_impact",
    "detector_policy",
    "get_dimension_for_detector",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "is_assessment_request",
    "is_review_work_item",
    "matches_target_score",
    "merge_group_adjacency",
    "merge_group_representative",
    "merge_potentials",
    "merge_scan",
    "path_scoped_issues",
    "scan_metrics_available",
    "utc_now",
    "work_items_of",
]
