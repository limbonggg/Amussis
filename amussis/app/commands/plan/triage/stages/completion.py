"""Completion/confirm command handlers for triage flow."""

from __future__ import annotations

import argparse
import sys
from typing import NoReturn, cast
from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.base.output.agent_guidance import print_agent_guidance

from ..completion_flow import apply_completion
from amussis.engine.plan_triage import (
    manual_clusters_with_issues,
    sync_undispositioned_triage_meta,
    triage_coverage,
    triage_open_review_ids_from_state,
)
from ..services import TriageServices, default_triage_services, plan_lock_scope
from amussis.engine.plan_triage import has_triage_in_queue
from ..validation.completion_policy import (
    _completion_strategy_valid,
    _confirm_existing_stages_valid,
    CompletionReadiness,
    _confirm_note_valid,
    _confirm_strategy_valid,
    _confirmed_text_or_error,
    _note_cites_new_issues_or_error,
    _require_prior_strategy_for_confirm,
    _resolve_completion_strategy,
    _resolve_confirm_existing_strategy,
    evaluate_completion_readiness,
)
from ..validation.completion_stages import (
    _auto_confirm_enrich_for_complete,
    _auto_confirm_stage_for_complete,
    _require_enrich_stage_for_complete,
    _require_organize_stage_for_complete,
    _require_sense_check_stage_for_complete,
)
from ..validation.refusals import (
    refusal_from_lines,
    refuse_blocked,
    refuse_usage,
)
from amussis.engine.plan_triage import underspecified_steps
from amussis.engine.plan_triage import active_triage_issue_scope, triage_scoped_plan
from amussis.engine.plan_triage import record_confirm_existing_completion
from .rendering import _print_complete_summary
from amussis.base.coercions import coerce_mapping
from .completion_helpers import (
    _capture_stdout_verbatim,
    _print_completion_coverage_warning,
    _print_completion_jump_back_guidance,
    _run_refusing_gate,
    _run_refusing_lookup,
)


def _handle_no_triage_queue(
    plan: dict,
    meta: dict,
    stages: dict,
    *,
    nothing_message: str,
    refusal_prefix: str,
) -> bool:
    """Print the no-op notice or refuse when triage never started."""
    if has_triage_in_queue(plan):
        return False
    if meta.get("last_triage") or stages:
        print(colorize(nothing_message, "yellow"))
        return True
    raise refuse_blocked(
        f"{refusal_prefix} triage has not started. "
        "Run: amussis plan triage --stage strategize --report \"...\""
    )


def _raise_readiness_refusal(
    readiness: CompletionReadiness,
    *,
    plan: dict,
    state: dict,
    services: TriageServices,
    captured: str,
) -> NoReturn:
    if readiness.stage_gate_failed:
        raise refuse_blocked(readiness.message)
    _record_incomplete_recovery(
        plan=plan,
        state=state,
        services=services,
        reason="completion validation failed",
    )
    raise refuse_blocked(
        refusal_from_lines(safe_block(captured).splitlines())
        or readiness.message
        or "Cannot complete: triage validation failed."
    )


def _capture_completion_readiness(
    plan: dict,
    state: dict,
    services: TriageServices,
) -> CompletionReadiness:
    readiness_obj, captured = _capture_stdout_verbatim(
        evaluate_completion_readiness,
        plan,
        state,
        require_confirmed_stages=True,
    )
    readiness = cast(CompletionReadiness, readiness_obj)
    if not readiness.ok:
        _raise_readiness_refusal(
            readiness,
            plan=plan,
            state=state,
            services=services,
            captured=captured,
        )
    if captured.strip():
        sys.stdout.write(captured)
    return readiness


def _ensure_completion_coverage(readiness: CompletionReadiness) -> None:
    organized = readiness.organized
    total = readiness.total
    if total > 0 and organized == 0:
        raise refuse_blocked(
            f"Cannot complete: no issues have been organized into clusters. "
            f"{total} issues are waiting."
        )
    _print_completion_coverage_warning(organized=organized, total=total)


def _resolve_completion_strategy_or_refuse(
    strategy: str | None,
    meta: dict,
) -> str:
    resolved = str(
        _run_refusing_lookup(
            _resolve_completion_strategy,
            refuse_usage,
            "Cannot complete: --strategy is required.",
            strategy,
            meta=meta,
        )
    )
    _run_refusing_gate(
        lambda: _completion_strategy_valid(resolved),
        refuse_usage,
        "Cannot complete: --strategy is required.",
    )
    return resolved


def _require_complete_stage_gates(
    *,
    plan: dict,
    meta: dict,
    stages: dict,
    state: dict,
    attestation: str | None,
    services: TriageServices,
) -> None:
    _run_refusing_gate(
        lambda: _require_organize_stage_for_complete(plan=plan, meta=meta, stages=stages),
        refuse_blocked,
        "Cannot complete: the organize stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_stage_for_complete(
            plan=plan, stages=stages, stage="organize",
            attestation=attestation, save_plan_fn=services.save_plan,
        ),
        refuse_blocked,
        "Cannot complete: the organize stage could not be confirmed.",
    )
    underspec = underspecified_steps(triage_scoped_plan(plan, state))
    _run_refusing_gate(
        lambda: _require_enrich_stage_for_complete(
            plan=plan, meta=meta, stages=stages, underspec=underspec,
        ),
        refuse_blocked,
        "Cannot complete: the enrich stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_enrich_for_complete(
            plan=plan, stages=stages, attestation=attestation,
            save_plan_fn=services.save_plan, underspec=underspec,
        ),
        refuse_blocked,
        "Cannot complete: the enrich stage could not be confirmed.",
    )
    _run_refusing_gate(
        lambda: _require_sense_check_stage_for_complete(plan=plan, meta=meta, stages=stages),
        refuse_blocked,
        "Cannot complete: the sense-check stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_stage_for_complete(
            plan=plan, stages=stages, stage="sense-check",
            attestation=attestation, save_plan_fn=services.save_plan,
        ),
        refuse_blocked,
        "Cannot complete: the sense-check stage could not be confirmed.",
    )


def _require_confirm_existing_clusters(plan: dict) -> list[str]:
    clusters_with_issues = manual_clusters_with_issues(plan)
    if not clusters_with_issues:
        raise refuse_blocked(
            "Cannot confirm existing: no clusters with issues exist. "
            "Use the full organize flow instead."
        )
    return clusters_with_issues


def _finish_confirm_existing(
    args: argparse.Namespace,
    *,
    plan: dict,
    meta: dict,
    services: TriageServices,
    note_text: str,
    strategy: str,
    confirmed_text: str,
    issue_count: int,
) -> None:
    plan["epic_triage_meta"] = meta
    stages = coerce_mapping(meta.get("triage_stages"))
    meta["triage_stages"] = stages
    record_confirm_existing_completion(
        stages=stages,
        note=note_text,
        issue_count=issue_count,
        confirmed_text=confirmed_text,
    )
    services.append_log_entry(
        plan,
        "triage_confirm_existing",
        actor="user",
        detail={"confirmed_text": confirmed_text},
    )
    apply_completion(
        args,
        plan,
        strategy,
        services=services,
        completion_mode="confirm_existing",
        completion_note=note_text,
    )
    print(
        colorize(
            "  Confirmed existing plan — reused the current enriched cluster plan.",
            "green",
        )
    )


def _record_incomplete_recovery(
    *,
    plan: dict,
    state: dict,
    services: TriageServices,
    reason: str,
) -> list[str]:
    """Persist the current missing-disposition set for recovery guidance."""
    missing = sync_undispositioned_triage_meta(plan, state)
    services.save_plan(plan)
    if missing:
        print(
            colorize(
                f"  Triage recovery blocked: {len(missing)} issue(s) still need cluster/skip dispositions ({reason}).",
                "yellow",
            )
        )
        for issue_id in missing[:5]:
            print(colorize(f"    {safe_display(issue_id, limit=0)}", "dim"))
        if len(missing) > 5:
            print(colorize(f"    ... and {len(missing) - 5} more", "dim"))
    return missing


def _resolve_confirm_existing_context(
    *,
    args: argparse.Namespace,
    plan: dict,
    services: TriageServices,
    stages: dict,
) -> tuple[object, bool]:
    """Load confirm-existing triage context and validate the stage prerequisites.

    Raises rather than returning ``None``: the caller used to collapse every
    refusal into one sentinel and ``return`` at exit 0, so a driver could not
    tell "prerequisites unmet" from success.
    """
    runtime = services.command_runtime(args)
    state = runtime.state
    si = services.collect_triage_input(plan, state)
    has_only_additions = bool(si.new_since_last) and not si.resolved_since_last
    _run_refusing_gate(
        lambda: _confirm_existing_stages_valid(
            stages=stages,
            has_only_additions=has_only_additions,
            si=si,
        ),
        refuse_blocked,
        "Cannot confirm existing: the recorded stages do not support the fast-track.",
    )
    return si, has_only_additions


def _resolve_confirm_existing_inputs(
    *,
    note: str | None,
    strategy: str | None,
    confirmed: str | None,
    plan: dict,
    state: dict,
    meta: dict,
    si,
    has_only_additions: bool,
) -> tuple[str, str, str]:
    """Validate and resolve note/strategy/confirmed inputs for confirm-existing.

    Every branch raises through the refusal taxonomy instead of returning
    ``None``: the five distinct refusals used to share one sentinel, so the
    caller's ``return`` exited 0 and a driver read a completed confirm-existing
    from a command that wrote nothing. Input-shape failures are usage (2); the
    note-citation rule is a workflow gate (3), matching the split the CLI
    contract documents for ``plan triage --confirm-existing``.
    """
    _run_refusing_gate(
        lambda: _confirm_note_valid(note),
        refuse_usage,
        "Cannot confirm existing: --note is required.",
    )
    resolved_strategy = _run_refusing_lookup(
        _resolve_confirm_existing_strategy,
        refuse_usage,
        "Cannot confirm existing: --strategy is required.",
        strategy,
        has_only_additions=has_only_additions,
        meta=meta,
    )
    _run_refusing_gate(
        lambda: _confirm_strategy_valid(str(resolved_strategy)),
        refuse_usage,
        "Cannot confirm existing: --strategy is required.",
    )
    confirmed_text = _run_refusing_lookup(
        _confirmed_text_or_error,
        refuse_usage,
        "Cannot confirm existing: --confirmed is required.",
        plan=plan,
        state=state,
        confirmed=confirmed,
    )
    _run_refusing_gate(
        lambda: _note_cites_new_issues_or_error(note or "", si),
        refuse_blocked,
        "Cannot confirm existing: the note does not cite enough of the new issues.",
    )
    return note or "", str(resolved_strategy), str(confirmed_text)


def _cmd_triage_complete(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Complete triage — requires organize stage (or confirm-existing path)."""
    resolved_services = services or default_triage_services()
    strategy: str | None = getattr(args, "strategy", None)
    attestation: str | None = getattr(args, "attestation", None)
    plan = resolved_services.load_plan()
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))

    if _handle_no_triage_queue(
        plan,
        meta,
        stages,
        nothing_message="  No planning stages in the queue — nothing to complete.",
        refusal_prefix="Cannot complete:",
    ):
        return

    state = resolved_services.command_runtime(args).state
    triage_scope = active_triage_issue_scope(plan, state)
    review_ids = (
        triage_open_review_ids_from_state(plan, state)
        if triage_scope is None
        else triage_scope
    )

    _require_complete_stage_gates(
        plan=plan,
        meta=meta,
        stages=stages,
        state=state,
        attestation=attestation,
        services=resolved_services,
    )
    readiness = _capture_completion_readiness(plan, state, resolved_services)
    _ensure_completion_coverage(readiness)
    strategy = _resolve_completion_strategy_or_refuse(strategy, meta)

    _print_complete_summary(plan, stages)

    organized, total, _ = triage_coverage(plan, open_review_ids=review_ids)

    _print_completion_jump_back_guidance()

    resolved_services.append_log_entry(
        plan,
        "triage_complete",
        actor="user",
        detail={
            "strategy_len": len(strategy.strip()),
            "coverage": f"{organized}/{total}",
        },
    )

    apply_completion(args, plan, strategy, services=resolved_services)

    print_agent_guidance(
        "Hey — triage is done. Run `amussis next` and start"
        " executing the plan. Don't stop until you're done —"
        " unless I've told you otherwise, just go."
    )


def _cmd_confirm_existing(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Fast-track: confirm existing plan structure is still valid."""
    resolved_services = services or default_triage_services()
    note: str | None = getattr(args, "note", None)
    strategy: str | None = getattr(args, "strategy", None)
    confirmed: str | None = getattr(args, "confirmed", None)
    plan = resolved_services.load_plan()
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))

    if _handle_no_triage_queue(
        plan,
        meta,
        stages,
        nothing_message="  No planning stages in the queue — nothing to confirm.",
        refusal_prefix="Cannot confirm existing:",
    ):
        return

    _run_refusing_gate(
        lambda: _require_prior_strategy_for_confirm(meta),
        refuse_blocked,
        "Cannot confirm existing: no prior completed triage exists to fast-track.",
    )

    si, has_only_additions = _resolve_confirm_existing_context(
        args=args,
        plan=plan,
        services=resolved_services,
        stages=stages,
    )
    state = resolved_services.command_runtime(args).state

    clusters_with_issues = _require_confirm_existing_clusters(plan)
    note_text, strategy, confirmed_text = _resolve_confirm_existing_inputs(
        note=note,
        strategy=strategy,
        confirmed=confirmed,
        plan=plan,
        state=state,
        meta=meta,
        si=si,
        has_only_additions=has_only_additions,
    )
    _finish_confirm_existing(
        args,
        plan=plan,
        meta=meta,
        services=resolved_services,
        note_text=note_text,
        strategy=strategy,
        confirmed_text=confirmed_text,
        issue_count=len(clusters_with_issues),
    )


def cmd_triage_complete(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for triage completion."""
    resolved_services = services or default_triage_services()
    with plan_lock_scope(resolved_services):
        _cmd_triage_complete(args, services=resolved_services)


def cmd_confirm_existing(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for confirm-existing completion path."""
    resolved_services = services or default_triage_services()
    with plan_lock_scope(resolved_services):
        _cmd_confirm_existing(args, services=resolved_services)


__all__ = [
    "cmd_confirm_existing",
    "cmd_triage_complete",
    "_cmd_confirm_existing",
    "_cmd_triage_complete",
]
