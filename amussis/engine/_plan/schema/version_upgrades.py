"""Historical plan schema upgrades applied during load."""

from __future__ import annotations

from typing import Any

from amussis.engine._plan.schema.helpers import (
    _cleanup_synthesis_meta,
    _drop_legacy_plan_keys,
    _has_synthesis_artifacts,
    _migrate_action_steps_to_v8,
    _merge_epic_triage_meta,
)
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence, rename_key
from amussis.base.repair import RepairReport
from amussis.base.shell_quoting import quote_shell_arg
from amussis.engine.contracts.issues import utc_now

V7_SCHEMA_VERSION = 7
V8_SCHEMA_VERSION = 8


def migrate_deferred_to_skipped(plan: dict[str, Any]) -> None:
    """Migrate legacy deferred IDs into structured skip entries."""
    deferred: list[str] = plan["deferred"]
    skipped: dict[str, dict[str, Any]] = plan["skipped"]
    if not deferred:
        return

    now = utc_now()
    for issue_id in list(deferred):
        if issue_id in skipped:
            continue
        skipped[issue_id] = {
            "issue_id": issue_id,
            "kind": "temporary",
            "reason": None,
            "note": None,
            "attestation": None,
            "created_at": now,
            "review_after": None,
            "skipped_at_scan": 0,
        }
    deferred.clear()


def migrate_epics_to_clusters(plan: dict[str, Any]) -> None:
    """Migrate v3 top-level ``epics`` dict into ``clusters`` (v4 unification)."""
    epics = plan.pop("epics", None)
    if not isinstance(epics, dict) or not epics:
        return
    clusters = plan["clusters"]
    now = utc_now()
    for name, epic in epics.items():
        if not isinstance(epic, dict):
            continue
        if name in clusters:
            continue
        clusters[name] = {
            "name": name,
            "description": epic.get("thesis", ""),
            "issue_ids": coerce_sequence(epic.get("issue_ids")),
            "auto": True,
            "cluster_key": f"epic::{name}",
            "action": f"amussis plan focus {quote_shell_arg(name)}",
            "user_modified": False,
            "created_at": epic.get("created_at", now),
            "updated_at": epic.get("updated_at", now),
            "thesis": epic.get("thesis", ""),
            "direction": epic.get("direction", "simplify"),
            "root_cause": epic.get("root_cause", ""),
            "supersedes": epic.get("supersedes", []),
            "dismissed": epic.get("dismissed", []),
            "agent_safe": epic.get("agent_safe", False),
            "dependency_order": epic.get("dependency_order", 999),
            "action_steps": coerce_sequence(epic.get("action_steps")),
            "source_clusters": epic.get("source_clusters", []),
            "status": epic.get("status", "pending"),
            "triage_version": epic.get("triage_version", epic.get("synthesis_version", 0)),
        }


def _confirmed_triage_stage_names(plan: dict[str, Any]) -> set[str]:
    meta = coerce_mapping(plan.get("epic_triage_meta")) or coerce_mapping(
        plan.get("epic_synthesis_meta")
    )
    stages = coerce_mapping(meta.get("triage_stages")) or coerce_mapping(
        meta.get("synthesis_stages")
    )
    return set(stages.keys())


def _replace_pending_with_stages(
    order: list[str], plan: dict[str, Any], legacy_pending: str
) -> bool:
    from amussis.engine._plan.schema.constants import (
        TRIAGE_STAGE_IDS,
        TRIAGE_STAGE_NAMES,
    )

    if legacy_pending not in order:
        return False
    idx = order.index(legacy_pending)
    order.remove(legacy_pending)
    confirmed = _confirmed_triage_stage_names(plan)
    to_inject = [
        stage_id
        for stage_id, name in zip(TRIAGE_STAGE_IDS, TRIAGE_STAGE_NAMES, strict=True)
        if name not in confirmed and stage_id not in order
    ]
    for offset, stage_id in enumerate(to_inject):
        order.insert(idx + offset, stage_id)
    return True


def _insert_create_plan_step(order: list[str]) -> None:
    from amussis.engine._plan.schema.constants import WORKFLOW_CREATE_PLAN_ID

    if WORKFLOW_CREATE_PLAN_ID in order:
        return
    insert_at = 0
    for idx, issue_id in enumerate(order):
        if issue_id.startswith(("triage::", "synthesis::")):
            insert_at = idx + 1
    order.insert(insert_at, WORKFLOW_CREATE_PLAN_ID)


def migrate_v5_to_v6(plan: dict[str, Any]) -> None:
    """Migrate v5 -> v6 unified queue IDs and plan gate."""
    order: list[str] = coerce_sequence(plan.get("queue_order"))
    for legacy_pending in ("synthesis::pending", "triage::pending"):
        if _replace_pending_with_stages(order, plan, legacy_pending):
            break
    if plan.pop("pending_plan_gate", False):
        _insert_create_plan_step(order)
    else:
        plan.pop("pending_plan_gate", None)


def _rename_synthesis_queue_ids(order: list[str]) -> None:
    for index, issue_id in enumerate(order):
        if issue_id.startswith("synthesis::"):
            order[index] = "triage::" + issue_id[len("synthesis::"):]


def _rename_synthesis_skipped_entry(skipped: dict, old_key: str) -> None:
    new_key = "triage::" + old_key[len("synthesis::"):]
    entry = skipped.pop(old_key)
    if isinstance(entry, dict):
        entry["issue_id"] = new_key
    skipped[new_key] = entry


def _retag_synthesized_out(skipped: dict) -> None:
    for entry in skipped.values():
        if isinstance(entry, dict) and entry.get("kind") == "synthesized_out":
            entry["kind"] = "triaged_out"


def _rename_cluster_triage_versions(plan: dict[str, Any]) -> None:
    for cluster in coerce_mapping(plan.get("clusters")).values():
        if isinstance(cluster, dict):
            rename_key(cluster, "synthesis_version", "triage_version")


def migrate_synthesis_to_triage(
    plan: dict[str, Any], *, report: RepairReport | None = None
) -> None:
    """Migrate ``synthesis::*`` identifiers and metadata to ``triage::*``.

    The meta containers are two eras of the same record: a v5 payload stored
    it under ``epic_synthesis_meta``, a v6 payload under ``epic_triage_meta``,
    and both spellings carried the same triage baseline (``synthesized_ids``/
    ``synthesis_stages`` under the legacy names). Renaming the ids is a
    baseline-preserving rename; dropping them would silently re-run triage
    over already-dispositioned issues. When both containers are present the
    records are folded instead of one overwriting the other — see
    ``helpers._merge_epic_triage_meta`` for the merge rule.
    """
    order: list[str] = coerce_sequence(plan.get("queue_order"))
    _rename_synthesis_queue_ids(order)

    skipped: dict = coerce_mapping(plan.get("skipped"))
    for old_key in [key for key in skipped if key.startswith("synthesis::")]:
        _rename_synthesis_skipped_entry(skipped, old_key)

    _merge_epic_triage_meta(
        plan, plan.pop("epic_synthesis_meta", None), report=report
    )
    _retag_synthesized_out(skipped)
    _rename_cluster_triage_versions(plan)


_LEGACY_PLAN_KEYS = (
    "epics",
    "epic_synthesis_meta",
    "pending_plan_gate",
    "uncommitted_findings",
)


def _plan_schema_version(plan: dict[str, Any]) -> int:
    version = plan.get("version", 1)
    return version if isinstance(version, int) else 1


def _needs_legacy_upgrade(
    plan: dict[str, Any],
    original_version: int,
    *,
    queue_order: Any,
    skipped: Any,
    clusters: Any,
    meta: Any,
) -> bool:
    if original_version < V7_SCHEMA_VERSION or bool(plan.get("deferred")):
        return True
    if any(key in plan for key in _LEGACY_PLAN_KEYS):
        return True
    return _has_synthesis_artifacts(
        queue_order=queue_order,
        skipped=skipped,
        clusters=clusters,
        meta=meta,
    )


def _apply_legacy_upgrades(
    plan: dict[str, Any], *, report: RepairReport | None
) -> None:
    migrate_deferred_to_skipped(plan)
    migrate_epics_to_clusters(plan)
    migrate_v5_to_v6(plan)
    migrate_synthesis_to_triage(plan, report=report)
    ensure_container_types(plan, report=report)


def upgrade_plan_to_v7(
    plan: dict[str, Any], *, report: RepairReport | None = None
) -> bool:
    """Apply legacy migrations once and normalize onto v7-only keys."""
    changed = False
    original_version = _plan_schema_version(plan)
    ensure_container_types(plan, report=report)
    meta = plan.get("epic_triage_meta")
    queue_order = coerce_sequence(plan.get("queue_order"))
    skipped = coerce_mapping(plan.get("skipped"))
    clusters = coerce_mapping(plan.get("clusters"))
    if _needs_legacy_upgrade(
        plan,
        original_version,
        queue_order=queue_order,
        skipped=skipped,
        clusters=clusters,
        meta=meta,
    ):
        _apply_legacy_upgrades(plan, report=report)
        changed = True

    normalize_cluster_defaults(plan, report=report)
    changed = _drop_legacy_plan_keys(plan, _LEGACY_PLAN_KEYS) or changed
    if _cleanup_synthesis_meta(plan.get("epic_triage_meta")):
        changed = True
    if plan.get("version") != V7_SCHEMA_VERSION:
        plan["version"] = V7_SCHEMA_VERSION
        changed = True
    return changed


def upgrade_plan_to_v8(
    plan: dict[str, Any], *, report: RepairReport | None = None
) -> bool:
    """Apply v7 migrations then upgrade action steps to structured dicts."""
    changed = upgrade_plan_to_v7(plan, report=report)

    for cluster in coerce_mapping(plan.get("clusters")).values():
        if isinstance(cluster, dict) and _migrate_action_steps_to_v8(cluster):
            changed = True

    if plan.get("version") != V8_SCHEMA_VERSION:
        plan["version"] = V8_SCHEMA_VERSION
        changed = True
    return changed


__all__ = [
    "V7_SCHEMA_VERSION",
    "V8_SCHEMA_VERSION",
    "migrate_deferred_to_skipped",
    "migrate_epics_to_clusters",
    "migrate_synthesis_to_triage",
    "migrate_v5_to_v6",
    "upgrade_plan_to_v7",
    "upgrade_plan_to_v8",
]
