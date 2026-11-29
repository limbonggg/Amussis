"""Strategize stage confirmation handler.

The strategize stage auto-confirms on record (to avoid breaking downstream
dependency checks).  This handler allows an explicit re-confirmation with
attestation, overwriting the auto-confirmed marker with a human-reviewed one.
"""

from __future__ import annotations

import argparse

from amussis.base.output.terminal import colorize, safe_display
from amussis.base.output.user_message import print_user_message

from .basic import MIN_ATTESTATION_LEN
from .shared import (
    StageConfirmationRequest,
    finalize_stage_confirmation,
)
from ..validation.refusals import refuse_blocked
from ..services import TriageServices, default_triage_services
from amussis.engine._plan.triage.stages.records import TriageStages
from amussis.base.coercions import coerce_mapping
from ..diagnostics import Diagnostic


def _validate_strategize_attestation(
    attestation: str,
    stage: str,
    *,
    dimensions: list[str] | None = None,
    score_trend: str | None = None,
    **_kwargs,
) -> Diagnostic | None:
    """Attestation must reference at least one dimension or the score trend."""
    text = attestation.lower()
    # Check score trend reference
    if score_trend and score_trend.lower() in text:
        return None
    # Check dimension references
    if dimensions:
        for dim in dimensions:
            if dim.lower().replace("_", " ") in text or dim.lower() in text:
                return None
    hints = []
    if dimensions:
        hints.append(f"dimensions: {', '.join(dimensions[:6])}")
    if score_trend:
        hints.append(f"score trend: {score_trend}")
    return Diagnostic.from_template(
        "Attestation must reference at least one focus dimension or the score trend.\n"
        "  Valid references: {hints}",
        hints="; ".join(hints),
    )


def confirm_strategize(
    args: argparse.Namespace,
    plan: dict,
    stages: TriageStages,
    attestation: str | None,
    *,
    services: TriageServices | None = None,
) -> None:
    """Allow explicit re-confirmation of the strategize stage with attestation."""
    resolved_services = services or default_triage_services()

    strat = stages.get("strategize")
    if not isinstance(strat, dict):
        raise refuse_blocked(
            "Cannot confirm: strategize stage not recorded.\n"
            '  Run: amussis plan triage --stage strategize --report "{...}"'
        )
    # Re-confirming a stage that already carries a human attestation is a
    # no-op, not a refusal: the same command cannot make it clearer, and
    # exiting non-zero here would read as a failure to a caller that has
    # nothing left to fix.
    if strat.get("confirmed_at") and strat.get("confirmed_text", "") != "auto-confirmed":
        print(colorize("  Strategize stage already confirmed with attestation.", "green"))
        return
    briefing = coerce_mapping(plan.get("epic_triage_meta")).get("strategist_briefing", {})
    focus_dims = [
        str(entry.get("name", "")).strip()
        for entry in briefing.get("focus_dimensions", [])
        if isinstance(entry, dict) and str(entry.get("name", "")).strip()
    ]
    score_trend = briefing.get("score_trend", "stable")

    print(colorize("  Stage: STRATEGIZE — Big-picture cross-cycle analysis", "bold"))
    print(colorize("  " + "-" * 53, "dim"))
    print(colorize(f"  Score trend: {safe_display(score_trend, limit=0)}", "dim"))
    print(colorize(f"  Debt trend: {safe_display(briefing.get('debt_trend', 'stable'), limit=0)}", "dim"))
    if focus_dims:
        print(colorize(f"  Focus dimensions: {', '.join(safe_display(dim, limit=0) for dim in focus_dims)}", "dim"))

    finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=StageConfirmationRequest(
            stage="strategize",
            attestation=attestation,
            min_attestation_len=MIN_ATTESTATION_LEN,
            command_hint='amussis plan triage --confirm strategize --attestation "I have reviewed the strategic analysis..."',
            validation_stage="strategize",
            validate_attestation_fn=_validate_strategize_attestation,
            validation_kwargs={"dimensions": focus_dims, "score_trend": score_trend},
            log_action="triage_confirm_strategize",
        ),
        services=resolved_services,
    )
    print_user_message(
        "Hey -- strategize is confirmed with attestation. Run "
        "`amussis plan triage --stage observe --report \"...\"` next."
    )


__all__ = ["confirm_strategize"]
