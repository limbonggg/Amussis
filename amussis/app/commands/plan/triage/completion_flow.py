"""Completion helpers for finishing triage planning."""

from __future__ import annotations

import argparse
import logging
from typing import Any

from amussis.base.config import target_strict_for_state
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.plan_state import (
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    is_synthetic_id,
)
from amussis.engine.plan_ops import lifecycle_scan_count
from amussis.engine.contracts.state_reads import last_scan_for_lang
from amussis.engine.plan_ops import remove_queue_entries
from amussis.engine.plan_state import triage_review_issue_snapshot_hash
from amussis.engine.plan_ops import (
    current_lifecycle_phase,
    has_live_triaged_execution_board,
    mark_postflight_scan_completed,
)
from amussis.engine.plan_ops import reconcile_plan
from amussis.state_ops import (
    append_progression_event,
    build_triage_complete_event,
)
from amussis.engine.plan_ops import purge_ids
from amussis.engine.plan_state import Cluster, PlanModel
from amussis.engine.plan_triage import TRIAGE_IDS
from amussis.state_io import StateModel, utc_now

from amussis.engine.plan_triage import ensure_triage_meta
from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine.plan_triage import (
    clear_active_triage_issue_tracking,
    coverage_open_ids,
    triage_coverage,
)
from .services import TriageServices, default_triage_services
from amussis.base.coercions import coerce_mapping

_logger = logging.getLogger(__name__)


def _normalize_summary_text(text: str | None) -> str:
    return " ".join(str(text or "").split()).strip()


def _truncate_summary_text(text: str, limit: int = 360) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _effective_completion_strategy_summary(
    *,
    completion_mode: str,
    strategy: str,
    existing_strategy: str,
    completion_note: str,
) -> str:
    if strategy.lower() != "same":
        return strategy
    if completion_mode == "confirm_existing":
        summary = (
            "Reused the existing enriched cluster plan after re-review instead "
            "of materializing a new reflect blueprint."
        )
        if completion_note:
            summary += f" Reason: {completion_note}"
        elif existing_strategy:
            summary += " Prior execution sequencing remains in force."
        return _truncate_summary_text(summary)
    return existing_strategy


def _sync_completion_meta(
    *,
    plan: PlanModel,
    state: StateModel,
    strategy: str,
    completion_mode: str,
    completion_note: str,
    coverage_ids: set[str],
) -> tuple[dict[str, Any], str]:
    meta = ensure_triage_meta(plan)
    if last_scan_for_lang(state):
        meta["issue_snapshot_hash"] = triage_review_issue_snapshot_hash(plan, state)
    elif not meta.get("issue_snapshot_hash"):
        meta.pop("issue_snapshot_hash", None)

    normalized_strategy = _normalize_summary_text(strategy)
    existing_strategy = _normalize_summary_text(meta.get("strategy_summary", ""))
    normalized_note = _normalize_summary_text(completion_note)
    effective_strategy_summary = _effective_completion_strategy_summary(
        completion_mode=completion_mode,
        strategy=normalized_strategy,
        existing_strategy=existing_strategy,
        completion_note=normalized_note,
    )
    meta["triaged_ids"] = sorted(coverage_ids)
    if effective_strategy_summary:
        meta["strategy_summary"] = effective_strategy_summary
    meta["trigger"] = (
        "confirm_existing" if completion_mode == "confirm_existing" else "manual_triage"
    )
    meta["last_completion_mode"] = completion_mode
    if normalized_note:
        meta["last_completion_note"] = normalized_note
    else:
        meta.pop("last_completion_note", None)
    meta["last_completed_at"] = utc_now()
    return meta, effective_strategy_summary


def _archive_and_clear_triage_stages(
    meta: dict[str, Any],
    *,
    effective_strategy_summary: str,
    existing_strategy: str,
    completion_mode: str,
    completion_note: str,
) -> None:
    stages = coerce_mapping(meta.get("triage_stages"))
    normalized_note = _normalize_summary_text(completion_note)
    if stages:
        last_triage = {
            "completed_at": utc_now(),
            "stages": {key: dict(coerce_mapping(value)) for key, value in stages.items()},
            "strategy": effective_strategy_summary,
            "completion_mode": completion_mode,
        }
        if completion_mode == "confirm_existing":
            last_triage["reused_existing_plan"] = True
            if normalized_note:
                last_triage["completion_note"] = normalized_note
            if existing_strategy and existing_strategy != effective_strategy_summary:
                last_triage["previous_strategy_summary"] = existing_strategy
        meta["last_triage"] = last_triage
    meta["triage_stages"] = {}
    meta.pop("triage_recommended", None)
    meta.pop("stage_refresh_required", None)
    meta.pop("stage_snapshot_hash", None)
    clear_active_triage_issue_tracking(meta)


def _print_completion_summary(
    *,
    clusters: dict[str, Cluster],
    organized: int,
    total: int,
    completion_mode: str,
    effective_strategy_summary: str,
) -> None:
    cluster_count = len(
        [cluster for cluster in clusters.values() if cluster_issue_ids(cluster)]
    )
    print(
        colorize(
            f"  Triage complete: {organized}/{total} issues dispositioned across {cluster_count} cluster(s).",
            "green",
        )
    )
    if completion_mode == "confirm_existing":
        print(
            colorize(
                "  Completion mode: reused the current enriched cluster plan; "
                "did not materialize a new reflect blueprint.",
                "cyan",
            )
        )
    if effective_strategy_summary:
        print(colorize(f"  Strategy: {safe_display(effective_strategy_summary, limit=0)}", "cyan"))
    print(colorize("  Run `amussis next` to start implementation.", "green"))


def _restore_postflight_scan_completion_for_current_scan(
    *,
    plan: PlanModel,
    state: StateModel,
) -> None:
    """Keep triage completion on the current scan boundary.

    Organize/enrich can legitimately use plan skip commands on live review IDs.
    Those commands clear the postflight-scan marker because they mutate queue
    coverage for real issues. Triage completion is still operating on the same
    scan snapshot, so leaving the marker cleared incorrectly bounces `next`
    back to `workflow::run-scan` instead of the freshly triaged review work.
    """
    if not last_scan_for_lang(state):
        return
    mark_postflight_scan_completed(plan, scan_count=lifecycle_scan_count(state))


def _remove_synthetic_queue_entries(plan: PlanModel) -> None:
    remove_queue_entries(
        plan,
        [
            issue_id
            for issue_id in plan["queue_order"]
            if isinstance(issue_id, str) and is_synthetic_id(issue_id)
        ],
    )


def _reconcile_if_live_board(
    plan: PlanModel,
    state: StateModel,
    runtime: Any,
) -> None:
    if not has_live_triaged_execution_board(plan, state):
        return
    reconcile_plan(
        plan,
        state,
        target_strict=target_strict_for_state(
            state, config=getattr(runtime, "config", None)
        ),
    )


def _append_triage_complete_event(
    *,
    plan: PlanModel,
    state: StateModel,
    completion_mode: str,
    effective_strategy_summary: str,
    organized: int,
    total: int,
    clusters: dict[str, Cluster],
    phase_before: str | None,
) -> None:
    try:
        append_progression_event(
            build_triage_complete_event(
                plan,
                state,
                completion_mode=completion_mode,
                strategy_summary=effective_strategy_summary,
                organized=organized,
                total=total,
                clusters=clusters,
                phase_before=phase_before,
                phase_after=current_lifecycle_phase(plan),
            )
        )
    except Exception:
        _logger.warning(
            "Failed to append triage_complete progression event", exc_info=True
        )


def apply_completion(
    args: argparse.Namespace,
    plan: PlanModel,
    strategy: str,
    *,
    services: TriageServices | None = None,
    completion_mode: str = "manual_triage",
    completion_note: str = "",
) -> None:
    """Shared completion logic: update meta, remove triage stage IDs, save.

    The caller must hold the plan lock and must pass the document it loaded
    under that lock: this mutates ``plan`` and saves it.
    """
    resolved_services = services or default_triage_services()
    runtime = resolved_services.command_runtime(args)
    state = runtime.state
    phase_before = current_lifecycle_phase(plan)

    coverage_ids = coverage_open_ids(plan, state)
    organized, total, clusters = triage_coverage(plan, open_review_ids=coverage_ids)

    purge_ids(
        plan,
        [*TRIAGE_IDS, WORKFLOW_SCORE_CHECKPOINT_ID, WORKFLOW_CREATE_PLAN_ID],
    )
    existing_strategy = _normalize_summary_text(
        ensure_triage_meta(plan).get("strategy_summary", "")
    )
    meta, effective_strategy_summary = _sync_completion_meta(
        plan=plan,
        state=state,
        strategy=strategy,
        completion_mode=completion_mode,
        completion_note=completion_note,
        coverage_ids=coverage_ids,
    )
    _archive_and_clear_triage_stages(
        meta,
        effective_strategy_summary=effective_strategy_summary,
        existing_strategy=existing_strategy,
        completion_mode=completion_mode,
        completion_note=completion_note,
    )
    _restore_postflight_scan_completion_for_current_scan(
        plan=plan,
        state=state,
    )
    _remove_synthetic_queue_entries(plan)
    _reconcile_if_live_board(plan, state, runtime)
    resolved_services.save_plan(plan)
    _append_triage_complete_event(
        plan=plan,
        state=state,
        completion_mode=completion_mode,
        effective_strategy_summary=effective_strategy_summary,
        organized=organized,
        total=total,
        clusters=clusters,
        phase_before=phase_before,
    )

    _print_completion_summary(
        clusters=clusters,
        organized=organized,
        total=total,
        completion_mode=completion_mode,
        effective_strategy_summary=effective_strategy_summary,
    )


__all__ = [
    "apply_completion",
]
