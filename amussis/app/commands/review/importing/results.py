"""Result rendering helpers for review import flows."""

from __future__ import annotations

from typing import Any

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


def _print_import_header(label: str, diff: dict) -> None:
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


def _print_quarantined_warning(diff: dict) -> None:
    quarantined = diff.get("quarantined")
    if quarantined:
        print(
            colorize(
                f"  {quarantined} unreported finding(s) quarantined (held, not "
                "fixed — reopen or re-import with --resolve-missing to confirm)",
                "yellow",
            )
        )


def _print_assessment_delta_entry(dim: str, entry: object) -> None:
    if not isinstance(entry, dict):
        return
    prev = entry.get("prev_score")
    score = entry.get("score")
    delta = entry.get("delta")
    if prev is None:
        print(colorize(f"    {dim}: {score} (first verdict)", "dim"))
        return
    print(colorize(f"    {dim}: {prev} -> {score} ({delta:+})", "dim"))


def _print_assessment_deltas(assessment_deltas: object) -> None:
    if not isinstance(assessment_deltas, dict) or not assessment_deltas:
        return
    print(colorize("  Assessment deltas (prev -> now):", "dim"))
    for dim in sorted(assessment_deltas):
        _print_assessment_delta_entry(dim, assessment_deltas[dim])


def _print_stale_share_warning(state: dict) -> None:
    from amussis.intelligence.review.importing.assessments import (
        stale_weighted_share,
    )

    stale_share = stale_weighted_share(state.get("subjective_assessments"), {})
    if stale_share is not None and stale_share > 0:
        print(
            colorize(
                f"  Stale-weighted share: {stale_share:.0%} of assessed "
                "weight needs review refresh",
                "yellow",
            )
        )


def _print_provisional_override_warning(provisional_count: int) -> None:
    if provisional_count > 0:
        print(
            colorize(
                "  WARNING: manual override assessments are provisional and "
                "expire at the second scan after this import unless replaced "
                "by a trusted review path (see skill doc for options).",
                "yellow",
            )
        )


def _print_import_validation_warnings(diff: dict) -> None:
    print_skipped_validation_details(diff, colorize_fn=colorize)
    warnings = diff.get("warnings")
    if isinstance(warnings, list) and warnings:
        for warning in warnings:
            print(
                colorize(
                    f"  Warning: {safe_display(warning, limit=0)}", "yellow"
                )
            )


def _review_import_query_payload(
    *,
    diff: dict,
    next_command: Any,
    at_target: list[dict],
    assessment_policy: Any,
    narrative: Any,
) -> dict:
    return {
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

    _print_import_header(label, diff)
    _print_quarantined_warning(diff)
    _print_assessment_deltas(diff.get("assessment_deltas"))
    _print_stale_share_warning(state)
    _print_provisional_override_warning(provisional_count)
    _print_import_validation_warnings(diff)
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
            _review_import_query_payload(
                diff=diff,
                next_command=next_command,
                at_target=at_target,
                assessment_policy=assessment_policy,
                narrative=narrative,
            )
        )


__all__ = ["report_review_import_outcome"]
