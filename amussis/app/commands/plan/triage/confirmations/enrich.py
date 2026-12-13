"""Enrich and sense-check triage confirmation handlers."""

from __future__ import annotations

import argparse
from typing import Protocol

from amussis.base.output.terminal import colorize, safe_display
from amussis.base.output.agent_guidance import print_agent_guidance

from ..services import TriageServices, default_triage_services
from amussis.engine.plan_triage import active_triage_issue_scope, scoped_manual_clusters_with_issues
from amussis.engine.plan_triage import (
    EnrichQualityReport as _ConfirmationCheckReport,
)
from amussis.engine.plan_triage import (
    evaluate_enrich_quality,
)
from .basic import MIN_ATTESTATION_LEN, validate_attestation_diagnostic
from .shared import (
    StageConfirmationRequest,
    ensure_stage_is_confirmable,
    finalize_stage_confirmation,
)
from ..validation.refusals import refuse_blocked


class _ConfirmationCheckIssue(Protocol):
    """The report fields confirmation rendering reads."""

    @property
    def total(self) -> int: ...

    @property
    def rows(self) -> list[tuple]: ...


def _refuse_confirmation_failure(
    *,
    issue: _ConfirmationCheckIssue | None,
    header: str,
    row_renderer,
    hints: tuple[str, ...] = (),
) -> None:
    """Refuse the confirmation when a check produced a failure.

    The rows are rendered into the refusal rather than printed, so the whole
    reason lands on stderr. Every check here inspects the plan state, not the
    caller's argument, so each one is a workflow gate (exit 3).
    """
    if issue is None:
        return
    parts = [header.format(total=issue.total), row_renderer(issue)]
    parts.extend(hints)
    raise refuse_blocked("\n".join(part for part in parts if part))


def _collect_enrich_level_confirmation_checks(
    plan: dict,
    *,
    include_stale_issue_ref_warning: bool,
    triage_issue_ids: set[str] | None = None,
) -> _ConfirmationCheckReport:
    from amussis.base.discovery.paths import get_project_root

    return evaluate_enrich_quality(
        plan,
        get_project_root(),
        phase_label="sense-check" if not include_stale_issue_ref_warning else "enrich",
        bad_paths_severity="failure",
        missing_effort_severity="failure",
        include_missing_issue_refs=True,
        include_vague_detail=True,
        stale_issue_refs_severity="warning" if include_stale_issue_ref_warning else None,
        triage_issue_ids=triage_issue_ids,
    )


def _render_underspecified_rows(issue: _ConfirmationCheckIssue) -> str:
    return "\n".join(
        f"    {safe_display(name, limit=0)}: {bare}/{total} steps"
        for name, bare, total in issue.rows[:5]
    )


def _render_bad_path_rows(issue: _ConfirmationCheckIssue) -> str:
    return "\n".join(
        f"    {safe_display(name, limit=0)} step {step_num}: {safe_display(path_str, limit=0)}"
        for name, step_num, paths in issue.rows
        for path_str in paths
    )


def _render_missing_ratio_rows(issue: _ConfirmationCheckIssue, *, suffix: str) -> str:
    return "\n".join(
        f"    {safe_display(name, limit=0)}: {missing}/{total} steps {suffix}"
        for name, missing, total in issue.rows[:5]
    )


def _render_vague_detail_rows(issue: _ConfirmationCheckIssue) -> str:
    return "\n".join(
        f"    {safe_display(name, limit=0)} step {step_num}: {safe_display(title, limit=0)}"
        for name, step_num, title in issue.rows[:5]
    )


def _handle_enrich_failures(checks: _ConfirmationCheckReport) -> None:
    _refuse_confirmation_failure(
        issue=checks.failure("underspecified"),
        header="Cannot confirm: {total} step(s) still lack detail or issue_refs.",
        row_renderer=_render_underspecified_rows,
        hints=(
            "  Every step needs --detail (sub-points) or --issue-refs (for auto-completion).",
            '  Fix: amussis plan cluster update <name> --update-step N --detail "sub-details"',
        ),
    )
    print(colorize("  All steps have detail or issue_refs.", "green"))
    _refuse_confirmation_failure(
        issue=checks.failure("bad_paths"),
        header="Cannot confirm: {total} file path(s) in step details don't exist on disk.",
        row_renderer=_render_bad_path_rows,
        hints=("  Fix paths with: amussis plan cluster update <name> --update-step N --detail '...'",),
    )
    _refuse_confirmation_failure(
        issue=checks.failure("missing_effort"),
        header="Cannot confirm: {total} step(s) have no effort tag.",
        row_renderer=lambda issue: _render_missing_ratio_rows(issue, suffix="missing effort"),
        hints=(
            "  Every step needs --effort (trivial/small/medium/large).",
            "  Fix: amussis plan cluster update <name> --update-step N --effort small",
        ),
    )
    _refuse_confirmation_failure(
        issue=checks.failure("missing_issue_refs"),
        header="Cannot confirm: {total} step(s) have no issue_refs.",
        row_renderer=lambda issue: _render_missing_ratio_rows(issue, suffix="missing refs"),
        hints=(
            "  Every step needs --issue-refs linking it to the review issue(s) it addresses.",
            "  Fix: amussis plan cluster update <name> --update-step N --issue-refs <hash1> <hash2>",
        ),
    )
    _refuse_confirmation_failure(
        issue=checks.failure("vague_detail"),
        header="Cannot confirm: {total} step(s) have vague detail (< 80 chars, no file paths).",
        row_renderer=_render_vague_detail_rows,
        hints=(
            "  Executor-ready means: someone with zero context knows which file to open and what to change.",
            "  Add file paths and specific instructions to each step's --detail.",
        ),
    )


def _print_stale_ref_warning(issue: _ConfirmationCheckIssue | None) -> None:
    if issue is None:
        return
    print(colorize(f"\n  Warning: {issue.total} step issue_ref(s) point to skipped/wontfixed issues.", "yellow"))
    for name, step_num, ids in issue.rows[:5]:
        refs = ", ".join(safe_display(ref, limit=0) for ref in ids[:3])
        print(colorize(f"    {safe_display(name, limit=0)} step {step_num}: {refs}", "yellow"))
    print(colorize("  Consider removing stale refs or removing the step if it's no longer needed.", "dim"))


def _handle_sense_check_failures(checks: _ConfirmationCheckReport) -> None:
    failure_messages = {
        "underspecified": "still lack detail or issue_refs.",
        "bad_paths": "file path(s) in step details don't exist on disk.",
        "missing_effort": "step(s) have no effort tag.",
        "missing_issue_refs": "step(s) have no issue_refs.",
        "vague_detail": "step(s) have vague detail.",
    }
    renderers = {
        "underspecified": _render_underspecified_rows,
        "bad_paths": _render_bad_path_rows,
        "missing_effort": lambda issue: _render_missing_ratio_rows(issue, suffix="missing effort"),
        "missing_issue_refs": lambda issue: _render_missing_ratio_rows(issue, suffix="missing refs"),
        "vague_detail": _render_vague_detail_rows,
    }
    for code, suffix in failure_messages.items():
        issue = checks.failure(code)
        if issue is None:
            continue
        _refuse_confirmation_failure(
            issue=issue,
            header=f"Cannot confirm: {{total}} {suffix}",
            row_renderer=renderers[code],
        )


def confirm_enrich(
    args: argparse.Namespace,
    plan: dict,
    stages: dict,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Show enrich summary and record confirmation if attestation is valid."""
    resolved_services = services or default_triage_services()
    if not ensure_stage_is_confirmable(stages, stage="enrich"):
        return
    state = resolved_services.command_runtime(args).state

    checks = _collect_enrich_level_confirmation_checks(
        plan,
        include_stale_issue_ref_warning=True,
        triage_issue_ids=active_triage_issue_scope(plan, state),
    )

    print(colorize("  Stage: ENRICH — Make steps executor-ready (detail, refs)", "bold"))
    print(colorize("  " + "─" * 54, "dim"))

    _handle_enrich_failures(checks)

    _print_stale_ref_warning(checks.warning("stale_issue_refs"))

    enrich_clusters = scoped_manual_clusters_with_issues(plan, state)

    finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="enrich",
            attestation=attestation,
            min_attestation_len=MIN_ATTESTATION_LEN,
            command_hint='amussis plan triage --confirm enrich --attestation "Steps are executor-ready..."',
            validation_stage="enrich",
            validate_attestation_fn=validate_attestation_diagnostic,
            validation_kwargs={"cluster_names": enrich_clusters},
            log_action="triage_confirm_enrich",
        ),
        services=resolved_services,
    )
    print_agent_guidance(
        "Hey — enrich is confirmed. Run `amussis plan triage"
        " --stage sense-check --report \"...\"` to verify step"
        " accuracy and cross-cluster dependencies."
    )


def confirm_sense_check(
    args: argparse.Namespace,
    plan: dict,
    stages: dict,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Show sense-check summary and record confirmation if attestation is valid."""
    resolved_services = services or default_triage_services()
    if not ensure_stage_is_confirmable(stages, stage="sense-check"):
        return
    state = resolved_services.command_runtime(args).state

    checks = _collect_enrich_level_confirmation_checks(
        plan,
        include_stale_issue_ref_warning=False,
        triage_issue_ids=active_triage_issue_scope(plan, state),
    )

    print(colorize("  Stage: SENSE-CHECK — Verify accuracy & cross-cluster deps", "bold"))
    print(colorize("  " + "─" * 57, "dim"))

    _handle_sense_check_failures(checks)

    print(colorize("  All enrich-level checks pass.", "green"))

    sense_check_clusters = scoped_manual_clusters_with_issues(plan, state)

    finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="sense-check",
            attestation=attestation,
            min_attestation_len=MIN_ATTESTATION_LEN,
            command_hint='amussis plan triage --confirm sense-check --attestation "Content and structure verified..."',
            validation_stage="sense-check",
            validate_attestation_fn=validate_attestation_diagnostic,
            validation_kwargs={"cluster_names": sense_check_clusters},
            log_action="triage_confirm_sense_check",
        ),
        services=resolved_services,
    )
    print_agent_guidance(
        "Hey — sense-check is confirmed. Run `amussis plan triage"
        " --complete --strategy \"...\"` to finish triage."
    )


__all__ = ["confirm_enrich", "confirm_sense_check"]
