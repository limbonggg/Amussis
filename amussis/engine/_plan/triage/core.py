"""Whole-plan triage API.

Primary runtime triage orchestration is staged and lives in
``app.commands.plan.triage``. The prompt/data contracts those stages consume
live in :mod:`amussis.engine._plan.triage.prompt` and are re-exported here
through ``engine.plan_triage``.
"""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping

from amussis.engine._plan.triage.parsing import (
    ISSUE_ID_RE,
    extract_issue_citations,
)
from amussis.engine._plan.triage.prompt import (
    TriageInput,
    build_triage_prompt,
    collect_triage_input,
)

def last_real_review_timestamp(state: dict) -> str | None:
    """ISO timestamp of most recent genuine review import (not manual override/scan reset)."""
    real_modes = {"holistic", "per_file", "trusted_internal", "attested_external"}
    audit = state.get("assessment_import_audit", [])
    if isinstance(audit, list):
        for entry in reversed(audit):
            if isinstance(entry, dict) and entry.get("mode") in real_modes:
                ts = entry.get("timestamp")
                if ts:
                    return str(ts)
    holistic = (coerce_mapping(state.get("review_cache"))).get("holistic")
    if isinstance(holistic, dict):
        return holistic.get("reviewed_at")
    return None

def detect_recurring_patterns(
    open_issues: dict[str, dict],
    resolved_issues: dict[str, dict],
) -> dict[str, dict]:
    """Detect dimensions with both resolved AND current open issues.

    Returns ``{dimension: {"open": [ids], "resolved": [ids]}}``.
    A dimension with both resolved and open issues signals a potential
    loop — similar issues recur after previous fixes.
    """

    def _dimension(finding: dict) -> str:
        detail = coerce_mapping(finding.get("detail"))
        if isinstance(detail, dict):
            return detail.get("dimension", "")
        return ""

    open_by_dim: dict[str, list[str]] = {}
    for fid, finding in open_issues.items():
        dim = _dimension(finding)
        if dim:
            open_by_dim.setdefault(dim, []).append(fid)

    resolved_by_dim: dict[str, list[str]] = {}
    for fid, finding in resolved_issues.items():
        dim = _dimension(finding)
        if dim:
            resolved_by_dim.setdefault(dim, []).append(fid)

    recurring: dict[str, dict] = {}
    for dim in set(open_by_dim) & set(resolved_by_dim):
        recurring[dim] = {
            "open": open_by_dim[dim],
            "resolved": resolved_by_dim[dim],
        }
    return recurring

__all__ = [
    "ISSUE_ID_RE",
    "TriageInput",
    "build_triage_prompt",
    "collect_triage_input",
    "detect_recurring_patterns",
    "extract_issue_citations",
    "last_real_review_timestamp",
]
