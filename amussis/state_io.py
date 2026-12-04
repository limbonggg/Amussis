"""State I/O and schema facade.

Prefer this module when callers need persistence and schema contracts.
Use ``amussis.state_scoring`` for score-only access.
"""

from __future__ import annotations

from amussis.engine._state.persistence import (
    is_addressable_state_path,
    load_state,
    mutate_state,
    mutate_state_and_plan,
    resolve_state_path,
    save_state,
    state_dir_anchor,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    ConcernDismissal,
    DimensionScore,
    Issue,
    ScanMetadataModel,
    StateModel,
    StateStats,
    SubjectiveAssessment,
    SubjectiveIntegrity,
    WorkItem,
    empty_state,
    ensure_state_defaults,
    get_state_dir,
    get_state_file,
    json_default,
    migrate_state_keys,
    scan_inventory_available,
    scan_metadata,
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
    utc_now,
    validate_state_invariants,
    work_items_of,
)

__all__ = [
    "ConcernDismissal",
    "CURRENT_VERSION",
    "DimensionScore",
    "Issue",
    "ScanMetadataModel",
    "StateModel",
    "StateStats",
    "SubjectiveAssessment",
    "SubjectiveIntegrity",
    "WorkItem",
    "empty_state",
    "ensure_state_defaults",
    "get_state_dir",
    "get_state_file",
    "is_addressable_state_path",
    "json_default",
    "load_state",
    "migrate_state_keys",
    "mutate_state",
    "mutate_state_and_plan",
    "resolve_state_path",
    "save_state",
    "scan_inventory_available",
    "scan_metadata",
    "scan_metrics_available",
    "scan_reconstructed_issue_count",
    "scan_source",
    "state_dir_anchor",
    "utc_now",
    "validate_state_invariants",
    "work_items_of",
]
