"""Terminal rendering flow for the status command."""

from __future__ import annotations

import argparse
import logging
from datetime import UTC
from datetime import datetime as _dt

from amussis.app.commands.helpers.guardrails import (
    print_triage_guardrail_info,
    print_triage_state_line,
)
from amussis.app.commands.helpers.certification import (
    evaluate_command_certification,
    render_status_certification_line,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.score_update import is_score_confidence_reduced
from amussis.app.commands.helpers.queue_progress import (
    ScoreDisplayMode,
    format_queue_block,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    plan_start_qualification,
    print_frozen_score_with_queue_context,
    print_objective_drained_banner,
    score_display_mode,
)
from amussis.app.commands.next.render_nudges import render_uncommitted_reminder
from amussis.app.output import dimensions as reporting_dimensions_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_tool_staleness
from amussis.engine.scorecard.projection import scorecard_dimensions_payload
from amussis.engine.work_queue import queue_context
from amussis.engine.plan_state import load_plan
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.intelligence.narrative.review_staleness import (
    describe_review_staleness,
    review_staleness,
)
from amussis.state_io import StateModel
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot, suppression_metrics

from .render import (
    StatusQueryRequest,
    print_open_scope_breakdown,
    print_scan_completeness,
    print_scan_metrics,
    score_summary_lines,
    show_agent_plan,
    show_dimension_table,
    show_focus_suggestion,
    show_ignore_summary,
    show_review_summary,
    show_structural_areas,
    show_subjective_followup,
    show_tier_progress_table,
    write_status_query,
)

_logger = logging.getLogger(__name__)


def _print_status_warnings(
    state: dict,
    *,
    config_warning: str | None = None,
) -> None:
    if config_warning:
        print(colorize(f"  {config_warning}", "yellow"))
    tool_warning = check_tool_staleness(state)
    if tool_warning:
        print(colorize(f"  {tool_warning}", "yellow"))


def _active_plan(plan: dict) -> dict | None:
    """Return the plan when it has an ordered queue worth describing.

    This answers a presentation question ("is there an ordered plan to render a
    progress block for?"), NOT "what is the queue".  The queue is a property of
    ``(state, plan)`` and must be built from the loaded plan -- ``next`` builds
    it that way, and nulling the plan here made ``status`` pick a different
    lifecycle phase, queue size and objective backlog for the same files.
    """
    return plan if (plan.get("queue_order") or plan.get("clusters")) else None


def _build_status_context(
    args: argparse.Namespace,
    *,
    state: dict,
    config: ConfigView,
    target_strict_score: float,
    certification: object | None = None,
) -> tuple[dict, object, dict, list[str]]:
    lang = resolve_lang(args)
    lang_name = lang.name if lang else None
    plan = load_plan()
    active_plan = _active_plan(plan)
    narrative = compute_narrative(
        state,
        context=NarrativeContext(
            lang=lang_name,
            command="status",
            plan=active_plan,
            config=config,
            certification=certification,
        ),
    )
    queue_ctx = queue_context(
        state,
        config=config,
        plan=plan,
        target_strict=target_strict_score,
    )
    ignores = config.ignore
    return plan, queue_ctx, narrative, ignores


def _show_status_progress(
    *,
    state: dict,
    dim_scores: dict,
    by_tier: dict,
    objective_backlog: int,
    plan: dict | None,
    target_strict_score: float,
) -> None:
    if dim_scores:
        show_dimension_table(state, dim_scores, objective_backlog=objective_backlog)
        reporting_dimensions_mod.show_score_model_breakdown(state, dim_scores=dim_scores)
        show_focus_suggestion(dim_scores, state, plan=plan)
        show_subjective_followup(
            state,
            dim_scores,
            target_strict_score=target_strict_score,
            objective_backlog=objective_backlog,
        )
        return
    show_tier_progress_table(by_tier)


def _print_review_staleness(state: StateModel, config: ConfigView) -> None:
    """Print the measured age of the review on record, not the threshold.

    The threshold is only meaningful next to a real age: printing the configured
    value alone claimed a 7-day-old review whenever the limit was 7 days.
    """
    snapshot = review_staleness(state, config)
    label = describe_review_staleness(snapshot, _dt.now(UTC))
    if label is None:
        label = f"no review on record (threshold {snapshot.threshold_days} days)"
    print(colorize(f"  Review staleness: {label}", "dim"))


def print_score_section(
    state: StateModel,
    scores: ScoreSnapshot,
    plan: dict,
    target_strict_score: float | None,
    ctx: object | None = None,
    *,
    strict_target: dict | None = None,
):
    """Print score header using live or frozen plan-start mode."""
    plan_start_strict = get_plan_start_strict(plan)
    breakdown = None
    try:
        breakdown = plan_aware_queue_breakdown(
            state, plan, context=ctx, focus=(plan or {}).get("active_cluster")
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        _logger.debug("Plan-aware queue count failed: %s", exc)

    mode = score_display_mode(breakdown, plan_start_strict)
    if mode is ScoreDisplayMode.FROZEN:
        print_frozen_score_with_queue_context(
            breakdown,
            frozen_strict=plan_start_strict,
            live_score=scores.strict,
            frozen_qualification=plan_start_qualification(plan),
        )
    else:
        for line, style in score_summary_lines(
            overall_score=scores.overall,
            objective_score=scores.objective,
            strict_score=scores.strict,
            verified_strict_score=scores.verified,
            target_strict=target_strict_score,
            score_confidence_reduced=is_score_confidence_reduced(state),
            strict_target=strict_target,
        ):
            print(colorize(line, style))
        try:
            from amussis.app.commands.status.sparkline import (
                extract_strict_trend,
                format_sparkline,
            )
            from amussis.state_ops import load_progression

            spark = format_sparkline(extract_strict_trend(load_progression()))
            if spark:
                print(colorize(f"  {spark}", "dim"))
        except Exception:
            _logger.debug("Sparkline rendering failed", exc_info=True)
        if breakdown is not None and breakdown.queue_total > 0:
            block = format_queue_block(breakdown)
            for text, style in block:
                print(colorize(text, style))
        if mode is ScoreDisplayMode.PHASE_TRANSITION:
            print_objective_drained_banner(
                plan_start_strict,
                breakdown.queue_total,
                breakdown,
                frozen_qualification=plan_start_qualification(plan),
            )
    return breakdown


def render_terminal_status(
    args: argparse.Namespace,
    *,
    state: dict,
    config: ConfigView,
    config_warning: str | None = None,
    stats: dict,
    dim_scores: dict,
    scorecard_dims: list[dict],
    subjective_measures: list[dict],
    suppression: dict,
    strict_target: dict | None = None,
    certification: dict | None = None,
    evaluation: object | None = None,
) -> None:
    """Render full terminal status output and write status query payload."""
    if evaluation is None:
        evaluation = evaluate_command_certification(state, config)
    raw_evaluated = getattr(evaluation, "state", state)
    effective_state = raw_evaluated if isinstance(raw_evaluated, dict) else state
    if effective_state is not state:
        stats = coerce_mapping(effective_state.get("stats"))
        dim_scores = coerce_mapping(effective_state.get("dimension_scores")) or dim_scores
        scorecard_dims = scorecard_dimensions_payload(
            effective_state, dim_scores=dim_scores
        )
        subjective_measures = [row for row in scorecard_dims if row.get("subjective")]
        suppression = suppression_metrics(effective_state)
    if strict_target is None:
        strict_target = getattr(evaluation, "strict_target", None)
    if certification is None:
        certification = getattr(evaluation, "certification", None)
    _print_status_warnings(effective_state, config_warning=config_warning)
    if isinstance(strict_target, dict) and strict_target.get("warning"):
        print(colorize(f"  ⚠ {strict_target['warning']}", "yellow"))
    scores = measured_score_snapshot(effective_state)
    by_tier = {
        tier: coerce_mapping(value)
        for tier, value in coerce_mapping(stats.get("by_tier")).items()
    }
    target_strict_score = target_strict_score_from_config(config)
    plan, queue_ctx, narrative, ignores = _build_status_context(
        args,
        state=effective_state,
        config=config,
        target_strict_score=target_strict_score,
        certification=evaluation,
    )
    active_plan = _active_plan(plan)

    print_triage_guardrail_info(plan=plan, state=effective_state)

    render_status_certification_line(certification, strict_target)
    print_score_section(
        effective_state,
        scores,
        plan,
        target_strict_score,
        queue_ctx,
        strict_target=strict_target if isinstance(strict_target, dict) else None,
    )
    print_scan_metrics(effective_state)
    print_open_scope_breakdown(effective_state)
    print_scan_completeness(effective_state)

    objective_backlog = queue_ctx.snapshot.objective_in_scope_count
    _show_status_progress(
        state=effective_state,
        dim_scores=dim_scores,
        by_tier=by_tier,
        objective_backlog=objective_backlog,
        plan=active_plan,
        target_strict_score=target_strict_score,
    )

    show_review_summary(effective_state)
    show_structural_areas(effective_state)

    try:
        render_uncommitted_reminder(active_plan)
    except PLAN_LOAD_EXCEPTIONS:
        _logger.debug("commit tracking reminder skipped", exc_info=True)

    show_agent_plan(narrative, plan=active_plan)
    print_triage_state_line(plan=plan, state=effective_state)

    if narrative.get("headline"):
        print(colorize(f"  -> {narrative['headline']}", "cyan"))
        print()

    if ignores:
        show_ignore_summary(ignores, suppression)

    _print_review_staleness(effective_state, config)
    print()

    write_status_query(
        StatusQueryRequest(
            state=effective_state,
            stats=stats,
            by_tier=by_tier,
            dim_scores=dim_scores,
            scorecard_dims=scorecard_dims,
            subjective_measures=subjective_measures,
            suppression=suppression,
            narrative=narrative,
            ignores=ignores,
            overall_score=scores.overall,
            objective_score=scores.objective,
            strict_score=scores.strict,
            verified_strict_score=scores.verified,
            plan=active_plan,
        )
    )


__all__ = ["print_score_section", "render_terminal_status"]
