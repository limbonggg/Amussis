"""Section builders for the triage sense-check value prompt."""

from __future__ import annotations

from collections.abc import Callable

from amussis.base.prompt_text import fence_lines, single_line
from amussis.engine.plan_state import cluster_issue_ids


def _value_check_job_block() -> str:
    return (
        "## Your job\n"
        "Walk every live queue target and make the final YAGNI/KISS judgment.\n"
        "Ask: does doing this make the codebase genuinely better? Beauty is a valid\n"
        "reason to keep work, but not if it buys that beauty with new indirection,\n"
        "wrappers, abstraction layers, or confusion.\n"
    )


def _value_check_rubric_block() -> str:
    return (
        "## Rubric\n"
        "For EVERY live queue target, choose exactly one:\n"
        "1. `keep` — clearly improves correctness, clarity, cohesion, simplicity, or elegance\n"
        "2. `tighten` — worth doing, but the plan must be simplified or made more concrete first\n"
        "3. `skip` — the fix would add churn, indirection, coordination, or abstraction for too little gain\n\n"
        "What should usually be skipped:\n"
        "- facade pruning that just spreads imports\n"
        "- abstraction-for-abstraction's-sake\n"
        "- tiny theoretical cleanups that make the code harder to follow\n"
        "- fixes whose implementation is more complicated than the current code\n\n"
        "What can still be worth keeping:\n"
        "- simplifications that delete layers or reduce branching\n"
        "- aesthetic cleanups that genuinely improve readability without adding machinery\n"
        "- focused unifications that make naming or flow more coherent with less confusion\n"
    )


def _value_check_mode_block(mode: str, cli_command: str) -> str:
    if mode == "self_record":
        cli = single_line(cli_command)
        return (
            "## Commands\n"
            f"Use the exact CLI prefix: `{cli}`\n"
            f"- `{cli} next --count 100` to inspect the current execution queue\n"
            f"- `{cli} plan cluster show <name>` to inspect cluster members and steps\n"
            f"- `{cli} show <issue-id-or-hash> --no-budget` to re-read the underlying finding\n"
            f"- `{cli} plan cluster update <name> --update-step N --detail \"...\" --effort small`\n"
            f'- `{cli} plan skip --permanent <pattern> --note "<why>"'
            ' --attest "<attestation>"`\n'
            f"- `{cli} plan cluster delete <name>` if you skipped everything it contained\n"
        )
    return (
        "## Output contract\n"
        "State the exact queue items to keep, tighten, or skip, plus any cluster-step\n"
        "updates or deletions needed. The orchestrator will apply them.\n"
    )


def _value_check_process_block() -> str:
    return (
        "## Required process\n"
        "1. Re-read the actual code behind each queue target.\n"
        "2. Apply the rubric above, not the raw issue title.\n"
        "3. Tighten any keeper whose steps are too vague, too broad, or too complicated.\n"
        "4. Permanently skip anything that fails the value test.\n"
        "5. Delete dead clusters after skipping all their members.\n"
    )


def _briefing_warning_line(warning: object) -> str | None:
    if not isinstance(warning, dict):
        return None
    dimension = warning.get("dimension", "?")
    resolved = warning.get("resolved", warning.get("resolved_count", 0))
    new_open = warning.get("new_open", warning.get("new_open_count", 0))
    return f"- Rework warning: {dimension} ({resolved} resolved, {new_open} new open)"


def _briefing_anti_pattern_line(pattern: object) -> str | None:
    if not isinstance(pattern, dict):
        return None
    description = str(pattern.get("description", "")).strip()
    if not description:
        return None
    return f"- {description}"


def _strategist_briefing_data_lines(briefing: dict) -> list[str]:
    data_lines: list[str] = []
    guidance = str(briefing.get("sense_check_guidance", "")).strip()
    if guidance:
        data_lines.extend(guidance.splitlines())
    for warning in briefing.get("rework_warnings", []):
        line = _briefing_warning_line(warning)
        if line is not None:
            data_lines.append(line)
    for pattern in briefing.get("anti_patterns", []):
        line = _briefing_anti_pattern_line(pattern)
        if line is not None:
            data_lines.append(line)
    return data_lines


def _strategist_briefing_section(strategist_briefing: dict | None) -> str | None:
    if not strategist_briefing:
        return None
    lines = ["## Strategic Flags"]
    data_lines = _strategist_briefing_data_lines(strategist_briefing)
    if data_lines:
        lines.append(fence_lines(data_lines, origin="strategist_briefing"))
    return "\n".join(lines)


def _value_target_lines(targets: list[str], clusters: dict) -> list[str]:
    lines: list[str] = []
    for target in targets:
        if target in clusters:
            cluster = clusters[target]
            steps = cluster.get("action_steps", [])
            lines.append(f"- **{target}** ({len(steps)} steps)")
        else:
            lines.append(f"- {target}")
    return lines


def _value_cluster_detail_lines(
    clusters: dict,
    format_step: Callable[[int, object], str],
) -> list[str]:
    detail_lines: list[str] = []
    for name, cluster in sorted(clusters.items()):
        steps = cluster.get("action_steps", [])
        issues = cluster_issue_ids(cluster)
        detail_lines.append(f"### {name} ({len(steps)} steps, {len(issues)} issues)")
        for i, step in enumerate(steps, 1):
            detail_lines.append(format_step(i, step))
    return detail_lines


def _value_check_output_section() -> str:
    return (
        "\n## Output\n"
        "Start with a `## Decision Ledger` section:\n"
        "```\n"
        "## Decision Ledger\n"
        "- cluster-or-id -> keep\n"
        "- cluster-or-id -> tighten\n"
        "- cluster-or-id -> skip\n"
        "```\n"
        "Then add short sections explaining the reasoning, with concrete file references.\n"
        "Cover every live queue target exactly once in the ledger.\n"
    )
