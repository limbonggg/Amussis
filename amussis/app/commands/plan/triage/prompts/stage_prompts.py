"""Per-stage subagent prompt builders for triage runners.

This module assembles the prompt a triage subagent runs with. In ``self_record``
mode that subagent holds the ``amussis`` CLI, so any repository text that
escapes into the frame is a write-privileged injection. Everything
repository-derived -- issue ids (they embed file paths), summaries, cluster
names, prior stage reports (model output quoting source), observe dispositions
-- is therefore rendered through
:func:`amussis.base.prompt_text.fence_lines`, and single-line slots use
:func:`~amussis.base.prompt_text.single_line`.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import safe_block
from amussis.base.prompt_text import (
    fence_lines,
    format_untrusted_data_notice,
    single_line,
)
from amussis.engine.plan_triage import collect_strategist_input
from amussis.state_ops import load_progression
from amussis.engine.plan_triage import (
    TriageInput,
    build_triage_prompt,
)

from amussis.app.commands.plan.triage.services import TriageServices, default_triage_services
from amussis.engine.plan_triage import (
    active_triage_issue_scope,
    scoped_manual_clusters_with_issues,
)
from amussis.engine.plan_triage import required_reflect_issue_tokens
from .stage_prompts_instruction_blocks import _STAGE_INSTRUCTIONS
from .stage_prompts_instruction_shared import (
    _STAGES,
    PromptMode,
    format_cli_reference,
    triage_prompt_preamble,
)
from .stage_prompts_observe import (
    _observe_batch_instructions,
    build_observe_batch_prompt,
)
from .stage_prompts_sense import (
    build_sense_check_content_prompt,
    build_sense_check_structure_prompt,
    build_sense_check_value_prompt,
)
from .stage_prompts_strategist import build_strategist_prompt
from .stage_prompts_validation import _validation_requirements
from .stage_prompts_formatting import (
    _extract_strategist_briefing,
    _format_strategist_for_observe,
    _format_strategist_for_organize,
    _format_strategist_for_reflect,
    _format_strategist_for_sense_check,
    _relevant_prior_reports,
)
from amussis.base.coercions import coerce_mapping


def _required_issue_tokens(triage_input: TriageInput) -> list[str]:
    """Return the exact ledger token required for each open review issue."""
    review_issues = triage_input.review_issues
    return required_reflect_issue_tokens(set(review_issues))


def _issue_dimension_summary(review_issues: dict) -> str:
    by_dim: Counter[str] = Counter()
    for issue in review_issues.values():
        detail = coerce_mapping(issue.get("detail")) if isinstance(issue.get("detail"), dict) else {}
        by_dim[str(detail.get("dimension", "unknown"))] += 1
    return ", ".join(f"{name} ({count})" for name, count in sorted(by_dim.items()))


def _cluster_summary_lines(existing: dict) -> list[str]:
    cluster_lines: list[str] = []
    for cname, cdata in existing.items():
        desc = cdata.get("description") or ""
        count = len(cdata.get("issue_ids", []))
        desc_str = f" ({desc})" if desc else ""
        cluster_lines.append(f"- {cname}: {count} issues{desc_str}")
    return cluster_lines


def _compact_issue_summary(triage_input: TriageInput) -> str:
    """Return a compact issue summary for later triage stages."""
    review_issues = triage_input.review_issues
    dims = _issue_dimension_summary(review_issues)
    parts = [
        "## Issue Summary",
        f"Open review issues: {len(review_issues)}",
    ]
    if dims:
        parts.append(f"Open dimensions: {single_line(dims)}")
    if triage_input.new_since_last:
        parts.append(f"New since last triage: {len(triage_input.new_since_last)}")
    if triage_input.resolved_since_last:
        parts.append(f"Resolved since last triage: {len(triage_input.resolved_since_last)}")

    existing = triage_input.existing_clusters or {}
    if existing:
        parts.extend(["", "## Clusters"])
        parts.append(fence_lines(_cluster_summary_lines(existing), origin="cluster_summary"))

    return "\n".join(parts)


_INVESTIGATION_COMMANDS = """\

## Available Investigation Commands

To see full detail for a specific issue:
  amussis show <issue-id-or-hash-pattern> --no-budget
To see all open review issues with suggestions:
  amussis show review --status open --no-budget
To see a cluster's steps, members, and suggestions:
  amussis plan cluster show <name>
To list all clusters (this is global/historical context, not an enrichment mutation scope):
  amussis plan cluster list --verbose"""


def _enrich_active_scope_block(plan: dict | None, state: dict | None) -> str:
    """Render the frozen triage session's only allowed enrich targets.

    The generic Codex pipeline passes the full plan to every stage prompt.  That
    plan can contain many historical clusters, while a recovered/current triage
    session owns only the clusters linked to its frozen review issue IDs.
    """
    if not isinstance(plan, dict):
        return ""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    frozen_issue_ids = meta.get("active_triage_issue_ids") if isinstance(meta, dict) else None
    if not isinstance(frozen_issue_ids, list) or not frozen_issue_ids:
        return ""

    live_scope = active_triage_issue_scope(plan, state)
    cluster_names = (
        scoped_manual_clusters_with_issues(plan, state) if live_scope is not None else []
    )
    lines = [
        "## Active Enrich Scope (frozen triage session)",
        "Mutate ONLY the named active clusters below for this enrich run.",
    ]
    if cluster_names:
        lines.append(fence_lines([f"- `{name}`" for name in cluster_names], origin="enrich_scope"))
    else:
        lines.append("- No live manual clusters match the frozen triage issues; do not mutate any cluster.")
    lines.extend(
        [
            "",
            "`amussis plan cluster list --verbose` is global/historical context. "
            "Do not use it to discover or mutate additional clusters.",
        ]
    )
    return "\n".join(lines)


def _issue_context_for_stage(
    stage: str,
    triage_input: TriageInput,
    mode: PromptMode = "self_record",
) -> str:
    """Return the amount of issue context appropriate for a stage."""
    if stage in {"observe", "reflect"}:
        parts = [
            "## Issue Data\n\n"
            + build_triage_prompt(
                triage_input,
                include_auto_cluster_decision_guidance=False,
            )
        ]
        if stage == "reflect":
            issue_tokens = _required_issue_tokens(triage_input)
            tokens_block = (
                fence_lines(issue_tokens, origin="required_issue_tokens")
                if issue_tokens
                else "(none)"
            )
            parts.append(
                "## Required Issue Tokens\n"
                f"Total open review issues: {len(issue_tokens)}\n"
                "Every one of these tokens must appear exactly once in your cluster/skip blueprint.\n"
                "For collided short IDs, the required token is the full issue ID shown below.\n"
                "Do not repeat these tokens outside that blueprint.\n"
                + tokens_block
            )
            ledger_block = (
                fence_lines(
                    [f"- {issue_token} -> TODO" for issue_token in issue_tokens],
                    origin="coverage_ledger_template",
                )
                if issue_tokens
                else "(none)"
            )
            parts.append(
                "## Coverage Ledger Template\n"
                "Your final report MUST contain a `## Coverage Ledger` section with one line per issue.\n"
                "Allowed forms:\n"
                '- `- <token> -> cluster "cluster-name"`\n'
                '- `- <token> -> skip "specific-reason-tag"`\n'
                "Use the exact required token for each issue.\n"
                "Do not mention those tokens outside the `## Coverage Ledger` section.\n"
                + ledger_block
            )
        return "\n\n".join(parts)
    summary = _compact_issue_summary(triage_input)
    if mode == "self_record":
        summary += _INVESTIGATION_COMMANDS
    return summary


_STRATEGIST_BRIEFING_FORMATTERS = {
    "observe": _format_strategist_for_observe,
    "reflect": _format_strategist_for_reflect,
    "organize": _format_strategist_for_organize,
    "sense-check": _format_strategist_for_sense_check,
}


def _strategize_stage_prompt(
    stage: str,
    *,
    repo_root: Path,
    plan: dict | None,
    state: dict | None,
) -> str:
    if plan is None or state is None:
        raise ValueError("build_stage_prompt(stage='strategize') requires plan and state")
    strategist_input = collect_strategist_input(
        state,
        plan,
        progression_events=load_progression(),
    )
    prompt = build_strategist_prompt(
        strategist_input,
        repo_root=repo_root,
        mode="output_only",
    )
    validation = _validation_requirements(stage)
    return f"{prompt}\n\n{validation}" if validation else prompt


def _prior_reports_sections(
    stage: str,
    prior_reports: dict[str, str],
    stages_data: dict | None,
) -> list[str]:
    relevant = _relevant_prior_reports(stage, prior_reports, stages_data)
    if not relevant:
        return []
    sections = ["## Prior Stage Reports\n"]
    for prior_stage, report in relevant:
        sections.append(
            f"### {single_line(prior_stage.upper())} Report\n"
            + fence_lines(report.splitlines(), origin=f"prior_{prior_stage}_report")
            + "\n"
        )
    return sections


def _strategist_briefing_section(
    stage: str,
    stages_data: dict | None,
    plan: dict | None,
) -> str | None:
    briefing = _extract_strategist_briefing(stages_data, plan)
    if not briefing:
        return None
    formatter = _STRATEGIST_BRIEFING_FORMATTERS.get(stage)
    return formatter(briefing) if formatter else None


def _enrich_scope_section(plan: dict | None, state: dict | None) -> list[str]:
    active_scope = _enrich_active_scope_block(plan, state)
    return [active_scope] if active_scope else []


def build_stage_prompt(
    stage: str,
    triage_input: TriageInput,
    prior_reports: dict[str, str],
    *,
    repo_root: Path,
    mode: PromptMode = "self_record",
    cli_command: str = "amussis",
    stages_data: dict | None = None,
    plan: dict | None = None,
    state: dict | None = None,
) -> str:
    """Build a complete subagent prompt for a triage stage.

    The prompt opens with the untrusted-data notice, because everything below it
    that came out of the plan or the scanned tree is fenced. ``self_record``
    prompts hand the subagent CLI write access, so the frame is the highest-value
    target: a single newline in an issue id used to add a line at column 0.
    """
    if stage == "strategize":
        return _strategize_stage_prompt(
            stage,
            repo_root=repo_root,
            plan=plan,
            state=state,
        )

    parts: list[str] = [
        format_untrusted_data_notice(),
        triage_prompt_preamble(mode).format(
            stage=single_line(stage.upper()),
            repo_root=single_line(repo_root),
            cli_command=single_line(cli_command),
        ),
    ]

    parts.extend(_prior_reports_sections(stage, prior_reports, stages_data))

    strategist_section = _strategist_briefing_section(stage, stages_data, plan)
    if strategist_section is not None:
        parts.append(strategist_section)

    parts.append(_issue_context_for_stage(stage, triage_input, mode))

    if stage == "enrich":
        parts.extend(_enrich_scope_section(plan, state))

    instruction_fn = _STAGE_INSTRUCTIONS.get(stage)
    if instruction_fn:
        parts.append(instruction_fn(mode))

    if mode == "self_record":
        parts.append(format_cli_reference(cli_command))

    parts.append(_validation_requirements(stage))

    return "\n\n".join(parts)


def _resolve_stage_prompt_request(args: argparse.Namespace) -> tuple[str, bool]:
    preview = getattr(args, "stage_prompt_preview", None) is not None
    stage = getattr(args, "stage_prompt_preview" if preview else "stage_prompt", None)
    assert isinstance(stage, str)
    return stage, preview


def _prior_reports_before_stage(stages: dict, stage: str) -> dict[str, str]:
    prior_reports: dict[str, str] = {}
    for prior_stage in _STAGES:
        if prior_stage == stage:
            break
        report = coerce_mapping(stages.get(prior_stage)).get("report") or ""
        if report:
            prior_reports[prior_stage] = report
    return prior_reports


def cmd_stage_prompt(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Print a raw agent prompt or a terminal-safe human preview."""
    stage, preview = _resolve_stage_prompt_request(args)
    resolved_services = services or default_triage_services()
    plan = resolved_services.load_plan()
    runtime = resolved_services.command_runtime(args)
    state = runtime.state
    si = resolved_services.collect_triage_input(plan, state)
    repo_root = get_project_root()

    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    prior_reports = _prior_reports_before_stage(stages, stage)

    # `--stage-prompt-output-only` (parser registration is a
    # cross-owner dependency on cli_support/cli.py) switches the printed
    # prompt from self_record to output_only so an orchestrator can hand a
    # subagent an analysis-only prompt and record/confirm itself. Without
    # the flag the historical self_record default is preserved. Strategize
    # already hard-codes output_only inside build_stage_prompt.
    output_only = bool(getattr(args, "stage_prompt_output_only", False))
    prompt = build_stage_prompt(
        stage,
        si,
        prior_reports,
        repo_root=repo_root,
        mode="output_only" if output_only else "self_record",
        stages_data=stages,
        plan=plan,
        state=state,
    )
    print(safe_block(prompt) if preview else prompt)


__all__ = [
    "build_observe_batch_prompt",
    "build_sense_check_content_prompt",
    "build_sense_check_structure_prompt",
    "build_sense_check_value_prompt",
    "build_stage_prompt",
    "cmd_stage_prompt",
    "_observe_batch_instructions",
    "_validation_requirements",
]
