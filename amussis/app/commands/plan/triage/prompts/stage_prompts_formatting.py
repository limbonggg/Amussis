"""Formatting helpers for prior-stage and strategist prompt context.

Prior-stage reports, observe assessments, and strategist briefings quote model
output derived from repository data. Every rendered value therefore goes
through :func:`amussis.base.prompt_text.fence_lines`; headings stay ours.
"""

import json

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.prompt_text import fence_lines


def _assessment_row_values(assessment: dict) -> tuple[object, object, object]:
    hash_value = assessment.get("hash", "?")
    verdict = assessment.get("verdict", "?")
    recommendation = assessment.get("recommendation", "")
    if len(recommendation) > 80:
        recommendation = recommendation[:77] + "..."
    return hash_value, verdict, recommendation


def _assessment_entry(assessment: dict) -> dict:
    hash_value, verdict, recommendation = _assessment_row_values(assessment)
    return {"hash": hash_value, "verdict": verdict, "recommendation": recommendation}


def _format_assessments_table(assessments: list[dict]) -> str:
    """Format structured observe assessments as a readable table for downstream stages."""
    if not assessments:
        return ""
    lines = ["### Structured Observe Assessments\n"]
    rows: list[str] = [
        "| Hash | Verdict | Recommendation |",
        "|------|---------|----------------|",
    ]
    for assessment in assessments:
        hash_value, verdict, recommendation = _assessment_row_values(assessment)
        rows.append(f"| {hash_value} | {verdict} | {recommendation} |")
    lines.append(fence_lines(rows, origin="observe_assessments"))
    return "\n".join(lines)


def _format_disposition_table(
    dispositions: dict[str, dict],
    assessments: list[dict],
) -> str:
    """Format the unified disposition map for downstream stages.

    Partitions issues into:
    - Pending observe-auto (false-positive/exaggerated)
    - Genuine issues requiring disposition
    - Actionability-flagged issues (over-engineering/not-worth-it)
    """
    if not dispositions and not assessments:
        return ""

    auto_skipped: list[dict] = []
    genuine: list[dict] = []
    actionability: list[dict] = []

    for assessment in assessments:
        entry = _assessment_entry(assessment)
        verdict = entry["verdict"]
        if verdict in ("false positive", "exaggerated"):
            auto_skipped.append(entry)
        elif verdict in ("over engineering", "not worth it"):
            actionability.append(entry)
        else:
            genuine.append(entry)

    lines = ["### Issue Disposition Summary\n"]
    _append_disposition_group(
        lines,
        auto_skipped,
        f"**Pending observe-auto ({len(auto_skipped)} issues)** "
        "— re-verify with an explicit skip at organize before completion:\n",
    )
    _append_disposition_group(
        lines,
        genuine,
        f"**Genuine issues requiring disposition ({len(genuine)} issues):**\n",
    )
    _append_disposition_group(
        lines,
        actionability,
        f"**Actionability-flagged issues ({len(actionability)} issues)** "
        "— observe thinks these aren't worth it, reflect decides:\n",
    )
    return "\n".join(lines)


def _append_disposition_group(lines: list[str], entries: list[dict], heading: str) -> None:
    if not entries:
        return
    lines.append(heading)
    lines.append(fence_lines(_table_rows(entries), origin="observe_dispositions"))
    lines.append("")


def _table_rows(entries: list[dict]) -> list[str]:
    """Render hash/verdict/recommendation rows; all three are model output."""
    rows = ["| Hash | Verdict | Recommendation |", "|------|---------|----------------|"]
    rows.extend(
        f"| {e['hash']} | {e['verdict']} | {e['recommendation']} |" for e in entries
    )
    return rows


def _format_assessment_file_evidence(assessments: list[dict]) -> str:
    """Format file-level observe evidence for clustering-heavy downstream stages."""
    if not assessments:
        return ""
    lines = ["### Observe File Evidence\n"]
    evidence_lines: list[str] = []
    for assessment in assessments:
        issue_hash = str(assessment.get("hash", "?"))
        files_read = [
            str(path).strip()
            for path in coerce_sequence(assessment.get("files_read"))
            if str(path).strip()
        ]
        verdict = str(assessment.get("verdict", "?")).strip() or "?"
        reasoning = str(assessment.get("verdict_reasoning", "")).strip()
        recommendation = str(assessment.get("recommendation", "")).strip()
        evidence_lines.append(f"- {issue_hash}: {verdict}")
        if files_read:
            evidence_lines.append(f"  files_read: {', '.join(files_read)}")
        if reasoning:
            evidence_lines.append(f"  verdict_reasoning: {reasoning}")
        if recommendation:
            evidence_lines.append(f"  recommendation: {recommendation}")
    lines.append(fence_lines(evidence_lines, origin="observe_file_evidence"))
    return "\n".join(lines)


_PRIOR_REPORT_ORDER = {
    "observe": ("strategize",),
    "reflect": ("strategize", "observe"),
    "organize": ("strategize", "reflect"),
    "enrich": ("organize",),
    "sense-check": ("strategize", "organize", "enrich"),
}


def _observe_assessment_extras(assessments: list[dict]) -> list[tuple[str, str]]:
    if not assessments:
        return []
    disp_table = _format_disposition_table({}, assessments)
    if disp_table:
        return [("observe-dispositions", disp_table)]
    table = _format_assessments_table(assessments)
    if table:
        return [("observe-assessments", table)]
    return []


def _observe_stage_extras(
    stage: str,
    stages_data: dict | None,
) -> list[tuple[str, str]]:
    if stage not in {"reflect", "organize", "sense-check"} or not stages_data:
        return []
    observe_data = coerce_mapping(stages_data.get("observe"))
    assessments = observe_data.get("assessments", [])
    extras = _observe_assessment_extras(assessments)
    if stage == "organize":
        evidence = _format_assessment_file_evidence(assessments)
        if evidence:
            extras.append(("observe-evidence", evidence))
    return extras


def _relevant_prior_reports(
    stage: str,
    prior_reports: dict[str, str],
    stages_data: dict | None = None,
) -> list[tuple[str, str]]:
    """Return the stage reports that matter for the current stage."""
    wanted = _PRIOR_REPORT_ORDER.get(stage, tuple(prior_reports))
    result = [(name, prior_reports[name]) for name in wanted if name in prior_reports]
    result.extend(_observe_stage_extras(stage, stages_data))
    return result


def _plan_strategist_briefing(plan: dict | None) -> dict | None:
    if not isinstance(plan, dict):
        return None
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    briefing = meta.get("strategist_briefing")
    return briefing if isinstance(briefing, dict) else None


def _parse_strategist_report(report: object) -> dict | None:
    if not isinstance(report, str) or not report.strip():
        return None
    try:
        parsed = json.loads(report)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_strategist_briefing(
    stages_data: dict | None,
    plan: dict | None = None,
) -> dict | None:
    briefing = _plan_strategist_briefing(plan)
    if briefing is not None:
        return briefing
    if not isinstance(stages_data, dict):
        return None
    strategize = coerce_mapping(stages_data.get("strategize"))
    return _parse_strategist_report(strategize.get("report", ""))


def _format_strategize_focus_lines(briefing: dict) -> list[str]:
    lines: list[str] = []
    for entry in briefing.get("focus_dimensions", []) or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        reason = str(entry.get("reason", "")).strip()
        trend = str(entry.get("trend", "")).strip()
        headroom = entry.get("headroom")
        suffix_parts = []
        if trend:
            suffix_parts.append(f"trend={trend}")
        if headroom not in (None, ""):
            suffix_parts.append(f"headroom={headroom}")
        suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
        lines.append(f"- {name}{suffix}: {reason}")
    return lines


def _format_strategize_avoid_lines(briefing: dict) -> list[str]:
    lines: list[str] = []
    for entry in briefing.get("avoid_areas", []) or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip()
        reason = str(entry.get("reason", "")).strip()
        area_type = str(entry.get("type", "")).strip()
        prefix = f"- {name}"
        if area_type:
            prefix += f" [{area_type}]"
        lines.append(f"{prefix}: {reason}")
    return lines


def _section(heading: str, data_lines: list[str], origin: str) -> list[str]:
    """Return one of our headings followed by its data lines, fenced.

    Every strategist-briefing field is model output derived from repository
    history, so it is data. The heading stays outside the fence because it is
    ours; the values cannot start a line of their own.
    """
    if not data_lines:
        return []
    return [heading, fence_lines(data_lines, origin=origin)]


def _format_strategist_for_observe(briefing: dict) -> str:
    sections: list[str] = ["## Strategic Context"]
    guidance = str(briefing.get("observe_guidance", "")).strip()
    sections.extend(_section("", guidance.splitlines(), "strategist_guidance"))
    hotspot_lines: list[str] = []
    for entry in (briefing.get("file_churn_hotspots", []) or [])[:5]:
        if not isinstance(entry, dict):
            continue
        hotspot_lines.append(
            f"- {entry.get('file', '?')}: {entry.get('count', entry.get('resolved_count', 0))} churn "
            f"(detectors: {', '.join(entry.get('detectors', [])[:4])})"
        )
    sections.extend(_section("### File Churn Hotspots", hotspot_lines, "churn_hotspots"))
    return "\n".join(section for section in sections if section)


def _format_strategist_for_reflect(briefing: dict) -> str:
    sections: list[str] = ["## Strategic Constraints"]
    guidance = str(briefing.get("reflect_guidance", "")).strip()
    sections.extend(_section("", guidance.splitlines(), "strategist_guidance"))
    sections.extend(
        _section("### Focus Dimensions", _format_strategize_focus_lines(briefing), "focus_dimensions")
    )
    sections.extend(
        _section("### Avoid Areas", _format_strategize_avoid_lines(briefing), "avoid_areas")
    )
    rework_lines: list[str] = []
    for warning in briefing.get("rework_warnings", []) or []:
        if not isinstance(warning, dict):
            continue
        rework_lines.append(
            f"- {warning.get('dimension', '?')}: {warning.get('resolved', warning.get('resolved_count', 0))} resolved, "
            f"{warning.get('new_open', warning.get('new_open_count', 0))} new open"
        )
    sections.extend(_section("### Rework Warnings", rework_lines, "rework_warnings"))
    return "\n".join(section for section in sections if section)


def _format_strategist_for_organize(briefing: dict) -> str:
    sections: list[str] = ["## Strategic Priorities"]
    guidance = str(briefing.get("organize_guidance", "")).strip()
    sections.extend(_section("", guidance.splitlines(), "strategist_guidance"))
    sections.extend(
        _section("### Prioritize", _format_strategize_focus_lines(briefing), "focus_dimensions")
    )
    sections.extend(
        _section("### Avoid", _format_strategize_avoid_lines(briefing), "avoid_areas")
    )
    return "\n".join(section for section in sections if section)


def _sense_check_rework_lines(briefing: dict) -> list[str]:
    lines: list[str] = []
    for warning in briefing.get("rework_warnings", []) or []:
        if not isinstance(warning, dict):
            continue
        lines.append(
            f"- Rework loop: {warning.get('dimension', '?')} "
            f"({warning.get('resolved', warning.get('resolved_count', 0))} resolved, "
            f"{warning.get('new_open', warning.get('new_open_count', 0))} new open)"
        )
    return lines


def _anti_pattern_lines(briefing: dict) -> list[str]:
    lines: list[str] = []
    for pattern in briefing.get("anti_patterns", []) or []:
        if not isinstance(pattern, dict):
            continue
        description = str(pattern.get("description", "")).strip()
        if description:
            lines.append(f"- {description}")
    return lines


def _format_strategist_for_sense_check(briefing: dict) -> str:
    sections: list[str] = ["## Strategic Flags"]
    guidance = str(briefing.get("sense_check_guidance", "")).strip()
    sections.extend(_section("", guidance.splitlines(), "strategist_guidance"))
    sections.extend(_section("", _sense_check_rework_lines(briefing), "rework_warnings"))
    sections.extend(_section("", _anti_pattern_lines(briefing), "anti_patterns"))
    return "\n".join(section for section in sections if section)


__all__ = [
    "_extract_strategist_briefing",
    "_format_assessment_file_evidence",
    "_format_assessments_table",
    "_format_disposition_table",
    "_format_strategist_for_observe",
    "_format_strategist_for_organize",
    "_format_strategist_for_reflect",
    "_format_strategist_for_sense_check",
    "_format_strategize_avoid_lines",
    "_format_strategize_focus_lines",
    "_relevant_prior_reports",
    "_section",
    "_table_rows",
]
