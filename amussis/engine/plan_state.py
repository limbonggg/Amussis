"""Focused public plan API for persisted plan state and contracts."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.operations.cluster.semantics import ACTION_TYPE_AUTO_FIX
from amussis.engine._plan.schema.constants import is_triage_id
from amussis.engine._plan.schema.constants import (
    STRATEGY_PREFIX,
    SUBJECTIVE_PREFIX,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_IMPORT_SCORES_ID,
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    is_synthetic_id,
    normalize_queue_workflow_and_triage_prefix,
)
from amussis.engine._plan.operations.commit_tracking import (
    add_uncommitted_issues,
    commit_tracking_summary,
    filter_issue_ids_by_pattern,
    find_commit_for_issue,
    generate_pr_body,
    get_uncommitted_issues,
    purge_uncommitted_ids,
    record_commit,
    suggest_commit_message,
)
from amussis.engine._plan.policy.project import (
    PolicyLoadResult,
    add_rule,
    load_policy,
    load_policy_result,
    remove_rule,
    format_policy_block,
    save_policy,
)
from amussis.engine.contracts.plan_types import (
    ActionStep,
    EpicTriageMeta,
    EPIC_PREFIX,
    PLAN_VERSION,
    VALID_EPIC_DIRECTIONS,
    Cluster,
    CommitRecord,
    ExecutionLogEntry,
    ItemOverride,
    PlanModel,
    SkipEntry,
    SupersededEntry,
)
from amussis.engine._plan.schema import (
    empty_plan,
    ensure_plan_defaults,
    executable_objective_ids,
    is_judgment_detector,
    live_planned_queue_ids,
    triage_clusters,
    validate_plan,
    VALID_SKIP_KINDS,
)
from amussis.engine._plan.schema.ref_rewrite import rewrite_plan_refs

if TYPE_CHECKING:
    from amussis.engine._plan.operations.cluster.semantics import EXECUTION_STATUS_DONE
    from amussis.engine._plan.persistence import (
        PLAN_FILE,
        PlanLoadStatus,
        get_plan_file,
        has_living_plan,
        load_plan,
        mutate_plan,
        plan_lock,
        plan_path_for_state,
        resolve_plan_load_status,
        save_plan,
    )
    from amussis.engine._plan.persistence.document import (
        _declared_plan_version as declared_plan_version,
    )
    from amussis.engine._plan.policy.execution_constraints import format_constraints
    from amussis.engine._plan.policy.stale import triage_review_issue_snapshot_hash

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "PLAN_FILE": ("amussis.engine._plan.persistence", "PLAN_FILE"),
    "PlanLoadStatus": ("amussis.engine._plan.persistence", "PlanLoadStatus"),
    "declared_plan_version": (
        "amussis.engine._plan.persistence.document",
        "_declared_plan_version",
    ),
    "_plan_with_salvaged_protection": (
        "amussis.engine._plan.persistence.document",
        "_plan_with_salvaged_protection",
    ),
    "get_plan_file": ("amussis.engine._plan.persistence", "get_plan_file"),
    "has_living_plan": ("amussis.engine._plan.persistence", "has_living_plan"),
    "load_plan": ("amussis.engine._plan.persistence", "load_plan"),
    "mutate_plan": ("amussis.engine._plan.persistence", "mutate_plan"),
    "plan_lock": ("amussis.engine._plan.persistence", "plan_lock"),
    "plan_path_for_state": (
        "amussis.engine._plan.persistence",
        "plan_path_for_state",
    ),
    "resolve_plan_load_status": (
        "amussis.engine._plan.persistence",
        "resolve_plan_load_status",
    ),
    "save_plan": ("amussis.engine._plan.persistence", "save_plan"),
    "EXECUTION_STATUS_DONE": (
        "amussis.engine._plan.operations.cluster.semantics",
        "EXECUTION_STATUS_DONE",
    ),
    "format_constraints": (
        "amussis.engine._plan.policy.execution_constraints",
        "format_constraints",
    ),
    "triage_review_issue_snapshot_hash": (
        "amussis.engine._plan.policy.stale",
        "triage_review_issue_snapshot_hash",
    ),
}


def __getattr__(name: str) -> object:
    """Lazily re-export persistence/policy/cluster names that must not load eagerly (PEP 562).

    ``policy.stale`` reaches ``_work_queue`` modules that reach back into the
    plan packages, so an eager re-export here can close a loop while this
    facade is only partially initialized.  The lookup deliberately does NOT
    cache: monkeypatch seams target the engine module that owns the function,
    and a cached re-export would freeze the pre-patch object.  Same pattern as
    ``plan_ops``/``plan_triage``.
    """
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    return getattr(import_module(module_name), attr)


_PLAN_CONTENT_KEYS = (
    "queue_order",
    "overrides",
    "clusters",
    "skipped",
    "superseded",
    "commit_log",
    "uncommitted_issues",
    "epic_triage_meta",
    "execution_log",
    "deferred",
    "active_cluster",
    "promoted_ids",
    "plan_start_scores",
    "refresh_state",
    "commit_tracking_branch",
    "uncommitted_findings",
)


def plan_has_content(plan: object) -> bool:
    """True when a plan payload carries user or lifecycle state."""
    return isinstance(plan, dict) and any(plan.get(key) for key in _PLAN_CONTENT_KEYS)


__all__ = [
    "ACTION_TYPE_AUTO_FIX",
    "ActionStep",
    "Cluster",
    "CommitRecord",
    "EPIC_PREFIX",
    "EpicTriageMeta",
    "ExecutionLogEntry",
    "ItemOverride",
    "PLAN_FILE",
    "PLAN_VERSION",
    "PlanLoadStatus",
    "PolicyLoadResult",
    "PlanModel",
    "SkipEntry",
    "SUBJECTIVE_PREFIX",
    "STRATEGY_PREFIX",
    "SupersededEntry",
    "VALID_EPIC_DIRECTIONS",
    "VALID_SKIP_KINDS",
    "EXECUTION_STATUS_DONE",
    "WORKFLOW_COMMUNICATE_SCORE_ID",
    "WORKFLOW_CREATE_PLAN_ID",
    "WORKFLOW_DEFERRED_DISPOSITION_ID",
    "WORKFLOW_IMPORT_SCORES_ID",
    "WORKFLOW_RUN_SCAN_ID",
    "WORKFLOW_SCORE_CHECKPOINT_ID",
    "add_rule",
    "add_uncommitted_issues",
    "cluster_issue_ids",
    "commit_tracking_summary",
    "declared_plan_version",
    "empty_plan",
    "ensure_plan_defaults",
    "executable_objective_ids",
    "filter_issue_ids_by_pattern",
    "find_commit_for_issue",
    "generate_pr_body",
    "get_plan_file",
    "get_uncommitted_issues",
    "has_living_plan",
    "is_judgment_detector",
    "is_synthetic_id",
    "is_triage_id",
    "load_plan",
    "load_policy",
    "load_policy_result",
    "live_planned_queue_ids",
    "mutate_plan",
    "normalize_queue_workflow_and_triage_prefix",
    "plan_has_content",
    "plan_lock",
    "plan_path_for_state",
    "purge_uncommitted_ids",
    "record_commit",
    "remove_rule",
    "format_constraints",
    "format_policy_block",
    "resolve_plan_load_status",
    "save_plan",
    "save_policy",
    "suggest_commit_message",
    "triage_clusters",
    "triage_review_issue_snapshot_hash",
    "validate_plan",
    "rewrite_plan_refs",
]
