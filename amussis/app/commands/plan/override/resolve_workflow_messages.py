"""Gate guidance prose printed when a workflow item is refused or coached."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import required_triage_stages
from amussis.engine.plan_triage import (
    TRIAGE_STAGE_NAMES,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)


@dataclass(frozen=True)
class StageCoaching:
    headline: str
    details: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    footer: tuple[str, ...] = ()


# Coaching covers every gate-required stage, in the canonical vocabulary
# order. The engine module owns which stages are required; this tuple only
# keeps the message order aligned with ``TRIAGE_STAGE_NAMES``.
_TRIAGE_GATE_REQUIRED_STAGES: tuple[str, ...] = tuple(
    name for name in TRIAGE_STAGE_NAMES if name in required_triage_stages()
)
_STAGE_COACHING_VALUES: tuple[StageCoaching, ...] = (
    StageCoaching(
        headline="  Start with the strategist briefing before issue triage.",
        details=("  Review cross-cycle history, score churn, and rework loops first:",),
        footer=("  The report must be valid strategist JSON.",),
    ),
    StageCoaching(
        headline="  You must analyze the findings before resolving this.",
        details=("  Start by examining themes, root causes, and contradictions:",),
        footer=("  The report must describe what you found.",),
    ),
    StageCoaching(
        headline="  Observe is done. Now compare against previously completed work:",
        footer=("  The report must mention recurring dimensions if any exist.",),
    ),
    StageCoaching(
        headline="  Reflect is done. Now create clusters and prioritize:",
        commands=(
            '    amussis plan cluster create <name> --description "..."',
            "    amussis plan cluster add <name> <issue-patterns>",
            '    amussis plan cluster update <name> --steps "step1" "step2"',
            "    {organize_manual_command}",
        ),
        footer=("  All manual clusters must have descriptions and action_steps.",),
    ),
    StageCoaching(
        headline="  Organize is done. Now enrich steps with detail and issue refs:",
        commands=(
            '    amussis plan cluster update <name> --update-step N --detail "sub-details"',
        ),
    ),
    StageCoaching(headline="  Enrich is done. Finalize the execution plan:"),
)
STAGE_COACHING = dict(
    zip(_TRIAGE_GATE_REQUIRED_STAGES, _STAGE_COACHING_VALUES, strict=True)
)


def _print_stage_prompt_guidance(next_stage: str) -> None:
    if next_stage == "commit":
        print(colorize("  Finalize the execution plan:", "yellow"))
        print(colorize(f"    {triage_manual_stage_command('commit')}", "dim"))
        return
    print(colorize("  Stage workflow:", "yellow"))
    print(colorize(f"    Prompt: {triage_stage_prompt_command(next_stage)}", "dim"))
    print(colorize(f"    Ingest: {triage_manual_stage_command(next_stage)}", "dim"))


def _print_stage_coaching(next_stage: str) -> None:
    coaching = STAGE_COACHING.get(next_stage)
    if coaching is None:
        return

    print(colorize(coaching.headline, "yellow"))
    for line in coaching.details:
        print(colorize(line, "dim"))
    for command in coaching.commands:
        resolved = command.format(
            organize_manual_command=triage_manual_stage_command("organize")
        )
        print(colorize(resolved, "dim"))
    if coaching.footer:
        print()
        for line in coaching.footer:
            print(colorize(line, "dim"))


def _print_triage_gate_block(
    gated_ids: list[str], *, missing: set[str], next_stage: str
) -> None:
    for workflow_id in gated_ids:
        print(colorize(f"  Cannot resolve {workflow_id} — triage not complete.", "red"))
    print()
    _print_stage_prompt_guidance(next_stage)
    print(
        colorize(
            f"  Manual fallback: {triage_manual_stage_command(next_stage)}",
            "dim",
        )
    )
    print()
    _print_stage_coaching(next_stage)
    print()
    print(colorize(f"  Remaining stages: {', '.join(sorted(missing))}", "dim"))
    print(
        colorize(
            "  To skip triage: --force-resolve --note 'reason for skipping triage'",
            "dim",
        )
    )


def _print_scan_gate_block(
    gated_ids: list[str],
    *,
    scan_count_at_start: int,
    current_scan_count: int,
) -> None:
    for workflow_id in gated_ids:
        print(
            colorize(
                f"  Cannot resolve {workflow_id} — no scan has run this cycle.",
                "red",
            )
        )
    print()
    print(colorize("  You must run a scan before resolving workflow items:", "yellow"))
    print(colorize("    amussis scan", "dim"))
    print()
    print(
        colorize(
            f"  Scans at cycle start: {scan_count_at_start}  "
            f"Current: {current_scan_count}",
            "dim",
        )
    )
    print(
        colorize(
            "  To skip scan requirement: amussis plan scan-gate --skip "
            '--note "reason for skipping scan"',
            "dim",
        )
    )
    print(colorize("  Or use: --force-resolve --note 'reason for skipping'", "dim"))


__all__ = [
    "STAGE_COACHING",
    "StageCoaching",
    "_print_scan_gate_block",
    "_print_stage_coaching",
    "_print_stage_prompt_guidance",
    "_print_triage_gate_block",
]
