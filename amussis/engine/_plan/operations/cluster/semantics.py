"""Canonical semantic helpers for plan clusters.

Cluster behavior should be derived from explicit semantic metadata rather than
from command-string sniffing spread across queue assembly and rendering code.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

from amussis.base.registry import DETECTORS

ACTION_TYPE_AUTO_FIX = "auto_fix"
ACTION_TYPE_REFACTOR = "refactor"
ACTION_TYPE_MANUAL_FIX = "manual_fix"
ACTION_TYPE_REORGANIZE = "reorganize"
EXECUTION_STATUS_ACTIVE = "active"
EXECUTION_STATUS_REVIEW = "review"
EXECUTION_STATUS_DEFERRED = "deferred"
EXECUTION_STATUS_DONE = "done"
VALID_ACTION_TYPES = frozenset(
    {
        ACTION_TYPE_AUTO_FIX,
        ACTION_TYPE_REFACTOR,
        ACTION_TYPE_MANUAL_FIX,
        ACTION_TYPE_REORGANIZE,
    }
)

EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE = "ephemeral_autopromote"
EXECUTION_POLICY_PLANNED_ONLY = "planned_only"
VALID_EXECUTION_POLICIES = frozenset(
    {
        EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE,
        EXECUTION_POLICY_PLANNED_ONLY,
    }
)
VALID_EXECUTION_STATUSES = frozenset(
    {
        EXECUTION_STATUS_ACTIVE,
        EXECUTION_STATUS_REVIEW,
        EXECUTION_STATUS_DEFERRED,
        EXECUTION_STATUS_DONE,
    }
)


def _action_text(cluster: MutableMapping[str, Any] | dict[str, Any]) -> str:
    return str(cluster.get("action") or "").strip()


def _is_autofix_dry_run(action: str) -> bool:
    return action.startswith("amussis autofix ") and "--dry-run" in action


def _detector_action_type(action: str, detector: str) -> str | None:
    meta = DETECTORS.get(detector)
    if meta is None:
        return None
    if (
        meta.action_type == ACTION_TYPE_AUTO_FIX
        and action
        and not _is_autofix_dry_run(action)
    ):
        return ACTION_TYPE_REFACTOR
    if meta.action_type in VALID_ACTION_TYPES:
        return meta.action_type
    return None


def infer_cluster_action_type(
    cluster: MutableMapping[str, Any] | dict[str, Any],
    *,
    detector: str = "",
) -> str:
    """Return the canonical action type for a cluster."""
    explicit = str(cluster.get("action_type") or "").strip()
    if explicit in VALID_ACTION_TYPES:
        return explicit

    action = _action_text(cluster)
    if _is_autofix_dry_run(action):
        return ACTION_TYPE_AUTO_FIX
    if action == "amussis move":
        return ACTION_TYPE_REORGANIZE

    detector_type = _detector_action_type(action, detector)
    if detector_type is not None:
        return detector_type

    return ACTION_TYPE_MANUAL_FIX


def _detector_execution_policy(
    cluster: MutableMapping[str, Any] | dict[str, Any],
    detector: str,
) -> str | None:
    if not cluster.get("auto") or not detector:
        return None
    meta = DETECTORS.get(detector)
    if meta is None:
        return None
    if meta.auto_queue:
        return EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE
    return EXECUTION_POLICY_PLANNED_ONLY


def infer_cluster_execution_policy(
    cluster: MutableMapping[str, Any] | dict[str, Any],
    *,
    detector: str = "",
) -> str:
    """Return how a cluster is allowed to surface in the execution queue."""
    explicit = str(cluster.get("execution_policy") or "").strip()
    if explicit in VALID_EXECUTION_POLICIES:
        return explicit
    detector_policy = _detector_execution_policy(cluster, detector)
    if detector_policy is not None:
        return detector_policy
    if (
        cluster.get("auto")
        and infer_cluster_action_type(cluster, detector=detector) == ACTION_TYPE_AUTO_FIX
    ):
        return EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE
    return EXECUTION_POLICY_PLANNED_ONLY


def infer_cluster_execution_status(
    cluster: MutableMapping[str, Any] | dict[str, Any],
) -> str:
    """Return whether the cluster is active queue work or review backlog.

    Case-insensitive: a persisted ``"Done"``/``"DONE"`` is done —
    a case-sensitive miss would let focus and completion checks treat a
    completed cluster as live backlog.
    """
    explicit = str(cluster.get("execution_status") or "").strip().lower()
    if explicit in VALID_EXECUTION_STATUSES:
        return explicit
    return EXECUTION_STATUS_REVIEW


def _has_explicit_semantics(cluster: MutableMapping[str, Any]) -> bool:
    if str(cluster.get("action_type") or "").strip() in VALID_ACTION_TYPES:
        return True
    if str(cluster.get("execution_policy") or "").strip() in VALID_EXECUTION_POLICIES:
        return True
    return str(cluster.get("execution_status") or "").strip() in VALID_EXECUTION_STATUSES


def _should_skip_normalization(cluster: MutableMapping[str, Any], detector: str) -> bool:
    if _has_explicit_semantics(cluster):
        return False
    if not cluster.get("auto") or detector:
        return False
    action = _action_text(cluster)
    return not (_is_autofix_dry_run(action) or action == "amussis move")


def normalize_cluster_semantics(
    cluster: MutableMapping[str, Any],
    *,
    detector: str = "",
) -> bool:
    """Populate canonical semantic fields and report whether anything changed."""
    if _should_skip_normalization(cluster, detector):
        return False

    updates = (
        ("action_type", infer_cluster_action_type(cluster, detector=detector)),
        ("execution_policy", infer_cluster_execution_policy(cluster, detector=detector)),
        ("execution_status", infer_cluster_execution_status(cluster)),
    )
    changed = False
    for field, value in updates:
        if cluster.get(field) != value:
            cluster[field] = value
            changed = True
    return changed


def cluster_is_active(
    cluster: MutableMapping[str, Any] | dict[str, Any],
) -> bool:
    return infer_cluster_execution_status(cluster) == EXECUTION_STATUS_ACTIVE


def cluster_autofix_hint(
    cluster: MutableMapping[str, Any] | dict[str, Any],
    *,
    detector: str = "",
) -> str | None:
    """Return the autofix command to suggest for a cluster when semantically valid."""
    if infer_cluster_action_type(cluster, detector=detector) != ACTION_TYPE_AUTO_FIX:
        return None
    action = _action_text(cluster)
    return action or None


__all__ = [
    "ACTION_TYPE_AUTO_FIX",
    "ACTION_TYPE_MANUAL_FIX",
    "ACTION_TYPE_REFACTOR",
    "ACTION_TYPE_REORGANIZE",
    "EXECUTION_STATUS_ACTIVE",
    "EXECUTION_STATUS_DEFERRED",
    "EXECUTION_STATUS_DONE",
    "EXECUTION_STATUS_REVIEW",
    "EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE",
    "EXECUTION_POLICY_PLANNED_ONLY",
    "cluster_autofix_hint",
    "cluster_is_active",
    "infer_cluster_action_type",
    "infer_cluster_execution_status",
    "infer_cluster_execution_policy",
    "normalize_cluster_semantics",
]
