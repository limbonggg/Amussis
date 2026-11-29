"""Organize stage command flow."""

from __future__ import annotations

import argparse

from amussis.base.output.terminal import colorize, safe_display

from ..completion_flow import count_log_activity_since
from ..display.dashboard import print_organize_result
from amussis.engine._plan.triage.review_coverage import triage_open_review_ids_from_state
from ..services import TriageServices, default_triage_services, plan_lock_scope
from amussis.engine._plan.triage.stage_queue import has_triage_in_queue
from ..validation.refusals import refuse_blocked, refuse_usage
from ..validation.organize_rendering import (
    _clusters_enriched_or_error,
    _manual_clusters_or_error,
    _organize_report_or_error,
    _unclustered_review_issues_or_error,
    _validate_organize_against_ledger_or_error,
)
from amussis.engine._plan.triage.validation.organize_policy import (
    validate_backlog_promotions_executed,
)
from amussis.engine._plan.triage.stages.helpers import triage_scoped_plan
from ..validation.stage_policy import (
    ReflectAutoConfirmDeps,
    auto_confirm_reflect_for_organize,
    require_prerequisite,
)
from amussis.engine._plan.triage.stages.records import record_organize_stage
from amussis.base.coercions import coerce_mapping


def _require_reflect_stage_for_organize(stages: dict) -> bool:
    return require_prerequisite(
        stages,
        flow="organize",
        messages={
            "observe": (
                "  Cannot organize: observe stage not complete.",
                '  Run: amussis plan triage --stage observe --report "..."',
            ),
            "reflect": (
                "  Cannot organize: reflect stage not complete.",
                '  Run: amussis plan triage --stage reflect --report "..."',
            ),
        },
    )


def _enforce_cluster_activity_for_organize(
    *,
    plan: dict,
    stages: dict,
    manual_clusters: list[str],
    open_review_ids: set[str],
    is_reuse: bool,
    attestation: str | None,
) -> None:
    """Require enough cluster operations after reflect unless explicitly attested."""
    if not open_review_ids:
        return
    reflect_ts = coerce_mapping(stages.get("reflect")).get("timestamp", "")
    if not reflect_ts or is_reuse:
        return
    activity = count_log_activity_since(plan, reflect_ts)
    cluster_ops = sum(
        activity.get(key, 0)
        for key in ("cluster_create", "cluster_add", "cluster_update", "cluster_remove")
    )
    min_ops = max(3, len(manual_clusters))
    if cluster_ops >= min_ops:
        return
    if attestation and len(attestation.strip()) >= 40:
        print(
            colorize(
                f"  Note: only {cluster_ops} cluster op(s) logged (expected {min_ops}+). "
                "Proceeding with attestation override.",
                "yellow",
            )
        )
        return
    raise refuse_blocked(
        f"Cannot organize: only {cluster_ops} cluster operation(s) logged "
        f"since reflect (need {min_ops}+).\n"
        "  Cluster operations (create/add/update/remove) are logged automatically\n"
        "  when you use the CLI. Did you create clusters, add issues, and enrich them?\n"
        '  Override: pass --attestation "reason why fewer ops are expected" (40+ chars).'
    )


def _validate_organize_submission(
    *,
    args: argparse.Namespace,
    plan: dict,
    state: dict,
    stages: dict,
    report: str | None,
    attestation: str | None,
    is_reuse: bool,
    services: TriageServices,
) -> tuple[list[str], str]:
    """Clear every organize gate, or raise the one that refuses."""
    open_review_ids = triage_open_review_ids_from_state(plan, state)
    triage_input = services.collect_triage_input(plan, state)
    auto_confirm_reflect_for_organize(
        args=args,
        plan=plan,
        stages=stages,
        attestation=attestation,
        deps=ReflectAutoConfirmDeps(
            triage_input=triage_input,
            detect_recurring_patterns_fn=services.detect_recurring_patterns,
            save_plan_fn=services.save_plan,
        ),
    )

    manual_clusters = _manual_clusters_or_error(
        triage_scoped_plan(plan, state),
        open_review_ids=open_review_ids,
    )
    _clusters_enriched_or_error(plan, state)
    _unclustered_review_issues_or_error(plan, state)
    _validate_organize_against_ledger_or_error(plan=plan, stages=stages)

    # Warn (non-blocking) when reflect requested backlog promotions that weren't executed
    backlog_warnings = validate_backlog_promotions_executed(plan=plan, stages=stages)
    for warning in backlog_warnings:
        print(colorize(f"  Warning: {safe_display(warning, limit=0)}", "yellow"))

    _enforce_cluster_activity_for_organize(
        plan=plan,
        stages=stages,
        manual_clusters=manual_clusters,
        open_review_ids=open_review_ids,
        is_reuse=is_reuse,
        attestation=attestation,
    )

    normalized_report = _organize_report_or_error(report)

    from amussis.engine._plan.triage.stages.evidence_parsing import (
        format_evidence_failures_for_display,
        validate_report_references_clusters,
    )

    cluster_ref_failures = validate_report_references_clusters(normalized_report, manual_clusters)
    if cluster_ref_failures:
        raise refuse_usage(
            format_evidence_failures_for_display(cluster_ref_failures, stage_label="organize").strip()
        )
    return manual_clusters, normalized_report


def _persist_organize_stage(
    *,
    plan: dict,
    meta: dict,
    report: str,
    open_review_ids: set[str],
    existing_stage: dict | None,
    is_reuse: bool,
    manual_clusters: list[str],
    services: TriageServices,
) -> tuple[list[str], dict]:
    plan["epic_triage_meta"] = meta
    stages = coerce_mapping(meta.get("triage_stages"))
    meta["triage_stages"] = stages
    cleared = record_organize_stage(
        stages,
        report=report,
        issue_count=len(open_review_ids),
        existing_stage=existing_stage,
        is_reuse=is_reuse,
    )
    services.save_plan(plan)
    services.append_log_entry(
        plan,
        "triage_organize",
        actor="user",
        detail={"cluster_count": len(manual_clusters), "reuse": is_reuse},
    )
    services.save_plan(plan)
    return cleared, stages


def _cmd_stage_organize(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Record the ORGANIZE stage: validates cluster enrichment."""
    report: str | None = getattr(args, "report", None)
    attestation: str | None = getattr(args, "attestation", None)

    resolved_services = services or default_triage_services()
    plan = resolved_services.load_plan()

    if not has_triage_in_queue(plan):
        raise refuse_blocked("No planning stages in the queue — nothing to organize.")

    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    existing_stage = coerce_mapping(stages.get("organize"))

    is_reuse = False
    if not report and existing_stage and existing_stage.get("report"):
        report = existing_stage["report"]
        is_reuse = True

    _require_reflect_stage_for_organize(stages)

    runtime = resolved_services.command_runtime(args)
    state = runtime.state
    open_review_ids = triage_open_review_ids_from_state(plan, state)

    manual_clusters, normalized_report = _validate_organize_submission(
        args=args,
        plan=plan,
        state=state,
        stages=stages,
        report=report,
        attestation=attestation,
        is_reuse=is_reuse,
        services=resolved_services,
    )
    cleared, stages = _persist_organize_stage(
        plan=plan,
        meta=meta,
        report=normalized_report,
        open_review_ids=open_review_ids,
        existing_stage=existing_stage,
        is_reuse=is_reuse,
        manual_clusters=manual_clusters,
        services=resolved_services,
    )

    print_organize_result(
        manual_clusters=manual_clusters,
        plan=plan,
        report=normalized_report,
        is_reuse=is_reuse,
        cleared=cleared,
        stages=stages,
    )


def cmd_stage_organize(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for organize stage recording."""
    resolved_services = services or default_triage_services()
    # The stage saves the document it loads inside, so the load and every save
    # are one critical section against the scan's post-scan reconcile.
    with plan_lock_scope(resolved_services):
        _cmd_stage_organize(args, services=resolved_services)


__all__ = [
    "_cmd_stage_organize",
    "cmd_stage_organize",
]
