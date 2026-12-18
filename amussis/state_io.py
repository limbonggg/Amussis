"""State I/O and schema facade.

Prefer this module when callers need persistence and schema contracts.
Use ``amussis.state_score_snapshot`` for score-only access (re-exported by
``amussis.state_scoring`` alongside the scoring policy reads).
"""

from __future__ import annotations

from amussis.engine._state.persistence import (
    detector_cache_path,
    is_addressable_state_path,
    load_detector_cache,
    load_state,
    mutate_state,
    mutate_state_and_plan,
    resolve_state_path,
    save_detector_cache,
    save_state,
    state_dir_anchor,
)
from amussis.engine._state.sqlite_store import (
    export_sqlite_to_json,
    is_sqlite_backend_enabled,
    load_state_sqlite,
    migrate_json_to_sqlite,
    state_db_path,
)
from amussis.engine.contracts.issues import Issue, WorkItem
from amussis.engine.contracts.state_types import (
    ContextInsight,
    DimensionContext,
)
from amussis.engine._state.schema_scores import json_default
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import (
    scan_inventory_available,
    scan_metadata,
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
    work_items_of,
)
from amussis.engine.contracts.state_types import (
    ConcernDismissal,
    DimensionScore,
    ScanMetadataModel,
    ScanDiff,
    StateModel,
    StateStats,
    SubjectiveAssessment,
    SubjectiveAssessmentJudgment,
    SubjectiveIntegrity,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    empty_state,
    ensure_state_defaults,
    get_state_dir,
    get_state_file,
    migrate_state_keys,
    validate_state_invariants,
)

__all__ = [
    "ConcernDismissal",
    "CURRENT_VERSION",
    "ContextInsight",
    "DimensionContext",
    "DimensionScore",
    "Issue",
    "ScanMetadataModel",
    "ScanDiff",
    "StateModel",
    "StateStats",
    "SubjectiveAssessment",
    "SubjectiveAssessmentJudgment",
    "SubjectiveIntegrity",
    "WorkItem",
    "detector_cache_path",
    "empty_state",
    "ensure_state_defaults",
    "export_sqlite_to_json",
    "get_state_dir",
    "get_state_file",
    "is_addressable_state_path",
    "is_sqlite_backend_enabled",
    "json_default",
    "load_detector_cache",
    "load_state",
    "load_state_sqlite",
    "migrate_json_to_sqlite",
    "migrate_state_keys",
    "mutate_state",
    "mutate_state_and_plan",
    "resolve_state_path",
    "save_detector_cache",
    "save_state",
    "scan_inventory_available",
    "scan_metadata",
    "scan_metrics_available",
    "scan_reconstructed_issue_count",
    "scan_source",
    "state_db_path",
    "state_dir_anchor",
    "utc_now",
    "validate_state_invariants",
    "work_items_of",
]
