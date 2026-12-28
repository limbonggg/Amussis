"""Observe stage command flow."""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from amussis.base.output.terminal import colorize
from amussis.base.output.agent_guidance import print_agent_guidance
from amussis.engine import plan_triage
from amussis.engine.plan_triage import (
    clear_protected_triage_artifacts,
    format_evidence_failures_for_display,
    protected_review_issue_ids,
    resolve_short_hash_to_full_id,
)
from amussis.base.coercions import coerce_mapping

from ..confirmations import basic as confirmations_basic
from ..lifecycle import ensure_triage_started
from amussis.engine.plan_triage import observe_dimension_breakdown
from amussis.engine.plan_triage import ensure_triage_meta, require_readable_protection
from ..services import (
    TriageServices,
    default_triage_services,
    plan_lock_scope,
    save_plan_with_log,
)
from amussis.engine.plan_triage import (
    cascade_clear_dispositions,
    has_triage_in_queue,
    inject_triage_stages,
)
from ..display.primitives import print_cascade_clear_feedback
from ..validation.refusals import captured_stdout, refuse_blocked, refuse_usage
from amussis.engine.plan_triage import record_observe_stage, resolve_reusable_report
from .rendering import _print_observe_report_requirement
from .stage_start_helpers import start_triage_if_needed


def cmd_stage_observe(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
    has_triage_in_queue_fn=has_triage_in_queue,
    inject_triage_stages_fn=inject_triage_stages,
) -> None:
    """Record the OBSERVE stage: verify each queued issue against the code."""
    resolved_services = services or default_triage_services()
    with plan_lock_scope(resolved_services):
        _observe_stage_locked(
            args,
            resolved_services=resolved_services,
            has_triage_in_queue_fn=has_triage_in_queue_fn,
            inject_triage_stages_fn=inject_triage_stages_fn,
        )

@dataclass
class _ObserveStageContext:
    """Shared observe-stage recording targets and inputs."""

    meta: dict
    plan: dict
    stages: dict
    protected_ids: set[str]
    resolved_services: TriageServices
    existing_stage: dict
    is_reuse: bool


def _record_observe_without_issues(
    ctx: _ObserveStageContext,
    report: str | None,
) -> None:
    """Record an observe stage that has no review issues to analyse."""
    cleared = record_observe_stage(
        ctx.stages,
        report=report,
        issue_count=0,
        cited_ids=[],
        existing_stage=ctx.existing_stage,
        is_reuse=ctx.is_reuse,
        dimension_names=[],
        dimension_counts={},
    )
    ctx.resolved_services.save_plan(ctx.plan)
    print(colorize("  Observe stage recorded (no issues to analyse).", "green"))
    if ctx.is_reuse:
        print(colorize("  Observe data preserved (no changes).", "dim"))
        if cleared:
            print_cascade_clear_feedback(cleared, ctx.stages)

def _parse_observe_evidence(
    report,
    valid_ids,
    issue_count,
    *,
    services,
):
    """Extract citations and verdict evidence, refusing on blocking failures."""
    cited = services.extract_issue_citations(report, valid_ids)
    evidence = plan_triage.parse_observe_evidence(report, valid_ids)
    cluster_verdicts = plan_triage.parse_cluster_verdicts(report)
    evidence_failures = plan_triage.validate_observe_evidence(evidence, issue_count)
    blocking = [failure for failure in evidence_failures if failure.blocking]
    advisory = [failure for failure in evidence_failures if not failure.blocking]
    if blocking:
        raise refuse_usage(
            format_evidence_failures_for_display(blocking, stage_label="observe").strip()
        )
    if advisory:
        print(colorize(format_evidence_failures_for_display(advisory, stage_label="observe"), "yellow"))

    assessments = [
        {
            "hash": entry.issue_hash,
            "verdict": entry.verdict,
            "verdict_reasoning": entry.verdict_reasoning,
            "files_read": entry.files_read,
            "recommendation": entry.recommendation,
        }
        for entry in evidence.entries
    ]
    return cited, evidence, cluster_verdicts, assessments

def _apply_observe_verdicts(
    ctx: _ObserveStageContext,
    evidence,
    valid_ids,
    cluster_verdicts,
) -> None:
    """Write observe dispositions and cluster verdicts into triage meta."""
    if not ctx.is_reuse:
        confirmations_basic._undo_observe_auto_skips(ctx.plan, ctx.meta)
        cascade_clear_dispositions(ctx.meta, "observe")

    dispositions: dict[str, dict] = {}
    for entry in evidence.entries:
        full_id = resolve_short_hash_to_full_id(entry.issue_hash, valid_ids)
        if full_id and full_id not in ctx.protected_ids:
            dispositions[full_id] = {
                "verdict": entry.verdict,
                "verdict_reasoning": entry.verdict_reasoning,
                "files_read": entry.files_read,
                "recommendation": entry.recommendation,
            }
    ctx.meta["issue_dispositions"] = dispositions

    if cluster_verdicts:
        ctx.meta["cluster_verdicts"] = [
            {
                "cluster": v.cluster_name,
                "verdict": v.verdict,
                "sample_count": v.sample_count,
                "false_positive_rate": v.false_positive_rate,
                "recommendation": v.recommendation,
            }
            for v in cluster_verdicts
        ]

def _start_triage_if_needed(
    plan,
    state,
    *,
    resolved_services: TriageServices,
    has_triage_in_queue_fn,
    inject_triage_stages_fn,
    attestation: str | None,
) -> None:
    start_triage_if_needed(
        plan,
        state,
        resolved_services=resolved_services,
        ensure_triage_started_fn=ensure_triage_started,
        has_triage_in_queue_fn=has_triage_in_queue_fn,
        inject_triage_stages_fn=inject_triage_stages_fn,
        attestation=attestation,
    )


def _resolve_observe_report(report, existing_stage) -> tuple[str, bool]:
    report, is_reuse = resolve_reusable_report(report, existing_stage)
    if not report:
        _, requirement = captured_stdout(_print_observe_report_requirement)
        raise refuse_usage(requirement or "--report is required for --stage observe.")
    return report, is_reuse


def _print_observe_completion(
    issue_count: int,
    stages,
    cleared,
    *,
    is_reuse: bool,
) -> None:
    print(colorize(f"  Observe stage recorded: {issue_count} issues analysed.", "green"))
    if is_reuse:
        print(colorize("  Observe data preserved (no changes).", "dim"))
        if cleared:
            print_cascade_clear_feedback(cleared, stages)
        return

    print(colorize("  Now confirm your analysis.", "yellow"))
    print(colorize("    amussis plan triage --confirm observe", "dim"))
    print_agent_guidance(
        "Observe recorded. Before confirming — did the subagent"
        " verify every issue with code reads? Check: are there"
        " specific file/line citations in the report, or just"
        " restated issue titles? Each issue needs a verdict:"
        " genuine / false positive / exaggerated / not-worth-it. Don't confirm"
        " until the analysis is backed by actual code evidence."
    )


def _observe_with_issues(
    si,
    report: str,
    ctx: _ObserveStageContext,
) -> None:
    by_dim, dim_names = observe_dimension_breakdown(si)
    review_issues = si.review_issues
    issue_count = len(review_issues)
    valid_ids = set(review_issues.keys())
    cited, evidence, cluster_verdicts, assessments = _parse_observe_evidence(
        report, valid_ids, issue_count, services=ctx.resolved_services
    )
    _apply_observe_verdicts(ctx, evidence, valid_ids, cluster_verdicts)
    cleared = record_observe_stage(
        ctx.stages,
        report=report,
        issue_count=issue_count,
        cited_ids=sorted(cited),
        existing_stage=ctx.existing_stage,
        is_reuse=ctx.is_reuse,
        assessments=assessments,
        dimension_names=dim_names,
        dimension_counts=by_dim,
    )
    save_plan_with_log(
        ctx.resolved_services,
        ctx.plan,
        "triage_observe",
        detail={
            "issue_count": issue_count,
            "cited_ids": sorted(cited),
            "reuse": ctx.is_reuse,
        },
    )
    _print_observe_completion(
        issue_count, ctx.stages, cleared, is_reuse=ctx.is_reuse
    )


def _observe_stage_locked(
    args: argparse.Namespace,
    *,
    resolved_services: TriageServices,
    has_triage_in_queue_fn,
    inject_triage_stages_fn,
) -> None:
    report: str | None = getattr(args, "report", None)
    attestation: str | None = getattr(args, "attestation", None)

    runtime = resolved_services.command_runtime(args)
    state = runtime.state
    plan = resolved_services.load_plan()
    require_readable_protection(plan)
    _start_triage_if_needed(
        plan,
        state,
        resolved_services=resolved_services,
        has_triage_in_queue_fn=has_triage_in_queue_fn,
        inject_triage_stages_fn=inject_triage_stages_fn,
        attestation=attestation,
    )

    meta = ensure_triage_meta(plan)
    protected_ids = protected_review_issue_ids(plan)
    clear_protected_triage_artifacts(plan, state)
    stages = coerce_mapping(meta.get("triage_stages"))
    meta["triage_stages"] = stages
    existing_stage = coerce_mapping(stages.get("observe"))

    if "strategize" not in stages:
        raise refuse_blocked(
            "Cannot observe: strategize stage not complete.\n"
            'Run: amussis plan triage --stage strategize --report "{...}"'
        )

    report, is_reuse = _resolve_observe_report(report, existing_stage)
    ctx = _ObserveStageContext(
        meta=meta,
        plan=plan,
        stages=stages,
        protected_ids=protected_ids,
        resolved_services=resolved_services,
        existing_stage=existing_stage,
        is_reuse=is_reuse,
    )
    si = resolved_services.collect_triage_input(plan, state)
    if not si.review_issues:
        _record_observe_without_issues(ctx, report)
        return
    _observe_with_issues(si, report, ctx)

_cmd_stage_observe = cmd_stage_observe


__all__ = ["_cmd_stage_observe", "cmd_stage_observe"]
