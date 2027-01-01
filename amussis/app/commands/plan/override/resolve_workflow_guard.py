"""Guard for resolving an active post-flight scan action."""

from __future__ import annotations

import argparse
import copy
from collections.abc import Callable

from amussis.app.commands.helpers.state import require_issue_inventory, state_path
from amussis.base.config import target_strict_for_state
from amussis.engine.state_api import current_state_version, load_state_preview
from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    PlanGateBlockedError,
)
from amussis.engine.plan_ops import (
    WORKFLOW_GATE_IDS,
    append_log_entry,
    collect_known_issue_ids,
    expand_synthetic_patterns,
    lifecycle_scan_count,
    postflight_scan_pending,
    reconcile_plan,
    resolvable_synthetic_ids,
    scan_gate_status,
)
from amussis.engine.plan_state import (
    PlanModel,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_RUN_SCAN_ID,
    plan_has_content,
)
from amussis.engine.plan_triage import has_open_review_issues
from amussis.engine.work_queue import queue_boundary_ready

from .resolve_helpers import preflight_real_patterns

_WORKFLOW_PLAN_JUST_RESOLVED_KEY = "workflow_plan_just_resolved"


def _run_scan_guard_message() -> str:
    return (
        f"Cannot resolve {WORKFLOW_RUN_SCAN_ID} — run `amussis scan` "
        "to complete the post-flight scan."
    )


def refuse_active_run_scan(plan: PlanModel, synthetic_ids: list[str]) -> None:
    """Refuse an active run-scan row instead of falsely completing its scan.

    The row is active only while ``postflight_scan_pending`` is true -- the
    same predicate ``build_run_scan_item`` serves it from. A stale completed
    row left in ``queue_order`` is ordinary bookkeeping and must resolve.
    """
    if WORKFLOW_RUN_SCAN_ID in synthetic_ids and postflight_scan_pending(plan):
        raise PlanGateBlockedError(_run_scan_guard_message())


def _scan_gate_status(
    args: argparse.Namespace, plan: PlanModel, *, state: dict | None = None
) -> tuple[bool, int, int] | None:
    if plan.get("scan_count_at_plan_start") is None:
        return None
    state_data = (
        state if isinstance(state, dict) else load_state_preview(state_path(args))
    )
    return scan_gate_status(plan, lifecycle_scan_count(state_data))


def _forced_scan_gate_bypass(
    args: argparse.Namespace,
    plan: PlanModel,
    synthetic_ids: list[str],
    *,
    force: bool,
    state: dict | None = None,
) -> tuple[list[str], int, int] | None:
    """Return the scan-gate override that force actually exercised, if any.

    This is deliberately pure: callers append the audit entry only after the
    request has passed every refusal check and is about to commit.
    """
    if not force:
        return None
    gated_ids = [sid for sid in synthetic_ids if sid in WORKFLOW_GATE_IDS]
    if not gated_ids:
        return None
    status = _scan_gate_status(args, plan, state=state)
    if status is None:
        return None
    scan_ran, scan_count_at_start, current_scan_count = status
    if scan_ran or plan.get("scan_gate_skipped", False):
        return None
    return gated_ids, scan_count_at_start, current_scan_count


def _record_forced_scan_gate_override(
    plan: PlanModel,
    bypass: tuple[list[str], int, int],
    *,
    note: str | None,
    append: Callable[..., None] = append_log_entry,
) -> None:
    gated_ids, scan_count_at_start, current_scan_count = bypass
    append(
        plan,
        "scan_gate_force_skip",
        issue_ids=gated_ids,
        actor="user",
        note=note,
        detail={
            "forced": True,
            "scan_count_at_start": scan_count_at_start,
            "current_scan_count": current_scan_count,
        },
    )


def plan_with_preview_fallback(
    args: argparse.Namespace, plan: PlanModel
) -> PlanModel:
    """Use the previewed state's embedded plan when the raw plan is empty."""
    if plan_has_content(plan):
        return plan
    state = load_state_preview(state_path(args))
    embedded = state.get("plan") if isinstance(state, dict) else None
    if isinstance(embedded, dict) and plan_has_content(embedded):
        return embedded
    return plan


def _post_synthetic_plan(plan: PlanModel, synthetic_ids: list[str]) -> PlanModel:
    """Return the in-memory plan shape real-half preflight must see."""
    simulated = copy.deepcopy(plan)
    ids = set(synthetic_ids)
    if not ids:
        return simulated
    queue = simulated.get("queue_order")
    if isinstance(queue, list):
        simulated["queue_order"] = [item for item in queue if item not in ids]
    skipped = simulated.get("skipped")
    if isinstance(skipped, dict):
        for issue_id in ids:
            skipped.pop(issue_id, None)
    promoted = simulated.get("promoted_ids")
    if isinstance(promoted, list):
        simulated["promoted_ids"] = [item for item in promoted if item not in ids]
    clusters = simulated.get("clusters")
    if isinstance(clusters, dict):
        for cluster in clusters.values():
            if isinstance(cluster, dict) and isinstance(cluster.get("issue_ids"), list):
                cluster["issue_ids"] = [
                    item for item in cluster["issue_ids"] if item not in ids
                ]
    active = simulated.get("active_cluster")
    if isinstance(active, str) and active:
        cluster = clusters.get(active) if isinstance(clusters, dict) else None
        issue_ids = cluster.get("issue_ids") if isinstance(cluster, dict) else None
        raw_queue = simulated.get("queue_order")
        queue_ids = set(raw_queue) if isinstance(raw_queue, list) else set()
        skipped_ids = set(skipped) if isinstance(skipped, dict) else set()
        if not isinstance(issue_ids, list) or not any(
            issue_id in queue_ids and issue_id not in skipped_ids
            for issue_id in issue_ids
        ):
            simulated["active_cluster"] = None
    return simulated


def _reconcile_plan_in_memory(
    args: argparse.Namespace,
    plan: PlanModel,
    state_data: dict,
    synthetic_ids: list[str],
) -> bool:
    known_ids, unreadable_sibling = collect_known_issue_ids(
        state_path(args), state_data
    )
    if not queue_boundary_ready(
        state_data,
        plan,
        other_state_ids=known_ids,
        has_unreadable_sibling=unreadable_sibling,
    ):
        return False
    if WORKFLOW_CREATE_PLAN_ID in synthetic_ids and has_open_review_issues(
        state=state_data, plan=plan
    ):
        plan.setdefault("refresh_state", {})[_WORKFLOW_PLAN_JUST_RESOLVED_KEY] = True
    reconcile_plan(
        plan,
        state_data,
        target_strict=target_strict_for_state(
            state_data,
            config=getattr(getattr(args, "runtime", None), "config", None),
        ),
    )
    return True


def _simulate_queue_drain_reconcile(
    args: argparse.Namespace,
    plan: PlanModel,
    state: dict,
    synthetic_ids: list[str],
) -> None:
    """Mirror ``_reconcile_if_queue_drained`` in memory for mixed preflight."""
    _reconcile_plan_in_memory(args, plan, copy.deepcopy(state), synthetic_ids)


def _refuse_forward_incompatible_preview(
    args: argparse.Namespace, plan: PlanModel, state: dict
) -> None:
    """Refuse a read-only preview marked by a newer state or plan.

    The write door refuses the same marker, but only after the workflow has
    acquired the shared lock. Checking the preview here keeps ordinary
    refusals from touching the lock sidecar at all.
    """
    plan_marker = (
        plan.get("_forward_incompatible") if isinstance(plan, dict) else None
    )
    embedded = state.get("plan")
    embedded_marker = (
        embedded.get("_forward_incompatible")
        if isinstance(embedded, dict)
        else None
    )
    state_marker = state.get("_forward_incompatible")
    if not (state_marker or plan_marker or embedded_marker):
        return
    state_file = state_path(args)
    declared = state.get("version")
    current = current_state_version()
    if (
        isinstance(declared, int)
        and not isinstance(declared, bool)
        and declared > current
    ):
        reason = (
            f"it declares version {declared}, newer than supported {current}, "
            "and was loaded read-only"
        )
        remedy = "Upgrade the tool, or delete the state file to start fresh."
    elif plan_marker or embedded_marker:
        plan_declared = plan_marker or embedded_marker
        reason = (
            "its embedded plan was written by a newer amussis version "
            f"(declared version {plan_declared}) and was loaded read-only"
        )
        remedy = (
            "Upgrade the tool, or remove the newer plan source "
            "(legacy plan.json or embedded plan) to start fresh."
        )
    else:
        reason = "it was written by a newer amussis version and was loaded read-only"
        remedy = "Upgrade the tool, or delete the state file to start fresh."
    raise ForwardIncompatibleWriteRefused(
        f"Refusing to overwrite {state_file}: {reason}. {remedy}",
        details={
            "state_file": str(state_file),
            "declared_version": (
                declared
                if isinstance(declared, int) and not isinstance(declared, bool)
                else None
            ),
        },
    )


def prepare_resolution_targets(
    args: argparse.Namespace,
    plan: PlanModel,
    synthetic_ids: list[str],
    real_patterns: list[str],
    *,
    state: dict | None,
    note: str | None = None,
    real_args: argparse.Namespace | None = None,
) -> list[str]:
    """Validate and expand synthetic targets before finalizing either half.

    Synthetic-only batches refuse an active run-scan row before expansion.
    Mixed batches validate synthetic patterns first, then preflight the real
    half before refusing an active run-scan row, so a real-half refusal always
    wins without hiding an unknown synthetic id.
    """
    if not isinstance(state, dict):
        state = load_state_preview(state_path(args))
    _refuse_forward_incompatible_preview(args, plan, state)
    resolvable = set(resolvable_synthetic_ids(plan))
    if not real_patterns:
        refuse_active_run_scan(plan, synthetic_ids)
    if postflight_scan_pending(plan):
        resolvable.add(WORKFLOW_RUN_SCAN_ID)
    expanded = expand_synthetic_patterns(synthetic_ids, resolvable)
    if real_patterns:
        require_issue_inventory(state)
        simulated_plan = _post_synthetic_plan(plan, expanded)
        _simulate_queue_drain_reconcile(args, simulated_plan, state, expanded)
        preflight_real_patterns(
            simulated_plan,
            real_patterns,
            state=state,
            real_args=real_args,
            fallback_args=args,
            note=note,
        )
    refuse_active_run_scan(plan, expanded)
    return expanded


__all__ = [
    "plan_with_preview_fallback",
    "prepare_resolution_targets",
    "refuse_active_run_scan",
]
