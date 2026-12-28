"""Score and diff summary output for scan command."""

from __future__ import annotations

import logging
from typing import Any

from amussis import state as state_mod
import amussis.state_scoring as scoring_mod
from amussis.app.commands.helpers.queue_progress import (
    format_partial_baseline_note,
    plan_scores_qualification,
)
from amussis.app.commands.helpers.score_update import (
    is_score_confidence_reduced,
    print_strict_target_nudge,
    score_evidence_qualifiers,
)
from amussis.base.output.terminal import format_score_delta
from amussis.base.rounding import display_score
from amussis.app.output import presentation as presentation_mod
from amussis.app.commands.scan.reporting.agent_context import is_agent_environment
from amussis.app.commands.scan.reporting.attribution import show_score_attribution
from amussis.app.commands.scan.reporting.unscored_callout import (  # noqa: F401
    _subjective_score_composition,
    _subjective_unscored_counts,
    _unscored_subjective_callout,
    _unscored_subjective_message,
)
from amussis.app.commands.helpers.subjective import BLIND_PACKET_POINTER
from amussis.app.commands.helpers.rendering import format_strict_target_progress
from amussis.intelligence.narrative.signals import (
    count_blocking_open,
    scoped_issues,
)
from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize
from amussis.engine.concerns import generate_concerns
from amussis.engine.state_api import partial_scope_qualification
from amussis.state_io import StateModel
from amussis.state_score_snapshot import (
    incomplete_scope_qualification,
    measured_score_snapshot,
)

logger = logging.getLogger(__name__)


def _consecutive_subjective_integrity_status(
    state: StateModel, status: str
) -> int:
    """Return consecutive trailing scans with the given subjective-integrity status."""
    history: object = state.get("scan_history", [])
    if not isinstance(history, list):
        return 0

    streak = 0
    for entry in reversed(history):
        if not isinstance(entry, dict):
            break
        integrity = entry.get("subjective_integrity")
        if not isinstance(integrity, dict):
            break
        if integrity.get("status") != status:
            break
        streak += 1
    return streak


def _score_delta_suffix(delta: float) -> str:
    if delta == 0:
        return ""
    sign = "+" if delta > 0 else ""
    return f" ({sign}{delta:.1f})"


def _print_reveal_target(
    state: StateModel, target_strict: float, new_strict: float
) -> None:
    target_gap = round(target_strict - new_strict, 1)
    if target_gap > 0:
        print(
            colorize(f"  Target:     {target_strict:.1f} (+{target_gap:.1f} to go)", "dim")
        )
    elif is_score_confidence_reduced(state) or count_blocking_open(
        scoped_issues(state)
    ):
        print(colorize(f"  Target:     {target_strict:.1f}", "dim"))
    else:
        print(colorize(f"  Target:     {target_strict:.1f} — reached!", "green"))


def _show_score_reveal(
    state: StateModel,
    new: state_mod.ScoreSnapshot,
    *,
    target_strict: float | None = None,
) -> None:
    """Show before/after score comparison when a queue cycle just completed.

    This fires when the plan had ``plan_start_scores`` and the queue was empty
    at scan time (i.e. the reconcile block cleared plan_start_scores).  We detect
    this by checking the plan *before* the clear happened — since merge_scan_results
    clears it, we peek at the ``_last_score_reveal`` stash it leaves behind.
    """
    plan_start = state.pop("_plan_start_scores_for_reveal", None)
    if not isinstance(plan_start, dict):
        return
    old_strict = coerce_percent(plan_start.get("strict"))
    if old_strict is None:
        return
    new_strict = display_score(float(new.strict or 0))
    old_strict = display_score(old_strict)
    delta = round(new_strict - old_strict, 1)

    bar = "=" * 50
    print(colorize(f"  {bar}", "cyan"))
    print(colorize("  SCORE UPDATE — Queue cycle complete!", "bold"))
    print(colorize(f"  Plan-start: strict {old_strict:.1f}/100", "dim"))
    qualification = plan_scores_qualification(plan_start)
    if qualification:
        print(colorize(format_partial_baseline_note(qualification), "yellow"))
    print(
        colorize(
            f"  Updated:    strict {new_strict:.1f}/100"
            f"{_score_delta_suffix(delta)}",
            "cyan",
        )
    )
    if target_strict is not None:
        _print_reveal_target(state, target_strict, new_strict)
    print(colorize(f"  {bar}", "cyan"))


def show_diff_summary(diff: dict[str, Any]) -> None:
    """Print the +new / -resolved / reopened one-liner."""
    diff_parts = []
    if diff["new"]:
        diff_parts.append(colorize(f"+{diff['new']} new", "yellow"))
    if diff["auto_resolved"]:
        diff_parts.append(colorize(f"-{diff['auto_resolved']} resolved", "green"))
    if diff["reopened"]:
        diff_parts.append(colorize(f"↻{diff['reopened']} reopened", "red"))
    if diff_parts:
        print(f"  {' · '.join(diff_parts)}")
    else:
        print(colorize("  No changes since last scan", "dim"))
    if diff.get("suspect_detectors"):
        print(
            colorize(
                "  ⚠ Skipped auto-resolve for: "
                f"{', '.join(diff['suspect_detectors'])} (returned 0 — likely transient)",
                "yellow",
            )
        )
        print(
            colorize(
                "    ↳ Rerun a full scan with the tool available. "
                "`scan --force-resolve` does not bypass unconfirmed detector "
                "coverage: the finding stays OPEN until a confirmed detector "
                "runs and its absence is observed. If the detector confirms "
                "on rerun, the absence auto-resolves it as usual.",
                "dim",
            )
        )


def _has_complete_scores(new: state_mod.ScoreSnapshot) -> bool:
    return not (
        new.overall is None
        or new.objective is None
        or new.strict is None
        or new.verified is None
    )


def _print_score_guide(state: StateModel) -> None:
    """Print the score guide for the run this state describes.

    The guide used to assert a fixed ``25% mechanical + 75% subjective``
    split that the engine does not implement: the pools are dynamic, and a
    project with no assessed subjective dimension scores 100% mechanical. The
    split now comes from the same breakdown the live ``Score recipe`` line
    prints, so the guide cannot contradict the run it explains.
    """
    print(colorize("  Score guide:", "dim"))
    for line in presentation_mod.score_guide_lines(state, scoring_mod=scoring_mod):
        print(colorize(f"    {line}", "dim"))


def _print_subjective_integrity_warning(
    state: StateModel,
    integrity: dict[str, Any],
) -> None:
    status = integrity.get("status")
    matched_count = int(integrity.get("matched_count", 0) or 0)
    if status == "penalized":
        print(
            colorize(
                "  ⚠ Subjective integrity: "
                f"{matched_count} target-matched dimensions were reset to 0.0 "
                "(target-matched).",
                "red",
            )
        )
        print(colorize("    " + BLIND_PACKET_POINTER, "dim"))
        print(
            colorize(
                "    See docs/SKILL.md for the workflow.",
                "dim",
            )
        )
        streak = _consecutive_subjective_integrity_status(state, "penalized")
        if streak < 2:
            return
        print(
            colorize(
                "    Repeated penalty across scans. Use a blind, isolated reviewer "
                "and re-import before trusting subjective scores.",
                "yellow",
            )
        )
        return

    if status != "warn":
        return
    print(
        colorize(
            "  ⚠ Subjective integrity: "
            f"{matched_count} dimension matched the target "
            "(near target). Re-review recommended.",
            "yellow",
        )
    )
    streak = _consecutive_subjective_integrity_status(state, "warn")
    if streak < 2:
        return
    print(
        colorize(
            "    This warning has repeated. Prefer "
            "`amussis review --prepare` and run a trusted review "
            "(see skill doc for options).",
            "yellow",
        )
    )


def _print_score_quartet(
    new: state_mod.ScoreSnapshot,
    previous: state_mod.ScoreSnapshot,
    non_comparable_reason: str | None,
) -> None:
    """Print the four-score comparison line with deltas."""
    overall_delta_str, overall_color = format_score_delta(
        new.overall, previous.overall
    )
    objective_delta_str, objective_color = format_score_delta(
        new.objective, previous.objective
    )
    strict_delta_str, strict_color = format_score_delta(new.strict, previous.strict)
    verified_delta_str, verified_color = format_score_delta(
        new.verified, previous.verified
    )
    print(
        "  Scores: "
        + colorize(
            f"strict {display_score(new.strict):.1f}/100{strict_delta_str}",
            strict_color,
        )
        + colorize(
            f"  overall {display_score(new.overall):.1f}/100{overall_delta_str}",
            overall_color,
        )
        + colorize(
            f"  objective {display_score(new.objective):.1f}/100{objective_delta_str}",
            objective_color,
        )
        + colorize(
            f"  verified {display_score(new.verified):.1f}/100{verified_delta_str}",
            verified_color,
        )
    )
    if isinstance(non_comparable_reason, str) and non_comparable_reason.strip():
        print(colorize(f"  Δ non-comparable: {non_comparable_reason.strip()}", "yellow"))


def _print_wontfix_gap(
    wontfix: int,
    gap: float,
) -> None:
    """Print a yellow warning when the overall-vs-strict gap is significant."""
    if gap >= 5 and wontfix >= 10:
        print(
            colorize(
                f"  ⚠ {gap:.1f}-point gap between overall and strict — "
                f"{wontfix} wontfix items represent hidden debt",
                "yellow",
            )
        )


def _print_score_legend(
    state: StateModel,
    gap: float,
) -> None:
    """Show the score guide on first scan, large gap, or agent environments."""
    scan_count = state.get("scan_count", 0)
    if scan_count <= 1 or gap > 10 or is_agent_environment():
        _print_score_guide(state)


def _print_integrity_warnings(state: StateModel) -> None:
    """Print subjective-integrity warnings when present."""
    integrity = coerce_mapping(state.get("subjective_integrity"))
    if isinstance(integrity, dict):
        _print_subjective_integrity_warning(state, integrity)


def _has_previous_score(
    prev_overall: float | None,
    prev_objective: float | None,
    prev_strict: float | None,
    prev_verified: float | None,
) -> bool:
    return any(
        prev is not None
        for prev in (prev_overall, prev_objective, prev_strict, prev_verified)
    )


def _print_unavailable_scores(
    qualification: str | None, non_comparable_reason: str | None
) -> None:
    print(
        colorize(
            "  Scores unavailable — run a full scan with language detectors enabled.",
            "yellow",
        )
    )
    if qualification:
        print(colorize(f"  Partial scope: {qualification}.", "yellow"))
    if non_comparable_reason:
        print(
            colorize(f"  Δ non-comparable: {non_comparable_reason.strip()}", "yellow")
        )


def _resolve_display_snapshot(
    state: StateModel,
    *,
    prev_overall: float | None,
    prev_objective: float | None,
    prev_strict: float | None,
    prev_verified: float | None,
    non_comparable_reason: str | None,
) -> state_mod.ScoreSnapshot | None:
    """Return the snapshot to display, or None after printing unavailability."""
    new = measured_score_snapshot(state)
    if _has_complete_scores(new):
        return new
    qualification = incomplete_scope_qualification(state)
    # A delta against a previous scan is still reportable from the raw
    # stored tuple when that tuple is complete, a previous score exists
    # to compare against, and the abstention is not the incomplete-only
    # one: the non-comparability reason is exactly what the reader needs
    # beside the numbers. Without a previous score (or with only
    # incomplete potentials) the stored tuple stays unprinted.
    raw = state_mod.score_snapshot(state)
    has_prev = _has_previous_score(
        prev_overall, prev_objective, prev_strict, prev_verified
    )
    if (
        qualification is None
        and non_comparable_reason
        and has_prev
        and _has_complete_scores(raw)
    ):
        return raw
    _print_unavailable_scores(qualification, non_comparable_reason)
    return None


def _print_existing_qualification(state: StateModel) -> None:
    qualifiers = score_evidence_qualifiers(state)
    if qualifiers:
        print(colorize("  Evidence: " + " · ".join(qualifiers), "dim"))
    # Display only: the incomplete-only control-flow branch above keeps
    # its narrower reading; here the mixed-state helper also names
    # fully-abstained dimensions.
    qualification = incomplete_scope_qualification(
        state
    ) or partial_scope_qualification(state)
    if qualification:
        print(colorize(f"  Partial scope: {qualification}.", "yellow"))


def _print_target_progress_for_scan(
    state: StateModel,
    current_strict: float,
    target_strict: float,
) -> None:
    blocking_open = count_blocking_open(scoped_issues(state))
    if not blocking_open:
        print_strict_target_nudge(
            current_strict,
            target_strict,
            show_next=False,
            score_confidence_reduced=is_score_confidence_reduced(state),
        )
        return
    if is_score_confidence_reduced(state):
        show_strict_target_progress({"blocking_open": blocking_open})
        print_strict_target_nudge(
            current_strict,
            target_strict,
            show_next=False,
            score_confidence_reduced=True,
        )
        return
    show_strict_target_progress(
        {
            "target": target_strict,
            "current": current_strict,
            "blocking_open": blocking_open,
        }
    )


def show_score_delta(
    state: StateModel,
    prev_overall: float | None,
    prev_objective: float | None,
    prev_strict: float | None,
    prev_verified: float | None = None,
    non_comparable_reason: str | None = None,
    *,
    target_strict: float | None = None,
) -> None:
    """Print the canonical score quartet with deltas."""
    stats = state["stats"]
    new = _resolve_display_snapshot(
        state,
        prev_overall=prev_overall,
        prev_objective=prev_objective,
        prev_strict=prev_strict,
        prev_verified=prev_verified,
        non_comparable_reason=non_comparable_reason,
    )
    if new is None:
        return

    _show_score_reveal(state, new, target_strict=target_strict)

    previous = state_mod.ScoreSnapshot(
        prev_overall, prev_objective, prev_strict, prev_verified
    )
    _print_score_quartet(new, previous, non_comparable_reason)
    _print_existing_qualification(state)
    show_score_attribution(state)

    _unscored_subjective_callout(state)

    gap = (new.overall or 0) - (new.strict or 0)
    _print_wontfix_gap(stats.get("wontfix", 0), gap)
    _print_score_legend(state, gap)

    if target_strict is not None and new.strict is not None:
        _print_target_progress_for_scan(state, new.strict, target_strict)

    _print_integrity_warnings(state)


def show_concern_count(state: StateModel, lang_name: str | None = None) -> None:
    """Print concern count if any exist."""
    try:
        concerns = generate_concerns(state)
        if concerns:
            print(
                colorize(
                    f"  {len(concerns)} potential design concern{'s' if len(concerns) != 1 else ''}"
                    " (run `show concerns` to view)",
                    "cyan",
                )
            )
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        log_best_effort_failure(logger, "generate best-effort concern summary", exc)


def show_strict_target_progress(
    strict_target: dict[str, Any] | None,
) -> tuple[float | None, float | None]:
    """Print strict target progress lines and return (target, gap)."""
    lines, target, gap = format_strict_target_progress(strict_target)
    for message, style in lines:
        print(colorize(message, style))
    return target, gap


__all__ = ["show_concern_count", "show_diff_summary", "show_score_delta", "show_strict_target_progress"]
