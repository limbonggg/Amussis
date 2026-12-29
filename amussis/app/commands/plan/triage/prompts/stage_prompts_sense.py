"""Sense-check prompt builders for triage runner.

Cluster names, step titles/details and dependency names are plan data derived
from detector output and repository paths, and these prompts are handed to a
subagent with CLI write access in ``self_record`` mode. So cluster data is
fenced, and names that must sit inside one of our lines go through
:func:`amussis.base.prompt_text.single_line`.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.prompt_text import (
    fence_lines,
    format_untrusted_data_notice,
    single_line,
)

from amussis.engine.plan_state import cluster_issue_ids
from amussis.base.coercions import coerce_mapping

from .stage_prompts_sense_helpers import (
    _strategist_briefing_section,
    _value_check_job_block,
    _value_check_mode_block,
    _value_check_output_section,
    _value_check_process_block,
    _value_check_rubric_block,
    _value_cluster_detail_lines,
    _value_target_lines,
)


def _sense_check_job_block(*, mode: str) -> str:
    if mode == "self_record":
        return (
            "## Your job\n"
            "For EVERY step in this cluster, read the actual source file, verify\n"
            "every factual claim, and apply the needed cluster-step updates directly.\n"
        )
    return (
        "## Your job\n"
        "For EVERY step in this cluster, read the actual source file and verify\n"
        "every factual claim. Then fix anything wrong or vague.\n"
    )


def _sense_check_fix_list() -> str:
    return (
        "## What to check and fix\n"
        "1. LINE NUMBERS: Does the code at the claimed lines match what the step describes?\n"
        "   Fix: update the line range to match current file state.\n"
        "2. NAMES: Do the function/variable/type names in the step exist in the file?\n"
        "   Fix: correct the names.\n"
        "3. COUNTS: \"Update the 3 imports\" — are there actually 3? Or 5?\n"
        "   Fix: correct the count.\n"
        "4. STALENESS: Is the problem the issue describes still present in the code?\n"
        "   If already fixed, note in your report.\n"
        "5. VAGUENESS: Could a developer with zero context execute this step without\n"
        "   asking a single question? If not:\n"
        "   - Replace \"refactor X\" with the specific transformation\n"
        "   - Replace \"update imports\" with the specific file list\n"
        "   - Replace \"extract into new hook\" with the existing package/directory surface,\n"
        "     function signature, and return type\n"
        "   - ONLY reference file paths that already exist on disk\n"
        "   - If a new file is warranted, name the existing parent directory or package and\n"
        "     describe the new module generically; do NOT invent a future filename\n"
        "6. EFFORT TAGS: Does the tag match the actual scope? A one-line rename is \"trivial\",\n"
        "   not \"small\". Decomposing a 400-line file is \"large\", not \"medium\".\n"
        "7. DUPLICATES: If you notice this step does the same thing as a step in another\n"
        "   cluster, note it in your report.\n"
        "8. OVER-ENGINEERING: Would this change make the codebase *worse*? Flag steps that:\n"
        "   - Add abstractions, wrappers, or indirection for a one-time operation\n"
        "   - Introduce unnecessary config, feature flags, or generalization\n"
        "   - Make simple code harder to read for marginal benefit\n"
        "   - Gold-plate beyond what the issue actually requires\n"
        "   - Trade one smell for a worse one (e.g. fix duplication by adding a fragile base class)\n"
        "   If a step is net-negative, recommend removing it or simplifying the approach.\n"
        "   If the entire cluster is net-negative, say so clearly in your report.\n"
    )


def _sense_check_content_apply_block(
    *,
    mode: str,
    cli_command: str,
    cluster_name: str,
) -> str:
    safe_name = single_line(cluster_name)
    safe_cli = single_line(cli_command)
    if mode == "self_record":
        return (
            "## How to apply fixes\n"
            f"Use the exact CLI prefix: `{safe_cli}`\n"
            "1. Inspect current state first:\n"
            f"   `{safe_cli} plan cluster show {safe_name}`\n"
            "2. Apply step corrections directly in this cluster:\n"
            f"   `{safe_cli} plan cluster update {safe_name} --update-step N --detail \"...\" --effort <trivial|small|medium|large> --issue-refs <id...>`\n"
            f"   `{safe_cli} plan cluster update {safe_name} --remove-step N`\n"
            "3. Re-check the cluster after edits:\n"
            f"   `{safe_cli} plan cluster show {safe_name}`\n"
        )
    return (
        "## How to report fixes\n"
        "Describe the exact step corrections needed, including the corrected detail text,\n"
        "the effort tag, and any stale/duplicate/over-engineered steps that should be removed.\n"
        "The orchestrator will apply the updates.\n"
    )


def _sense_check_content_not_to_do(mode: str) -> str:
    if mode == "self_record":
        return (
            "## What NOT to do\n"
            "- Do NOT reorder steps (the structure subagent handles that)\n"
            "- Do NOT add --depends-on (the structure subagent handles that)\n"
            "- Do NOT add new steps for missing cascade updates (the structure subagent handles that)\n"
            "- Do NOT introduce speculative future file or directory paths into step detail text\n"
            "- Do NOT name a concrete new file unless it already exists on disk\n"
            "- Do NOT modify any cluster other than the one assigned in this prompt\n"
            "- Do NOT run triage stage commands (`plan triage --stage ...`)\n"
            "- Do NOT debug or repair the CLI / environment\n"
        )
    return (
        "## What NOT to do\n"
        "- Do NOT reorder steps (the structure subagent handles that)\n"
        "- Do NOT add --depends-on (the structure subagent handles that)\n"
        "- Do NOT add new steps for missing cascade updates (the structure subagent handles that)\n"
        "- Do NOT invent future file or directory paths when rewriting steps\n"
        "- Do NOT name a concrete new file unless it already exists on disk\n"
        "- Do NOT run any `amussis` commands\n"
        "- Do NOT debug or repair the CLI / environment\n"
    )


def _format_cluster_step(index: int, step: object) -> str:
    title = step.get("title", str(step)) if isinstance(step, dict) else str(step)
    detail = step.get("detail", "") if isinstance(step, dict) else ""
    effort = step.get("effort", "") if isinstance(step, dict) else ""
    refs = step.get("issue_refs", []) if isinstance(step, dict) else []
    line = f"{index}. **{single_line(title)}**"
    if effort:
        line += f" [{effort}]"
    if refs:
        line += f" (refs: {', '.join(refs[:3])})"
    if detail:
        line += f"\n   {detail[:300]}"
    return line


def _sense_check_content_output_block(mode: str) -> str:
    if mode == "self_record":
        return (
            "\n## Output\n"
            "Write a plain-text summary of what you verified and what you changed in this cluster."
        )
    return (
        "\n## Output\n"
        "Write a plain-text report of your findings. The orchestrator records the stage."
    )


def _sense_check_structure_apply_block(*, mode: str, cli_command: str) -> str:
    if mode == "self_record":
        cli = single_line(cli_command)
        return (
            "## How to apply structure fixes\n"
            f"Use the exact CLI prefix: `{cli}`\n"
            "Apply only structure-level mutations:\n"
            f"- Add dependency edges: `{cli} plan cluster update <name> --depends-on <other-cluster>`\n"
            f"- Add missing cascade steps: `{cli} plan cluster update <name> --add-step \"...\" --detail \"...\" --effort <trivial|small|medium|large> --issue-refs <id...>`\n"
        )
    return ""


def _sense_check_structure_not_to_do(mode: str) -> str:
    if mode == "self_record":
        return (
            "## What NOT to do\n"
            "- Do NOT modify existing step detail text (content subagents handled that)\n"
            "- Do NOT change effort tags on existing steps\n"
            "- Do NOT remove existing steps\n"
            "- Do NOT add cascade steps that point at speculative future files; reference only existing files\n"
            "- Do NOT run triage stage commands (`plan triage --stage ...`)\n"
            "- Do NOT debug or repair the CLI / environment\n"
        )
    return (
        "## What NOT to do\n"
        "- Do NOT modify step detail text (the content subagent handles that)\n"
        "- Do NOT change effort tags (the content subagent handles that)\n"
        "- Do NOT remove steps or deduplicate (the content subagent handles that)\n"
        "- Do NOT add cascade steps that point at speculative future files\n"
        "- Do NOT run any `amussis` commands\n"
        "- Do NOT debug or repair the CLI / environment\n"
    )


def _format_structure_cluster(name: str, cluster: dict) -> list[str]:
    steps = cluster.get("action_steps", [])
    deps = cluster.get("depends_on_clusters", [])
    issues = cluster_issue_ids(cluster)
    header = f"### {single_line(name)} ({len(steps)} steps, {len(issues)} issues)"
    if deps:
        header += f"\n  depends_on: {', '.join(single_line(dep) for dep in deps)}"
    lines = [header]
    for i, step in enumerate(steps, 1):
        title = step.get("title", str(step)) if isinstance(step, dict) else str(step)
        detail = step.get("detail", "") if isinstance(step, dict) else ""
        line = f"  {i}. {single_line(title)}"
        if detail:
            line += f"\n     {detail[:200]}"
        lines.append(line)
    return lines


def _sense_check_structure_output_block(mode: str) -> str:
    if mode == "self_record":
        return (
            "\n## Output\n"
            "Write a plain-text summary of dependency/cascade fixes you applied."
        )
    return (
        "\n## Output\n"
        "Write a plain-text report of your findings. The orchestrator records the stage."
    )


def build_sense_check_content_prompt(
    *,
    cluster_name: str,
    plan: dict,
    repo_root: Path,
    policy_block: str = "",
    mode: str = "output_only",
    cli_command: str = "amussis",
) -> str:
    """Build a content-verification prompt for a single cluster."""
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name, {})
    steps = cluster.get("action_steps", [])
    issue_ids = cluster_issue_ids(cluster)

    parts: list[str] = [format_untrusted_data_notice()]
    parts.append(
        f"You are sense-checking cluster `{single_line(cluster_name)}` "
        f"({len(steps)} steps, {len(issue_ids)} issues).\n"
        f"Repo root: {single_line(repo_root)}"
    )
    parts.append(_sense_check_job_block(mode=mode))
    parts.append(_sense_check_fix_list())

    if policy_block:
        parts.append(policy_block)

    parts.append(
        _sense_check_content_apply_block(
            mode=mode,
            cli_command=cli_command,
            cluster_name=cluster_name,
        )
    )
    parts.append(_sense_check_content_not_to_do(mode))

    parts.append("## Current Steps\n")
    step_lines = [_format_cluster_step(i, step) for i, step in enumerate(steps, 1)]
    if step_lines:
        parts.append(fence_lines(step_lines, origin="cluster_steps"))

    parts.append(_sense_check_content_output_block(mode))

    return "\n\n".join(parts)


def build_sense_check_structure_prompt(
    *,
    plan: dict,
    repo_root: Path,
    mode: str = "output_only",
    cli_command: str = "amussis",
) -> str:
    """Build a structure-verification prompt for cross-cluster dependency checking."""
    clusters = coerce_mapping(plan.get("clusters"))

    parts: list[str] = [format_untrusted_data_notice()]
    parts.append(
        "You are checking cross-cluster dependencies for the entire triage plan.\n"
        f"Repo root: {single_line(repo_root)}"
    )

    parts.append(
        "## Your job\n"
        "Build a file-touch graph: for each cluster, which files do its steps reference?\n"
        "Then check for unsafe relationships between clusters.\n"
    )

    parts.append(
        "## What to check and fix\n"
        "1. SHARED FILES: If cluster A and cluster B both have steps touching the same file,\n"
        "   and neither depends on the other → report which dependency edge should be added.\n"
        "2. MISSING CASCADE: If a step renames/removes a function or export, check whether\n"
        "   any other file imports it. If those importers aren't covered by any step in any\n"
        "   cluster → report the cascade step that should be added.\n"
        "   Include the cluster name, affected importers, and issue hash in your report.\n"
        "3. CIRCULAR DEPS: If adding a dependency would create a cycle, flag it in your report\n"
        "   instead of adding it.\n"
    )

    structure_apply = _sense_check_structure_apply_block(
        mode=mode,
        cli_command=cli_command,
    )
    if structure_apply:
        parts.append(structure_apply)
    parts.append(_sense_check_structure_not_to_do(mode))

    parts.append("## Clusters\n")
    cluster_lines: list[str] = []
    for name, c in sorted(clusters.items()):
        if c.get("auto"):
            continue
        cluster_lines.extend(_format_structure_cluster(name, c))
    if cluster_lines:
        parts.append(fence_lines(cluster_lines, origin="cluster_structure"))

    parts.append(_sense_check_structure_output_block(mode))

    return "\n\n".join(parts)


def build_sense_check_value_prompt(
    *,
    plan: dict,
    state: dict | None,
    repo_root: Path,
    strategist_briefing: dict | None = None,
    mode: str = "self_record",
    cli_command: str = "amussis",
) -> str:
    """Build a value-check prompt for the YAGNI/KISS pass as sense-check's 3rd subagent."""
    from amussis.engine.plan_triage import value_check_targets

    targets = value_check_targets(plan, state)
    clusters = {
        name: c
        for name, c in coerce_mapping(plan.get("clusters")).items()
        if not c.get("auto")
    }

    parts: list[str] = [format_untrusted_data_notice()]
    parts.append(
        "You are running the VALUE CHECK pass as part of sense-check.\n"
        f"Repo root: {single_line(repo_root)}\n\n"
        f"Live queue targets: {len(targets)}"
    )
    parts.append(_value_check_job_block())
    parts.append(_value_check_rubric_block())
    parts.append(_value_check_mode_block(mode, cli_command))
    parts.append(_value_check_process_block())

    briefing_section = _strategist_briefing_section(strategist_briefing)
    if briefing_section is not None:
        parts.append(briefing_section)

    parts.append("## Live Queue Targets\n")
    target_lines = _value_target_lines(targets, clusters)
    if target_lines:
        parts.append(fence_lines(target_lines, origin="value_targets"))

    if clusters:
        parts.append("\n## Cluster Details\n")
        detail_lines = _value_cluster_detail_lines(clusters, _format_cluster_step)
        parts.append(fence_lines(detail_lines, origin="cluster_details"))

    parts.append(_value_check_output_section())

    return "\n\n".join(parts)


__all__ = [
    "build_sense_check_content_prompt",
    "build_sense_check_structure_prompt",
    "build_sense_check_value_prompt",
]
