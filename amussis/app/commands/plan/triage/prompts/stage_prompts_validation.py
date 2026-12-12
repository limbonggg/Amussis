"""Validation requirement text blocks for triage prompt stages."""

from __future__ import annotations

from amussis.app.commands.plan.triage.stages.strategize import (
    GUIDANCE_FIELDS,
    MIN_EXECUTIVE_SUMMARY_LEN,
    MIN_GUIDANCE_LEN,
)
from amussis.engine.plan_triage import TRIAGE_PRE_COMMIT_STAGE_NAMES

_STAGES = TRIAGE_PRE_COMMIT_STAGE_NAMES

_SCORE_TREND_VALUES = ("improving", "stable", "declining", "recovering")
_DEBT_TREND_VALUES = ("growing", "stable", "shrinking")

def _validation_requirements(stage: str) -> str:
    """What must be true for the stage to pass validation."""
    if stage == "strategize":
        return (
            "## Validation Requirements\n"
            "- Output must be valid JSON matching the StrategistBriefing schema\n"
            f"- executive_summary must be {MIN_EXECUTIVE_SUMMARY_LEN}+ characters\n"
            f"- {', '.join(GUIDANCE_FIELDS)} must each be {MIN_GUIDANCE_LEN}+ characters\n"
            "- focus_dimensions must list at least 1 dimension\n"
            f"- score_trend must be one of: {', '.join(_SCORE_TREND_VALUES)}\n"
            f"- debt_trend must be one of: {', '.join(_DEBT_TREND_VALUES)}\n"
        )
    if stage == "observe":
        return (
            "## Validation Requirements\n"
            "- Stage must be recorded with a 100+ char report\n"
            "- Report must cite at least 10% of issue IDs (or 5, whichever is smaller)\n"
            "- Every assessment entry must have: recognized verdict (genuine/false-positive/exaggerated/over-engineering/not-worth-it), non-empty verdict_reasoning, non-empty files_read, non-empty recommendation\n"
            "- Stage must be confirmed with an 80+ char attestation mentioning dimension names\n"
            "- With zero issues to analyse, recording and confirmation pass vacuously (attestation naming is skipped when no dimensions exist)\n"
        )
    if stage == "reflect":
        return (
            "## Validation Requirements\n"
            "- Stage must be recorded with a 100+ char report\n"
            "- Report must mention recurring dimension names (if any exist)\n"
            "- Report must include a `## Coverage Ledger` section (format guidance — advisory, not heading-checked by the validator)\n"
            "- Report must account for every open review issue exactly once (no missing or duplicate hashes)\n"
            "- With zero open review issues the accounting passes vacuously\n"
            "- Stage must be confirmed with an 80+ char attestation\n"
        )
    if stage == "organize":
        return (
            "## Validation Requirements\n"
            "- At least one manual cluster with issues must exist\n"
            "- All manual clusters must have description and action steps\n"
            "- All review issues must be in a cluster or skipped\n"
            "- Overlapping clusters must have --depends-on relationships\n"
            "- Cluster descriptions must reflect current issues (not stale/skipped ones)\n"
            "- Clusters must group by file/area proximity, not by dimension or theme\n"
            "- A cluster whose issues span 5+ unrelated directories will be flagged\n"
            "- Every manual cluster needs at least one action step; consolidate related issues into one step when they share a logical change\n"
            "- Step count must reflect actual work; a single-issue cluster may have one step\n"
            "- Stage must be recorded and confirmed\n"
        )
    if stage == "enrich":
        return (
            "## Validation Requirements (ALL BLOCKING — not advisory)\n"
            "- Every step needs --detail: refused only when under 80 chars AND naming no file path (80+ chars alone, or any length with a path, passes the vagueness check)\n"
            "- Every step needs --issue-refs linking to review issue(s)\n"
            "- Every step needs --effort tag (trivial/small/medium/large)\n"
            "- No bad file paths in step details (must exist on disk)\n"
            "- No steps referencing skipped/wontfix issues\n"
            "- Stage must be recorded and confirmed\n"
        )
    if stage == "sense-check":
        return (
            "## Validation Requirements (ALL BLOCKING)\n"
            "- Re-runs ALL enrich-level checks (detail, issue_refs, effort, paths, vagueness)\n"
            "- Stage must be recorded with a 100+ char report\n"
            "- Report must include a `## Decision Ledger` with one line per live queue target\n"
            "- Every live queue target must appear exactly once as keep, tighten, or skip\n"
            "- Report must cite real file paths to prove the code was re-read\n"
            "- Stage must be confirmed with an 80+ char attestation mentioning cluster names or clearly describing the verified sense-check work\n"
        )
    return ""


def format_validation_requirements(stage: str | None = None) -> str:
    """Render validation requirements for one stage, or every triage stage."""
    stages = (stage,) if stage else _STAGES
    blocks = []
    for stage_name in stages:
        requirements = _validation_requirements(stage_name)
        if not requirements:
            continue
        blocks.append(f"# {stage_name}\n\n{requirements}")
    return "\n\n".join(blocks)


__all__ = ["_validation_requirements", "format_validation_requirements"]
