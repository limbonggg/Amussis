"""Observe stage command flow."""

from __future__ import annotations

import argparse

from amussis.base.output.terminal import colorize
from amussis.base.output.user_message import print_user_message
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
    protected_review_issue_ids,
)
from amussis.base.coercions import coerce_mapping

from ..lifecycle import TriageLifecycleDeps, ensure_triage_started
from amussis.engine._plan.triage.observe_batches import observe_dimension_breakdown
from amussis.engine._plan.triage.plan_state_access import ensure_triage_meta, require_readable_protection
from ..services import TriageServices, default_triage_services, plan_lock_scope
from amussis.engine._plan.triage.stage_queue import (
    cascade_clear_dispositions,
    has_triage_in_queue,
    inject_triage_stages,
)
from ..display.primitives import print_cascade_clear_feedback
from ..validation.refusals import captured_stdout, refuse_blocked, refuse_usage
from .flow_helpers import validate_stage_report_length
from amussis.engine._plan.triage.stages.records import record_observe_stage, resolve_reusable_report
from .rendering import _print_observe_report_requirement


def cmd_stage_observe(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
    has_triage_in_queue_fn=has_triage_in_queue,
    inject_triage_stages_fn=inject_triage_stages,
) -> None:
    """Record the OBSERVE stage: verify each queued issue against the code."""
    resolved_services = services or default_triage_services()
    # The stage saves the document it loads inside, so the load and every save
    # are one critical section against the scan's post-scan reconcile. The
    # helpers below (including triage auto-start) must not take the lock again.
    with plan_lock_scope(resolved_services):
        _observe_stage_locked(
            args,
            resolved_services=resolved_services,
            has_triage_in_queue_fn=has_triage_in_queue_fn,
            inject_triage_stages_fn=inject_triage_stages_fn,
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
    # The stage rewrites dispositions and undoes auto-skips, both filtered by
    # the protection record. An unreadable record would filter nothing, so
    # refuse before auto-start or any stage write is persisted.
    require_readable_protection(plan)

    if not has_triage_in_queue_fn(plan):
        # The guard guidance is rendered to stdout by the shared lifecycle
        # helper; a refusal belongs on stderr with a non-zero exit, so the
        # start notice is printed here and the guard text is captured for the
        # exception.
        start_outcome, blocked_reason = captured_stdout(
            ensure_triage_started,
            plan,
            services=resolved_services,
            state=state,
            attestation=attestation,
            deps=TriageLifecycleDeps(
                has_triage_in_queue=has_triage_in_queue_fn,
                inject_triage_stages=inject_triage_stages_fn,
            ),
        )
        if start_outcome.status == "blocked":
            raise refuse_blocked(blocked_reason or "Triage cannot start yet.")
        if start_outcome.status == "started":
            print(colorize("  Planning mode auto-started (7 stages queued).", "cyan"))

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

    report, is_reuse = resolve_reusable_report(report, existing_stage)
    if not report:
        _, requirement = captured_stdout(_print_observe_report_requirement)
        raise refuse_usage(requirement or "--report is required for --stage observe.")

    si = resolved_services.collect_triage_input(plan, state)
    review_issues = getattr(si, "review_issues", getattr(si, "open_issues", {}))
    issue_count = len(review_issues)
    if issue_count == 0:
        cleared = record_observe_stage(
            stages,
            report=report,
            issue_count=0,
            cited_ids=[],
            existing_stage=existing_stage,
            is_reuse=is_reuse,
            dimension_names=[],
            dimension_counts={},
        )
        resolved_services.save_plan(plan)
        print(colorize("  Observe stage recorded (no issues to analyse).", "green"))
        if is_reuse:
            print(colorize("  Observe data preserved (no changes).", "dim"))
            if cleared:
                print_cascade_clear_feedback(cleared, stages)
        return

    by_dim, dim_names = observe_dimension_breakdown(si)
    length_ok, short_report = captured_stdout(
        validate_stage_report_length,
        report=report,
        issue_count=issue_count,
        guidance=(
            "  Verify each issue with code evidence, record the verdicts you reached,"
            " and cite the files you read."
        ),
    )
    if not length_ok:
        raise refuse_usage(short_report or "Report too short for the issue volume.")

    from amussis.engine._plan.triage.stages.evidence_parsing import (
        format_evidence_failures_for_display,
        parse_cluster_verdicts,
        parse_observe_evidence,
        resolve_short_hash_to_full_id,
        validate_observe_evidence,
    )

    valid_ids = set(review_issues.keys())
    cited = resolved_services.extract_issue_citations(report, valid_ids)
    evidence = parse_observe_evidence(report, valid_ids)
    cluster_verdicts = parse_cluster_verdicts(report)
    evidence_failures = validate_observe_evidence(evidence, issue_count)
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

    # On fresh observe run, cascade-clear dispositions and undo auto-skips
    if not is_reuse:
        from ..confirmations.basic import _undo_observe_auto_skips

        _undo_observe_auto_skips(plan, meta)
        cascade_clear_dispositions(meta, "observe")

    # Populate issue_dispositions from assessments using collision-aware resolution
    dispositions: dict[str, dict] = {}
    for entry in evidence.entries:
        full_id = resolve_short_hash_to_full_id(entry.issue_hash, valid_ids)
        if full_id and full_id not in protected_ids:
            dispositions[full_id] = {
                "verdict": entry.verdict,
                "verdict_reasoning": entry.verdict_reasoning,
                "files_read": entry.files_read,
                "recommendation": entry.recommendation,
            }
    meta["issue_dispositions"] = dispositions

    # Store cluster-level verdicts from auto-cluster sampling
    if cluster_verdicts:
        meta["cluster_verdicts"] = [
            {
                "cluster": v.cluster_name,
                "verdict": v.verdict,
                "sample_count": v.sample_count,
                "false_positive_rate": v.false_positive_rate,
                "recommendation": v.recommendation,
            }
            for v in cluster_verdicts
        ]

    cleared = record_observe_stage(
        stages,
        report=report,
        issue_count=issue_count,
        cited_ids=sorted(cited),
        existing_stage=existing_stage,
        is_reuse=is_reuse,
        assessments=assessments,
        dimension_names=dim_names,
        dimension_counts=by_dim,
    )
    resolved_services.save_plan(plan)
    resolved_services.append_log_entry(
        plan,
        "triage_observe",
        actor="user",
        detail={"issue_count": issue_count, "cited_ids": sorted(cited), "reuse": is_reuse},
    )
    resolved_services.save_plan(plan)

    print(colorize(f"  Observe stage recorded: {issue_count} issues analysed.", "green"))
    if is_reuse:
        print(colorize("  Observe data preserved (no changes).", "dim"))
        if cleared:
            print_cascade_clear_feedback(cleared, stages)
        return

    print(colorize("  Now confirm your analysis.", "yellow"))
    print(colorize("    amussis plan triage --confirm observe", "dim"))
    print_user_message(
        "Observe recorded. Before confirming — did the subagent"
        " verify every issue with code reads? Check: are there"
        " specific file/line citations in the report, or just"
        " restated issue titles? Each issue needs a verdict:"
        " genuine / false positive / exaggerated / not-worth-it. Don't confirm"
        " until the analysis is backed by actual code evidence."
    )

_cmd_stage_observe = cmd_stage_observe


__all__ = ["_cmd_stage_observe", "cmd_stage_observe"]
