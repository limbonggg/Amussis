"""LLM-facing reporting helpers for scan command."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from amussis import state as state_mod
import amussis.engine._scoring.results.core as scoring_mod
# Module-level name kept deliberately: ``_print_drag_summary`` reads this
# global so tests can monkeypatch ``agent_context.compute_health_breakdown``.
from amussis.engine._scoring.results.core import compute_health_breakdown
from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.base.output.user_message import print_user_message
from amussis.base import registry as registry_mod
from amussis.app import skill_docs as skill_docs_mod
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import (
    format_count_cell,
    format_percent_cell,
    safe_display,
)
from amussis.base.rounding import display_delta, display_score
from amussis.base.discovery.paths import get_project_root
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._state.schema import StateModel
from amussis.engine._work_queue.core import ATTEST_EXAMPLE
from amussis.engine.plan_state import load_plan
from amussis.engine.planning import scorecard_projection as scorecard_projection_mod
from amussis.intelligence.narrative.served_queue import subjective_review_head

from . import presentation as presentation_mod
from .text import build_workflow_guide

logger = logging.getLogger(__name__)


def is_agent_environment() -> bool:
    return bool(
        os.environ.get("AGENT")
        or os.environ.get("CLAUDECODE")
        or os.environ.get("AMUSSIS_AGENT")
        or os.environ.get("GEMINI_CLI")
        or os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED")
        or os.environ.get("CODEX_SANDBOX")
        or os.environ.get("CURSOR_TRACE_ID")
    )


def _load_scores(state: StateModel) -> state_mod.ScoreSnapshot:
    """Load all four canonical scores from state."""
    return state_mod.score_snapshot(state)


def _print_score_lines(
    *,
    overall_score: float | None,
    objective_score: float | None,
    strict_score: float | None,
    verified_strict_score: float | None,
    state: StateModel | None = None,
    dim_scores: dict[str, Any] | None = None,
) -> None:
    # The four aggregates are display-rounded where the engine writes them, but
    # a carried-forward or legacy state stores the raw float, and this block is
    # the agent's only copy of the headline. Rounding here is idempotent and
    # keeps "Overall score: 100.0/100" out of an imperfect scan.
    lines: list[str] = []
    if overall_score is not None:
        lines.append(f"Overall score:   {display_score(overall_score):.1f}/100")
    if objective_score is not None:
        lines.append(f"Objective score: {display_score(objective_score):.1f}/100")
    if strict_score is not None:
        lines.append(f"Strict score:    {display_score(strict_score):.1f}/100")
    if verified_strict_score is not None:
        lines.append(
            f"Verified score:  {display_score(verified_strict_score):.1f}/100"
        )
    if lines:
        print("\n".join(lines))
    # Score legend — always shown in LLM block so agents understand the scoring
    # model. The split is the one this run used, derived from the same
    # breakdown the live ``Score recipe`` line prints: a guide that claimed a
    # fixed "25% mechanical + 75% subjective" told the agent about a model the
    # engine does not implement.
    print("Score guide:")
    for line in presentation_mod.score_guide_lines(
        state,
        scoring_mod=scoring_mod,
        dim_scores=dim_scores,
    ):
        print(f"  {line}")
    print()


def _split_dimension_scores(
    state: StateModel,
    dim_scores: dict[str, Any],
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, dict[str, Any]]]]:
    # Build dimension table from canonical scorecard projection.
    rows = scorecard_projection_mod.scorecard_dimension_rows(
        state, dim_scores=dim_scores
    )
    subjective_name_set = {name.lower() for name in DISPLAY_NAMES.values()}
    subjective_name_set.update({"elegance", "elegance (combined)"})

    mechanical = [
        (name, data)
        for name, data in rows
        if (
            "subjective_assessment" not in coerce_mapping(data.get("detectors"))
            and str(name).strip().lower() not in subjective_name_set
        )
    ]
    subjective = [
        (name, data)
        for name, data in rows
        if (
            "subjective_assessment" in coerce_mapping(data.get("detectors"))
            or str(name).strip().lower() in subjective_name_set
        )
    ]
    return mechanical, subjective


def _dimension_table_row(name: str, data: dict[str, Any], *, action: str) -> str:
    """One markdown row for the LLM-facing dimension table.

    ``dimension_scores`` is persisted input, so a score can be a string or
    ``null`` and a count can be absent. ``f"{score:.1f}"`` raised
    ``ValueError: Unknown format code 'f'`` for a string and ``TypeError`` for
    ``None``, and ``data.get("failing", 0)`` printed a confident "0 issues" for
    a dimension whose count was never readable. Both cells now say ``n/a``.
    """
    score = coerce_number(data.get("score"))
    strict = coerce_number(data.get("strict", score))
    issues = format_count_cell(data.get("failing"))
    tier = data.get("tier", "")
    # ``name`` and ``tier`` are persisted ``dimension_scores`` fields: a
    # newline or escape in either forges a row inside the LLM instruction
    # block this table prints under, so both are sanitised like every other
    # repo-controlled string in the channel.
    return (
        f"| {safe_display(name, limit=0)} | {format_percent_cell(score)} | "
        f"{format_percent_cell(strict)} | {issues} | "
        f"T{safe_display(tier, limit=0)} | {action} |"
    )


def _print_dimension_table(state: StateModel, dim_scores: dict[str, Any]) -> None:
    mechanical, subjective = _split_dimension_scores(state, dim_scores)
    if not (mechanical or subjective):
        return

    print("| Dimension | Health | Strict | Issues | Tier | Action |")
    print("|-----------|--------|--------|--------|------|--------|")
    for name, data in sorted(mechanical, key=lambda item: item[0]):
        action = registry_mod.dimension_action_type(name, state=state)
        print(_dimension_table_row(name, data, action=action))
    if subjective:
        print("| **Subjective Dimensions** | | | | | |")
        for name, data in sorted(subjective, key=lambda item: item[0]):
            print(_dimension_table_row(name, data, action="review"))
    print()


def _print_drag_summary(dim_scores: dict[str, Any]) -> None:
    """Print the biggest score-drag dimensions so agents know where to focus."""
    if not dim_scores:
        return
    try:
        breakdown = compute_health_breakdown(dim_scores)
        entries = breakdown.get("entries", [])
        drags = sorted(
            [e for e in entries if isinstance(e, dict) and float(e.get("overall_drag", 0) or 0) > 0.01],
            key=lambda e: -float(e.get("overall_drag", 0) or 0),
        )
        if drags:
            print("Biggest score drags (fixing these dimensions has the most impact):")
            for entry in drags[:5]:
                # ``overall_drag`` and ``pool_share`` are point estimates of a
                # predicted gain, not a measurement; ``display_score`` would put
                # a meaningless 99.9 floor on them. The score is the persisted
                # dimension score and displays like every other copy of it.
                score = display_score(float(entry["score"]))
                print(
                    f"  - {safe_display(entry['name'], limit=0)}: "
                    f"-{float(entry['overall_drag']):.2f} pts "
                    f"(score {score:.1f}%, "
                    f"{float(entry['pool_share'])*100:.1f}% of "
                    f"{safe_display(entry['pool'], limit=0)} pool)"
                )
            print()
    except (ImportError, TypeError, ValueError, KeyError) as exc:
        log_best_effort_failure(
            logger,
            "compute score drag summary for scan report",
            exc,
        )


def _print_stats_summary(
    state: StateModel,
    diff: dict[str, Any] | None,
    *,
    overall_score: float | None,
    strict_score: float | None,
) -> None:
    stats = coerce_mapping(state.get("stats"))
    if not stats:
        return

    wontfix = stats.get("wontfix", 0)
    ignored = diff.get("ignored", 0) if diff else 0
    ignore_pats = diff.get("ignore_patterns", 0) if diff else 0
    # The gap must be reproducible from the two scores the agent was just shown,
    # so it is derived from the displayed pair. The guard also has to distinguish
    # a *measured* 0.0 from an absent score: ``overall_score and strict_score``
    # treated a genuine zero as no measurement and printed a flat "0 pts" gap.
    strict_gap = (
        display_delta(overall_score, strict_score)
        if overall_score is not None and strict_score is not None
        else 0.0
    )
    print(
        f"Total issues: {stats.get('total', 0)} | "
        f"Open: {stats.get('open', 0)} | "
        f"Fixed: {stats.get('fixed', 0)} | "
        f"Wontfix: {wontfix}"
    )
    if wontfix or ignored or ignore_pats:
        print(
            f"Ignored: {ignored} (by {ignore_pats} patterns) | Strict gap: {strict_gap} pts"
        )
        print("Focus on strict score — wontfix and ignore inflate the lenient score.")
    print()


def _print_workflow_guide(state: StateModel, dim_scores: dict[str, Any]) -> None:
    # Workflow guide — teach agents the full cycle. The score split it quotes
    # is the one this run used, so the guide cannot teach a scoring model the
    # engine does not implement.
    split, mode = presentation_mod.score_split_for_state(
        state,
        scoring_mod=scoring_mod,
        dim_scores=dim_scores,
    )
    # An unmeasured split is the configured budget, not a measurement: the
    # score guide captions it as such, but the workflow guide has no caption
    # channel — pass None so it falls back to its adaptive-disclosure text
    # instead of teaching a split this run never measured.
    print(
        build_workflow_guide(
            ATTEST_EXAMPLE,
            score_split=None if mode == "unmeasured" else split,
        )
    )
    print()


def _print_narrative_status(
    narrative: dict[str, Any] | None,
    state: StateModel | None = None,
    plan: dict[str, Any] | None = None,
) -> None:
    if not narrative:
        return

    headline = narrative.get("headline", "")
    strategy = narrative.get("strategy") or {}
    actions = narrative.get("actions", [])
    if headline:
        print(f"Current status: {headline}")
    hint = strategy.get("hint", "")
    if hint:
        print(f"Strategy: {hint}")
    if actions:
        # The narrative ranks actions by score impact, which is not the
        # execution queue's serving order.  On a fresh boundary the queue
        # serves the initial subjective review first, so a top action naming
        # an objective fix would direct the agent at work `next` does not
        # serve yet.  Describe the served head instead when it is review work.
        review_head = (
            subjective_review_head(state, plan)
            if state is not None and plan
            else None
        )
        if review_head is not None:
            summary = safe_display(str(review_head.get("summary", "")), limit=0)
            print(f"Top action: `amussis next` — {summary or 'subjective review'}")
        else:
            top = actions[0]
            print(f"Top action: `{top['command']}` — {top['description']}")
    print()


def _print_badge_hint(badge_path: Path | None) -> None:
    if not (badge_path and badge_path.exists()):
        return

    rel_path = badge_path.name if badge_path.parent == get_project_root() else str(badge_path)
    print(f"A scorecard image was saved to `{rel_path}`.")
    print("Let the user know they can view it, and suggest adding it")
    print(f'to their README: `<img src="{rel_path}" width="100%">`')


def print_llm_summary(
    state: StateModel,
    badge_path: Path | None,
    narrative: dict[str, Any] | None = None,
    diff: dict[str, Any] | None = None,
) -> None:
    """Print a structured summary for LLM consumption.

    The LLM reads terminal output after running scans. This gives it
    clear instructions on how to present the results to the end user.
    Only shown when running inside an agent (CLAUDE_CODE or AMUSSIS_AGENT env).
    """
    if not is_agent_environment():
        return

    dim_scores = coerce_mapping(state.get("dimension_scores"))
    scores = _load_scores(state)

    if _llm_summary_empty(scores, dim_scores):
        return

    _print_llm_header()
    plan_snapshot, has_plan, living_plan = _load_living_plan_snapshot()

    if has_plan:
        _print_living_plan_notice(plan_snapshot)

    _print_score_lines(
        overall_score=scores.overall,
        objective_score=scores.objective,
        strict_score=scores.strict,
        verified_strict_score=scores.verified,
        state=state,
        dim_scores=dim_scores,
    )
    _print_dimension_table(state, dim_scores)
    _print_drag_summary(dim_scores)
    _print_stats_summary(
        state,
        diff,
        overall_score=scores.overall,
        strict_score=scores.strict,
    )
    if has_plan:
        print("\nFollow the living plan: `amussis next` for your next execution task,")
        print("`amussis backlog` for broader backlog discovery, and `amussis plan` for plan details.")
    else:
        _print_workflow_guide(state, dim_scores)
    _print_narrative_status(narrative, state, living_plan)
    _print_badge_hint(badge_path)
    print("─" * 60)

    if has_plan:
        print_user_message(
            "Hey — please follow the living plan. Run `amussis"
            " next` for your next execution task. No need to reply, just"
            " continue."
        )


def _llm_summary_empty(scores: state_mod.ScoreSnapshot, dim_scores: dict[str, Any]) -> bool:
    return (
        scores.overall is None
        and scores.objective is None
        and scores.strict is None
        and scores.verified is None
        and not dim_scores
    )


def _print_llm_header() -> None:
    """Print the LLM instruction block header for agent-facing scan output.

    Side-effect only: prints framing text that tells LLM agents how to
    present scan results. Called from print_llm_summary.
    """
    print("─" * 60)
    print("INSTRUCTIONS FOR LLM")
    print("IMPORTANT: ALWAYS present ALL scores to the user after a scan.")
    print("Show overall health (lenient + strict), ALL dimension scores,")
    print("AND all subjective dimension scores in a markdown table.")
    print("The goal is to maximize strict scores. Never skip the scores.\n")


def _load_living_plan_snapshot() -> tuple[
    dict[str, object], bool, dict[str, Any] | None
]:
    fallback: dict[str, object] = {
        "queue_order": [],
        "clusters": {},
        "skipped": {},
        "active_cluster": None,
    }
    try:
        loaded_plan = load_plan()
    except PLAN_LOAD_EXCEPTIONS:
        return fallback, False, None
    if not isinstance(loaded_plan, dict):
        loaded_plan = {}
    loaded_plan.setdefault("queue_order", [])
    loaded_plan.setdefault("clusters", {})
    loaded_plan.setdefault("skipped", {})
    loaded_plan.setdefault("active_cluster", None)

    queue_order = loaded_plan.get("queue_order")
    clusters = loaded_plan.get("clusters")
    skipped = loaded_plan.get("skipped")
    active = loaded_plan.get("active_cluster")

    snapshot: dict[str, object] = {
        "queue_order": queue_order if isinstance(queue_order, list) else [],
        "clusters": clusters if isinstance(clusters, dict) else {},
        "skipped": skipped if isinstance(skipped, dict) else {},
        "active_cluster": active if isinstance(active, str) and active else None,
    }
    has_plan = bool(snapshot["queue_order"] or snapshot["clusters"] or snapshot["skipped"])
    return snapshot, has_plan, loaded_plan


def _print_living_plan_notice(plan_snapshot: dict[str, object]) -> None:
    ordered = len(coerce_sequence(plan_snapshot.get("queue_order")))
    skipped = len(coerce_mapping(plan_snapshot.get("skipped")))
    active = plan_snapshot.get("active_cluster")
    print(f"LIVING PLAN ACTIVE: {ordered} ordered, {skipped} skipped.")
    if isinstance(active, str) and active:
        cluster = coerce_mapping(plan_snapshot.get("clusters")).get(active)
        issue_ids = coerce_sequence(cluster.get("issue_ids")) if isinstance(cluster, dict) else []
        queue_set = set(coerce_sequence(plan_snapshot.get("queue_order")))
        remaining = sum(1 for fid in issue_ids if fid in queue_set) if isinstance(issue_ids, list) else 0
        print(
            f"Focused on: {safe_display(active, limit=0)} "
            f"({remaining} items remaining)."
        )
    print("The plan is the single source of truth for work order.")
    print("Use `amussis next` which respects the plan.")
    print("Use `amussis plan` to view and update it.\n")


def auto_update_skill() -> None:
    """Warn if skill document is outdated. Does not auto-update.

    Called unconditionally from the scan workflow — not gated on scores.
    Checks per-project first, then global installs.
    """
    if not is_agent_environment():
        return

    warning = skill_docs_mod.check_skill_version()
    if warning:
        print(warning)
        return

    # check_skill_version returned None — either a current install exists,
    # or no install at all.  Distinguish the two cases.
    if not skill_docs_mod.find_installed_skill() and not skill_docs_mod.find_any_global_install():
        print(
            "No skill document found. Install globally for better workflow guidance: "
            "amussis setup"
        )


__all__ = ["is_agent_environment", "print_llm_summary", "auto_update_skill"]
