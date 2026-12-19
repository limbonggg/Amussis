"""Result rendering helpers for review import flows."""

from __future__ import annotations

import amussis.intelligence.narrative.core as narrative_core
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.app.output import dimensions as reporting_dimensions
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.output.terminal import colorize, safe_display
from amussis.intelligence.narrative.core import NarrativeContext

from .output import (
    print_assessments_summary,
    print_open_review_summary,
    print_review_import_scores_and_integrity,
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
    scorecard_subjective_at_target_fn,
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
    print(
        colorize(
            f"  +{issue_count} new issue{'s' if issue_count != 1 else ''} "
            f"(review issues), "
            f"{diff['auto_resolved']} resolved, "
            f"{diff['reopened']} reopened",
            "dim",
        )
    )
    quarantined = diff.get("quarantined")
    if quarantined:
        print(
            colorize(
                f"  {quarantined} unreported finding(s) quarantined (held, not "
                "fixed — reopen or re-import with --resolve-missing to confirm)",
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
    at_target = print_review_import_scores_and_integrity(
        state,
        config,
        target_strict_score_from_config_fn=target_strict_score_from_config,
        subjective_at_target_fn=scorecard_subjective_at_target_fn,
        subjective_rerun_command_fn=reporting_dimensions.subjective_rerun_command,
        colorize_fn=colorize,
    )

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
                "subjective_at_target": [
                    {"dimension": entry["name"], "score": entry["score"]}
                    for entry in at_target
                ],
                "assessment_import": {
                    "mode": assessment_policy.mode,
                    "trusted": bool(assessment_policy.trusted),
                    "reason": assessment_policy.reason,
                },
                "narrative": narrative,
            }
        )


__all__ = ["report_review_import_outcome"]
