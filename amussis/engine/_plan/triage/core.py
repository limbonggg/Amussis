"""Whole-plan triage API.

Primary runtime triage orchestration is staged and lives in
``app.commands.plan.triage``. The prompt/data contracts those stages consume
live in :mod:`amussis.engine._plan.triage.prompt` and are re-exported here
through ``engine.plan_triage``.
"""

from __future__ import annotations

from amussis.engine._plan.triage._recurrence import issues_by_dimension
from amussis.engine._plan.triage.parsing import (
    ISSUE_ID_RE,
    extract_issue_citations,
)
from amussis.engine._plan.triage.prompt import (
    TriageInput,
    build_triage_prompt,
    collect_triage_input,
)

def detect_recurring_patterns(
    open_issues: dict[str, dict],
    resolved_issues: dict[str, dict],
) -> dict[str, dict]:
    """Detect dimensions with both resolved AND current open issues.

    Returns ``{dimension: {"open": [ids], "resolved": [ids]}}``.
    A dimension with both resolved and open issues signals a potential
    loop — similar issues recur after previous fixes.
    """
    open_by_dim = issues_by_dimension(open_issues)
    resolved_by_dim = issues_by_dimension(resolved_issues)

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
]
