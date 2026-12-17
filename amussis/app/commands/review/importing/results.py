"""Result rendering helpers for review import flows."""

from __future__ import annotations

import amussis.intelligence.narrative.core as narrative_core
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.base.config import ConfigView
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.assessment_modes import assessment_provenance_label
from amussis.intelligence.narrative.core import NarrativeContext

from .output import (
    print_assessments_summary,
    print_open_review_summary,
    print_skipped_validation_details,
)


def report_review_import_outcome(
    *,
    state: dict,
    lang_name: str,
    config: ConfigView | None,
    diff: dict,
    prev,
    label: str,
    provisional_count: int,
    assessment_policy,
    write_query_artifact: bool = True,
    read_only: bool = False,
) -> None:
    """Render review import output and, unless previewing, refresh query.json.

    ``write_query_artifact=False`` keeps a ``--dry-run`` preview from replacing
    the prepare packet the evidence join was read from: the rendering is the
    same, only the artifact write is skipped. ``read_only`` keeps the preview's
    plan reads from preserving pre-repair copies.
    """
    narrative = narrative_core.compute_narrative(
        state,
        NarrativeContext(lang=lang_name, command="review"),
    )

    print(colorize(f"\n  {label} imported:", "bold"))
    issue_count = int(diff.get("new", 0) or 0)
    auto_resolved = int(diff.get("auto_resolved", 0) or 0)
    operator_resolved = int(diff.get("operator_resolved", 0) or 0)
    reopened = int(diff.get("reopened", 0) or 0)
    summary = (
        f"  +{issue_count} new issue{'s' if issue_count != 1 else ''} "
        f"(review issues), "
        f"{auto_resolved} resolved, "
    )
    if operator_resolved:
        summary += f"{operator_resolved} operator-resolved, "
    summary += f"{reopened} reopened"
    print(colorize(summary, "dim"))
    if operator_resolved:
        print(
            colorize(
                f"  {operator_resolved} omitted finding(s) fixed on operator "
                "confirmation via --resolve-missing (unverified, not "
                "scan-verified)",
                "yellow",
            )
        )
    quarantined = diff.get("quarantined")
    if quarantined:
        print(
            colorize(
                f"  {quarantined} unreported finding(s) quarantined (held, not "
                'fixed — reopen or re-import with --resolve-missing --attest '
                '"..." to confirm)',
                "yellow",
            )
        )
    assessment_deltas = diff.get("assessment_deltas")
    if isinstance(assessment_deltas, dict) and assessment_deltas:
        print(colorize("  Assessment deltas (prev -> now):", "dim"))
        for _dim in sorted(assessment_deltas):
            _entry = assessment_deltas[_dim]
            if not isinstance(_entry, dict):
                continue
            _prev = _entry.get("prev_score")
            _score = _entry.get("score")
            _delta = _entry.get("delta")
            if _prev is None:
                print(colorize(f"    {_dim}: {_score} (first verdict)", "dim"))
            else:
                print(
                    colorize(
                        f"    {_dim}: {_prev} -> {_score} ({_delta:+})",
                        "dim",
                    )
                )
    from amussis.intelligence.review.importing.assessments import (
        stale_weighted_share,
    )

    _stale_share = stale_weighted_share(state.get("subjective_assessments"), {})
    if _stale_share is not None and _stale_share > 0:
        print(
            colorize(
                f"  Stale-weighted share: {_stale_share:.0%} of assessed "
                "weight needs review refresh",
                "yellow",
            )
        )
    if provisional_count > 0:
        print(
            colorize(
                "  WARNING: manual override assessments are provisional and "
                "expire at the second scan after this import unless replaced "
                "by a trusted review path (see skill doc for options).",
                "yellow",
            )
        )
    print_skipped_validation_details(diff, colorize_fn=colorize)
    _warnings = diff.get("warnings")
    if isinstance(_warnings, list) and _warnings:
        for _warning in _warnings:
            print(
                colorize(
                    f"  Warning: {safe_display(_warning, limit=0)}", "yellow"
                )
            )
    print_assessments_summary(state, colorize_fn=colorize)
    next_command = print_open_review_summary(
        state,
        colorize_fn=colorize,
    )
    show_score_with_plan_context(state, prev, read_only=read_only)

    print(
        colorize(
            f"  Next command to improve subjective scores: `{next_command}`",
            "dim",
        )
    )
    if write_query_artifact:
        write_query(
            {
                "command": "review",
                "action": "import",
                "mode": "holistic",
                "diff": diff,
                "next_command": next_command,
                "assessment_import": {
                    "mode": assessment_policy.mode,
                    "provenance_label": (
                        getattr(assessment_policy, "provenance_label", "")
                        or assessment_provenance_label(
                            getattr(assessment_policy, "mode", None)
                        )
                    ),
                    "trusted": bool(assessment_policy.trusted),
                    "reason": assessment_policy.reason,
                },
                "narrative": narrative,
            }
        )


__all__ = ["report_review_import_outcome"]
