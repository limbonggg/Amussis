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
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.score_update import (
    is_score_confidence_reduced,
    score_evidence_qualifiers,
)
from amussis.app.commands.helpers.queue_progress import (
    QueueBreakdown,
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
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_tool_staleness
from amussis.engine.work_queue import QueueContext, queue_context
from amussis.engine.plan_state import load_plan
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.intelligence.narrative.signals import count_blocking_open, scoped_issues
from amussis.intelligence.narrative.review_staleness import (
    describe_review_staleness,
    review_staleness,
)
from amussis.state_io import StateModel
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot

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
) -> tuple[dict, object, dict, list[str]]:
    lang = resolve_lang(args, read_only=True)
    lang_name = lang.name if lang else None
    plan = load_plan(read_only=True)
    active_plan = _active_plan(plan)
    narrative = compute_narrative(
        state,
        context=NarrativeContext(lang=lang_name, command="status", plan=active_plan),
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


def _safe_queue_breakdown(
    state: StateModel, plan: dict, ctx: object | None
) -> QueueBreakdown | None:
    try:
        return plan_aware_queue_breakdown(
            state, plan, context=ctx, focus=(plan or {}).get("active_cluster")
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        _logger.debug("Plan-aware queue count failed: %s", exc)
        return None


def _print_score_sparkline() -> None:
    try:
        from amussis.app.commands.status.sparkline import (
            extract_strict_trend,
            format_sparkline,
        )
        from amussis.state_ops import load_progression

        spark = format_sparkline(extract_strict_trend(load_progression()))
        if spark:
            print(colorize(f"  {spark}", "dim"))
    except (ImportError, OSError, ValueError) as exc:
        log_best_effort_failure(_logger, "render the score sparkline", exc)


def _print_live_score_section(
    *,
    state: StateModel,
    scores: ScoreSnapshot,
    plan: dict,
    target_strict_score: float | None,
    blocking_open: int,
    breakdown: QueueBreakdown | None,
    plan_start_strict: float | None,
    phase_transition: bool,
) -> None:
    for line, style in score_summary_lines(
        overall_score=scores.overall,
        objective_score=scores.objective,
        strict_score=scores.strict,
        verified_strict_score=scores.verified,
        target_strict=target_strict_score,
        score_confidence_reduced=is_score_confidence_reduced(state),
        blocking_open=blocking_open,
        evidence_qualifiers=score_evidence_qualifiers(state),
    ):
        print(colorize(line, style))
    _print_score_sparkline()
    if breakdown is not None and breakdown.queue_total > 0:
        block = format_queue_block(breakdown)
        for text, style in block:
            print(colorize(text, style))
    if phase_transition and breakdown is not None:
        print_objective_drained_banner(
            plan_start_strict,
            breakdown.queue_total,
            breakdown,
            frozen_qualification=plan_start_qualification(plan),
        )


def print_score_section(
    state: StateModel,
    scores: ScoreSnapshot,
    plan: dict,
    target_strict_score: float | None,
    ctx: object | None = None,
    blocking_open: int | None = None,
):
    """Print score header using live or frozen plan-start mode."""
    if blocking_open is None:
        blocking_open = count_blocking_open(scoped_issues(state))
    plan_start_strict = get_plan_start_strict(plan)
    breakdown = _safe_queue_breakdown(state, plan, ctx)

    mode = score_display_mode(breakdown, plan_start_strict)
    if mode is ScoreDisplayMode.FROZEN:
        print_frozen_score_with_queue_context(
            breakdown,
            frozen_strict=plan_start_strict,
            live_score=scores.strict,
            frozen_qualification=plan_start_qualification(plan),
        )
    else:
        _print_live_score_section(
            state=state,
            scores=scores,
            plan=plan,
            target_strict_score=target_strict_score,
            blocking_open=blocking_open,
            breakdown=breakdown,
            plan_start_strict=plan_start_strict,
            phase_transition=mode is ScoreDisplayMode.PHASE_TRANSITION,
        )
    return breakdown


def _render_status_details(
    *,
    state: dict,
    config: ConfigView,
    dim_scores: dict,
    by_tier: dict,
    queue_ctx: QueueContext,
    narrative: dict,
    ignores: list[str],
    suppression: dict,
    plan: dict,
    active_plan: dict | None,
    target_strict_score: float,
) -> None:
    objective_backlog = queue_ctx.snapshot.objective_in_scope_count
    _show_status_progress(
        state=state,
        dim_scores=dim_scores,
        by_tier=by_tier,
        objective_backlog=objective_backlog,
        plan=active_plan,
        target_strict_score=target_strict_score,
    )
    show_review_summary(state)
    show_structural_areas(state)
    try:
        render_uncommitted_reminder(active_plan)
    except PLAN_LOAD_EXCEPTIONS:
        _logger.debug("commit tracking reminder skipped", exc_info=True)
    show_agent_plan(narrative, plan=active_plan)
    print_triage_state_line(plan=plan, state=state)
    if narrative.get("headline"):
        print(colorize(f"  -> {narrative['headline']}", "cyan"))
        print()
    if ignores:
        show_ignore_summary(ignores, suppression)
    _print_review_staleness(state, config)
    print()


def _write_status_query(
    *,
    state: dict,
    stats: dict,
    by_tier: dict,
    dim_scores: dict,
    scorecard_dims: list[dict],
    subjective_measures: list[dict],
    suppression: dict,
    narrative: dict,
    ignores: list[str],
    scores: ScoreSnapshot,
    active_plan: dict | None,
) -> None:
    write_status_query(
        StatusQueryRequest(
            state=state,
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
    blocking_open: int | None = None,
) -> None:
    """Render full terminal status output and write status query payload."""
    _print_status_warnings(state, config_warning=config_warning)
    scores = measured_score_snapshot(state)
    if blocking_open is None:
        blocking_open = count_blocking_open(scoped_issues(state))
    by_tier = {
        tier: coerce_mapping(value)
        for tier, value in coerce_mapping(stats.get("by_tier")).items()
    }
    target_strict_score = target_strict_score_from_config(config)
    plan, queue_ctx, narrative, ignores = _build_status_context(
        args,
        state=state,
        config=config,
        target_strict_score=target_strict_score,
    )
    active_plan = _active_plan(plan)

    print_triage_guardrail_info(plan=plan, state=state)
    print_score_section(
        state, scores, plan, target_strict_score, queue_ctx, blocking_open=blocking_open
    )
    print_scan_metrics(state)
    print_open_scope_breakdown(state)
    print_scan_completeness(state)
    _render_status_details(
        state=state,
        config=config,
        dim_scores=dim_scores,
        by_tier=by_tier,
        queue_ctx=queue_ctx,
        narrative=narrative,
        ignores=ignores,
        suppression=suppression,
        plan=plan,
        active_plan=active_plan,
        target_strict_score=target_strict_score,
    )
    _write_status_query(
        state=state,
        stats=stats,
        by_tier=by_tier,
        dim_scores=dim_scores,
        scorecard_dims=scorecard_dims,
        subjective_measures=subjective_measures,
        suppression=suppression,
        narrative=narrative,
        ignores=ignores,
        scores=scores,
        active_plan=active_plan,
    )


__all__ = ["print_score_section", "render_terminal_status"]
