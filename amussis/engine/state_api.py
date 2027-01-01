"""Engine-internal facade for state/scoring access (L4 public door).

The ROOT-level ``state_io``/``state_ops`` shims are the operator-facing
compatibility surface and their edges are budgeted per source layer —
engine modules consuming them inflate the L4 root-edge budget. This
module is the sanctioned engine-local door for the state and scoring
symbols packages legitimately share across `_`-private package
boundaries inside L4 (and for L5 intelligence consumers with no root
edge to spend). It is registered as a facade for both rules in
``tools/arch/facade_lint.py``; importing ``amussis.engine._state`` or
``amussis.engine._scoring`` internals directly from outside those
packages remains a ratcheted bypass.

Port layout (umbrella over narrow ports, not a god module):

- ``engine.contracts.state_types`` — the persisted document shapes
  (``StateModel``, ``ScanDiff``, and the nested score/review records).
  Pure typing leaf at L1; most consumers should import it directly.
- ``engine.contracts.state_reads`` — the shared read helpers
  (``work_items_of``, ``scan_source`` and friends). Also L1.
- ``engine.contracts.issues`` — work-item taxonomy and semantics.
- ``engine.contracts.state_types_review`` — review/assessment records.
- ``engine._state.schema_scores`` — score snapshot reads, re-exported
  here because the snapshot door (`state_score_snapshot`) stays the
  operator-facing surface for them.
- Behavior access that must cross `_`-private boundaries without a
  root edge stays behind this door as imported below: filtering scope
  helpers, merge/coerce operations, and the scoring policy/results
  symbols intelligence consumes.

This umbrella intentionally stays small for *types*: the typed
document and read ports above are the primary doors. Extend this
module only for symbols that must cross `_`-private boundaries inside
L4 without a root edge, never as a second god surface.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.registry import DETECTORS
from amussis.engine._state.filtering import (
    merge_group_adjacency,
    merge_group_representative,
    path_scoped_issues,
)
from amussis.engine.contracts.issues import (
    SYNTHETIC_TASK_ORIGIN,
    Issue,
    is_assessment_request,
    is_review_work_item,
    is_scoring_excluded_detector,
    normalized_work_item_origin,
    utc_now,
)
from amussis.engine.contracts.state_reads import (
    scan_metrics_available,
    work_items_of,
)
from amussis.engine.contracts.state_types import (
    ScanDiff,
    StateModel,
)
from amussis.engine._state.id_migration_security import (
    reconcile_security_ids,
    security_id_rename_map,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.resolution import (
    FORBIDDEN_CALLER_EVIDENCE_FIELDS,
    coerce_assessment_score,
    normalize_operator_verdict,
    normalize_resolution_status,
    normalize_verdict_reason,
)
from amussis.engine._state.versioning import coerce_declared_version
from amussis.engine.potential_api import incomplete_scope_qualification
from amussis.engine._state.schema_scores import (
    ScoreSnapshot,
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
    json_default,
)
from amussis.engine.contracts.state_types_review import AssessmentImportAuditEntry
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
from amussis.engine._scoring.detection import merge_potentials, potential_value
from amussis.engine._scoring.potential_records import build_score_evidence


_BLOCKING_TIER = 4
_SECURITY_DETECTOR = "security"


def _is_open_blocker(issue: Issue) -> bool:
    """Whether *issue* is an open finding the stop gate must warn about."""
    if issue.get("status") != "open" or issue.get("suppressed"):
        return False
    if is_assessment_request(issue) or (
        normalized_work_item_origin(issue) == SYNTHETIC_TASK_ORIGIN
    ):
        return False
    detector = issue.get("detector")
    if is_scoring_excluded_detector(detector):
        return False
    return issue.get("tier") == _BLOCKING_TIER or detector == _SECURITY_DETECTOR


def blocking_open_ids(issues: Mapping[str, Issue]) -> set[str]:
    """Return IDs of open, unsuppressed findings that must block a stop.

    Tier-4 and security findings block unless they are assessment requests,
    synthetic task items, or detectors whose zero scoring weight makes them
    unable to lower the target score. The stop gate and status surfaces
    share this blocker predicate; the execution queue uses
    :func:`executable_blocker_ids`, which excludes auto-queue detectors.
    """
    return {
        issue_id for issue_id, issue in issues.items() if _is_open_blocker(issue)
    }


def executable_blocker_ids(issues: Mapping[str, Issue]) -> set[str]:
    """Blocker IDs the execution queue must serve even when they are unqueued.

    Same inventory as :func:`blocking_open_ids` minus auto-queue detectors:
    a detector with ``auto_queue`` (e.g. ``satd``, tier 4) owns its own
    queue membership, so the stop gate may warn about it while ``next``
    stays queue-driven. A queued auto-queue item is still served normally.
    """
    return {
        issue_id
        for issue_id, issue in issues.items()
        if _is_open_blocker(issue)
        and not (
            (meta := DETECTORS.get(str(issue.get("detector")))) is not None
            and meta.auto_queue
        )
    }


def _is_incomplete_record(value: object) -> bool:
    """Whether *value* is a readable two-slot potential that is not complete."""
    return (
        isinstance(value, Mapping)
        and "value" in value
        and value.get("complete") is not True
        and coerce_number(value.get("value")) is not None
    )


def _incomplete_record_dimensions(potentials: Mapping[str, object]) -> set[str]:
    """Dimensions named by incomplete potential records, nested or flat.

    Only detectors the scoring policy maps to a dimension count: a
    scoring-excluded pseudo-detector or an unknown detector has no
    dimension row to qualify. Legacy plain ints are not records and
    never count here, matching the dimension marking in scoring.
    """
    dims: set[str] = set()
    for key, value in coerce_mapping(potentials).items():
        entries = (
            value.items()
            if isinstance(value, Mapping) and "value" not in value
            else [(key, value)]
        )
        for detector, index in entries:
            if not _is_incomplete_record(index):
                continue
            dimension = detector_policy(str(detector)).dimension
            if dimension:
                dims.add(dimension)
    return dims


def partial_scope_dimensions(state: Mapping[str, Any]) -> set[str]:
    """Dimensions whose basis includes incomplete potential records."""
    dims = {
        str(name)
        for name, data in coerce_mapping(state.get("dimension_scores")).items()
        if isinstance(data, dict) and data.get("partial_scope")
    }
    dims |= _incomplete_record_dimensions(coerce_mapping(state.get("potentials")))
    return dims


def partial_scope_qualification(state: Mapping[str, Any]) -> str | None:
    """Mixed-state scope note: dimensions fed by incomplete potentials.

    Names every dimension marked ``partial_scope`` in the persisted
    rows plus every dimension an incomplete potential record feeds --
    including a dimension whose only detector abstained clean, which
    leaves no row to mark but still means the headline rests on a
    measurement that never covered it. ``None`` when no dimension
    carries an incomplete basis. The incomplete-*only* naming (scoped
    scan paths) stays with ``state_score_snapshot``; callers that need
    the whole-document note compose the two.
    """
    dims = partial_scope_dimensions(state)
    if not dims:
        return None
    return ", ".join(sorted(dims)) + " measured on incomplete potentials"


def whole_document_scope_qualification(state: Mapping[str, Any]) -> str | None:
    """Whole-document scope note: incomplete-only or mixed partial scope."""
    return incomplete_scope_qualification(
        coerce_mapping(state.get("potentials"))
    ) or partial_scope_qualification(state)


def get_state_file() -> Path:
    """Return the active default state file through the state package."""
    from amussis.engine._state.schema import get_state_file as fn

    return fn()


def empty_state() -> dict[str, Any]:
    """Return a fresh empty state document through the state package."""
    from amussis.engine._state.schema import empty_state as fn

    return fn()


def load_state(path: Path | None = None) -> dict[str, Any]:
    """Load state through the state package."""
    from amussis.engine._state.persistence import load_state as fn

    return fn(path)


def load_state_raw(path: Path) -> dict[str, Any]:
    """Read the active store's raw document (SQLite when active, else JSON).

    No normalization or recovery: a caller that must adopt exactly what the
    ordinary load would read -- for instance a rollback handing the document
    back to an enclosing write -- gets the authoritative store, never the
    best-effort JSON mirror.
    """
    from amussis.engine._state import persistence_io

    return persistence_io._load_state_raw(path, persistence_io.load_state_json)


def load_state_read_only(path: Path | None = None) -> StateModel:
    """Load state for inspection without writing, through the state package."""
    from amussis.engine._state.persistence_read_only import load_state_read_only as fn

    return fn(path)


def load_state_preview(path: Path | None = None) -> StateModel:
    """Preview recovery and consolidation in memory without writing."""
    from amussis.engine._state.persistence_read_only import load_state_preview as fn

    return fn(path)


def load_state_preview_for_mutation(path: Path) -> StateModel:
    """Preview exactly what the locked state door loads for a mutation."""
    from amussis.engine._state.persistence_read_only import (
        load_state_preview_for_mutation as fn,
    )

    return fn(path)


def state_document_exists(state_path: Path) -> bool:
    """True when *state_path* or its active SQLite companion exists.

    The JSON document is only a mirror under the SQLite backend, so a caller
    deciding whether there is state to load must ask this, never
    ``state_path.exists()``.
    """
    from amussis.engine._state.persistence_io import _state_exists as fn

    return fn(state_path)


def state_sqlite_database_present(state_path: Path) -> bool:
    """True when the active SQLite database file actually exists."""
    from amussis.engine._state.persistence_io import (
        _active_sqlite_db_path,
        _path_present,
    )

    db_path = _active_sqlite_db_path(state_path)
    return db_path is not None and _path_present(db_path)


def state_backend_is_sqlite(state_path: Path) -> bool:
    """True when *state_path* resolves to an active SQLite state store."""
    from amussis.engine._state.persistence_io import _use_sqlite_for as fn

    return fn(state_path)


def save_state(state: dict[str, Any], path: Path | None = None, **kwargs: Any) -> None:
    """Save state through the state package."""
    from amussis.engine._state.persistence import save_state as fn

    fn(state, path, **kwargs)


def mutate_state(fn: Any, path: Path | None = None, **kwargs: Any) -> Any:
    """Run a state mutation through the state package."""
    from amussis.engine._state.persistence import mutate_state as inner

    return inner(fn, path, **kwargs)


def v4_rename_for(state_path: Path) -> Any:
    """Return the pre-v4 rename callable for *state_path*."""
    from amussis.engine._state.rename_map import v4_rename_for as fn

    return fn(state_path)


def state_lock_held(lock_path: Path) -> bool:
    """True when *lock_path* is already held by this context."""
    from amussis.engine._state.state_consolidation import _HELD_LOCKS, _lock_key

    return _lock_key(lock_path) in _HELD_LOCKS.get()


def state_file_lock(lock_path: Path, *, timeout: float) -> Any:
    """Return the state package's exclusive lock context manager."""
    from amussis.engine._state.persistence import _file_lock as fn

    return fn(lock_path, timeout=timeout)


def pending_rotation_mark() -> int:
    """Return the current sibling-rotation queue mark."""
    from amussis.engine._state.state_consolidation import pending_rotation_mark as fn

    return fn()


def drain_pending_rotations(mark: int) -> None:
    """Drain sibling rotations queued since *mark*."""
    from amussis.engine._state.state_consolidation import drain_pending_rotations as fn

    fn(mark)


def legacy_plan_source(state_path: Path, *, include_archive: bool = True) -> Path:
    """Return the legacy plan source for *state_path*."""
    from amussis.engine._state.plan_fold import _legacy_plan_source as fn

    return fn(state_path, include_archive=include_archive)


def current_state_version() -> int:
    """Return the supported state schema version."""
    from amussis.engine._state.schema import CURRENT_VERSION

    return CURRENT_VERSION


def forward_incompatible_refusal(
    state: dict[str, Any], state_path: Path
) -> tuple[str, dict[str, Any]]:
    """Build the refusal message and details for a read-only state document."""
    from amussis.engine._state.plan_fold import forward_incompatible_refusal as fn

    return fn(state, state_path)


def has_sibling_state_files(state_path: Path) -> bool:
    """True when *state_path* has per-language siblings to consolidate."""
    from amussis.engine._state.persistence_paths import sibling_state_files

    return bool(sibling_state_files(state_path))


__all__ = [
    "AssessmentImportAuditEntry",
    "FORBIDDEN_CALLER_EVIDENCE_FIELDS",
    "HOLISTIC_POTENTIAL",
    "Issue",
    "MergeScanOptions",
    "SUBJECTIVE_TARGET_MATCH_TOLERANCE",
    "ScanDiff",
    "ScoreSnapshot",
    "StateModel",
    "blocking_open_ids",
    "build_score_evidence",
    "coerce_assessment_score",
    "coerce_declared_version",
    "compute_health_score",
    "compute_score_impact",
    "detector_policy",
    "drain_pending_rotations",
    "forward_incompatible_refusal",
    "current_state_version",
    "empty_state",
    "executable_blocker_ids",
    "get_state_file",
    "has_sibling_state_files",
    "legacy_plan_source",
    "load_state",
    "load_state_raw",
    "load_state_preview",
    "load_state_preview_for_mutation",
    "load_state_read_only",
    "mutate_state",
    "pending_rotation_mark",
    "reconcile_security_ids",
    "save_state",
    "security_id_rename_map",
    "state_backend_is_sqlite",
    "state_document_exists",
    "state_file_lock",
    "state_lock_held",
    "state_sqlite_database_present",
    "v4_rename_for",
    "get_dimension_for_detector",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "is_assessment_request",
    "is_review_work_item",
    "json_default",
    "matches_target_score",
    "merge_group_adjacency",
    "merge_group_representative",
    "merge_potentials",
    "merge_scan",
    "normalize_operator_verdict",
    "normalize_resolution_status",
    "normalize_verdict_reason",
    "partial_scope_dimensions",
    "partial_scope_qualification",
    "path_scoped_issues",
    "potential_value",
    "scan_metrics_available",
    "utc_now",
    "whole_document_scope_qualification",
    "work_items_of",
]
