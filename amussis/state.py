"""Legacy ``amussis.state`` umbrella — frozen re-export surface.

New code imports the canonical doors directly: ``amussis.state_io`` (schema and
persistence), ``amussis.state_score_snapshot`` (the four-score snapshot),
``amussis.state_scoring`` (scoring reads) and ``amussis.state_ops`` (state
operations).  This module keeps the long-standing ``from amussis import state``
path working for the modules that still use it.

The surface is re-exported explicitly and may only shrink: additions to the
canonical doors never leak through this door, and names leave this list as
their last importer migrates to a canonical door.  The pinned surface is
enforced by ``tools/arch/test_state_umbrella_ratchet.py``.
"""

from __future__ import annotations

from amussis.state_io import (
    StateModel,
    empty_state,
    ensure_state_defaults,
    load_state,
    mutate_state,
    save_state,
    utc_now,
    validate_state_invariants,
)
from amussis.state_score_snapshot import (
    ScoreSnapshot,
    score_snapshot,
    suppression_metrics,
)
from amussis.state_ops import (
    MergeScanOptions,
    apply_issue_noise_budget,
    find_suspect_detectors,
    make_issue,
    match_issues,
    merge_scan,
    path_scoped_issues,
    remove_ignored_issues,
    resolve_issue_noise_budget,
    resolve_issue_noise_global_budget,
    resolve_issue_noise_settings,
    resolve_issue_ids,
    resolve_issues,
    upsert_issues,
)

__all__ = [
    "MergeScanOptions",
    "ScoreSnapshot",
    "StateModel",
    "apply_issue_noise_budget",
    "empty_state",
    "ensure_state_defaults",
    "find_suspect_detectors",
    "load_state",
    "make_issue",
    "match_issues",
    "merge_scan",
    "mutate_state",
    "path_scoped_issues",
    "remove_ignored_issues",
    "resolve_issue_noise_budget",
    "resolve_issue_noise_global_budget",
    "resolve_issue_noise_settings",
    "resolve_issue_ids",
    "resolve_issues",
    "save_state",
    "score_snapshot",
    "suppression_metrics",
    "upsert_issues",
    "utc_now",
    "validate_state_invariants",
]
