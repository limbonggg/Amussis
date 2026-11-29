"""Gate helpers for the enrich stage command flow.

Like the organize gates, these refuse by raising so the reason reaches stderr
with a non-zero exit instead of masquerading as progress on stdout.
"""

from __future__ import annotations

from .refusals import refuse_usage
from .stage_policy import require_prerequisite


def _require_organize_stage_for_enrich(stages: dict) -> bool:
    """Gate: organize must be done before enrich."""
    return require_prerequisite(
        stages,
        flow="enrich",
        messages={
            "observe": (
                "  Cannot enrich: observe stage not complete.",
                '  Run: amussis plan triage --stage observe --report "..."',
            ),
            "reflect": (
                "  Cannot enrich: reflect stage not complete.",
                '  Run: amussis plan triage --stage reflect --report "..."',
            ),
            "organize": (
                "  Cannot enrich: organize stage not complete.",
                '  Run: amussis plan triage --stage organize --report "..."',
            ),
        },
    )


def _enrich_report_or_error(report: str | None) -> str:
    """Return the enrich report, or refuse on a missing/too-short one."""
    if not report:
        raise refuse_usage(
            "--report is required for --stage enrich.\n"
            "  Summarize the enrichment work you did:\n"
            "  - Which clusters did you add detail/refs to?\n"
            "  - Are steps specific enough for an executor with zero context?\n"
            "  - Did you link issue_refs so steps auto-complete on resolve?"
        )
    if len(report) < 100:
        raise refuse_usage(
            f"Report too short: {len(report)} chars (minimum 100).\n"
            "  Explain what enrichment you did and why steps are executor-ready."
        )
    return report


__all__ = ["_enrich_report_or_error", "_require_organize_stage_for_enrich"]
