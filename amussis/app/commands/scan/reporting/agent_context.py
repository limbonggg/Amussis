"""LLM-facing reporting helpers for scan command."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from amussis import state as state_mod
import amussis.state_scoring as scoring_mod
from amussis.state_scoring import compute_health_breakdown
from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.base.output.agent_guidance import print_agent_guidance
from amussis.base import registry as registry_mod
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import (
    format_count_cell,
    format_percent_cell,
    safe_display,
)
from amussis.base.rounding import display_delta, display_score, display_score_int
from amussis.base.discovery.paths import get_project_root
from amussis.state_scoring import DISPLAY_NAMES
from amussis.state_io import StateModel
from amussis.state_score_snapshot import (
    incomplete_scope_qualification,
    measured_score_snapshot,
)
from amussis.engine.state_api import partial_scope_qualification
from amussis.engine.work_queue import ATTEST_EXAMPLE
from amussis.engine.plan_state import load_plan
from amussis.engine.scorecard import projection as scorecard_projection_mod
from amussis.intelligence.narrative.served_queue import subjective_review_head

from amussis.app.output import presentation as presentation_mod
from .text import build_workflow_guide

logger = logging.getLogger(__name__)


# AMUSSIS_AGENT values that explicitly suppress the agent instruction
# block (case-insensitive). Anything else — including unset or an empty
# value — leaves the block enabled.
_SUPPRESSING_AGENT_VALUES = frozenset({"0", "false", "no", "off"})


def is_agent_environment() -> bool:
    """True when a recognised agent harness wraps this process.

    Retained for the score-guide gap logic in ``summary.py``, which shows
    the score legend in agent environments. The instruction block itself
    no longer consults this: it prints by default and is suppressed only
    by a false-y ``AMUSSIS_AGENT`` (see ``_agent_instructions_suppressed``).
    """
    return bool(
        os.environ.get("AGENT")
        or os.environ.get("CLAUDECODE")
        or os.environ.get("AMUSSIS_AGENT")
        or os.environ.get("GEMINI_CLI")
        or os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED")
        or os.environ.get("CODEX_SANDBOX")
        or os.environ.get("CURSOR_TRACE_ID")
    )


def _agent_instructions_suppressed() -> bool:
    """True only when AMUSSIS_AGENT is set to a false-y token."""
    value = os.environ.get("AMUSSIS_AGENT", "").strip().casefold()
    return value in _SUPPRESSING_AGENT_VALUES


def _load_scores(state: StateModel) -> state_mod.ScoreSnapshot:
    """Load all four canonical scores from state.

    The measured snapshot, not the raw stored tuple: a state whose only
    measurement is incomplete potentials carries seeded placeholders, and
    printing those as scores would certify a scoped scan as a clean
    project (or a zero). Unmeasured channels abstain here and are simply
    not printed as score lines.
    """
    return measured_score_snapshot(state)


def _print_score_lines(
    *,
    overall_score: float | None,
    objective_score: float | None,
    strict_score: float | None,
    verified_strict_score: float | None,
    state: StateModel | None = None,
    dim_scores: dict[str, Any] | None = None,
) -> None:
    lines: list[str] = []
    if strict_score is not None:
        lines.append(f"Strict score:    {display_score_int(strict_score)}/100")
    if overall_score is not None:
        lines.append(f"Overall score:   {display_score_int(overall_score)}/100")
    if objective_score is not None:
        lines.append(f"Objective score: {display_score_int(objective_score)}/100")
    if verified_strict_score is not None:
        lines.append(
            f"Verified score:  {display_score_int(verified_strict_score)}/100"
        )
    if lines:
        print("\n".join(lines))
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
    if data.get("partial_scope"):
        raw_scopes = data.get("partial_scopes")
        scopes = [
            scope
            for scope in (raw_scopes if isinstance(raw_scopes, (list, tuple)) else ())
            if isinstance(scope, str)
            and scope
            and scope not in ("unknown", "project")
        ]
        tag = (
            f"[partial scope: {', '.join(safe_display(s, limit=0) for s in scopes)}]"
            if scopes
            else "[incomplete measurement]"
        )
        action = f"{action} {tag}"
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
    split, mode = presentation_mod.score_split_for_state(
        state,
        scoring_mod=scoring_mod,
        dim_scores=dim_scores,
    )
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
    Prints by default; suppressed only when AMUSSIS_AGENT is set to a
    false-y token (0, false, no, off — case-insensitive), in which case
    nothing extra prints.
    """
    if _agent_instructions_suppressed():
        return


    dim_scores = coerce_mapping(state.get("dimension_scores"))
    scores = _load_scores(state)

    if _llm_summary_empty(scores, dim_scores):
        qualification = incomplete_scope_qualification(
            state
        ) or partial_scope_qualification(state)
        if qualification:
            print(f"Scores unavailable. Partial scope: {qualification}.")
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
        print_agent_guidance(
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
    """Print the agent instruction block header for scan output.

    Side-effect only: prints framing text that tells agents how to
    present scan results. Called from print_llm_summary. The header
    spelling matches SKILL.md ("INSTRUCTIONS FOR AGENTS") so a
    grep-driven harness extracting the block by its documented name
    finds it.
    """
    print("─" * 60)
    print("INSTRUCTIONS FOR AGENTS")
    print("IMPORTANT: ALWAYS present ALL scores to the user after a scan.")
    print("Show overall health (lenient + strict), ALL dimension scores,")
    print("AND all subjective dimension scores in a markdown table.")
    print("The goal is to maximize strict scores. Never skip the scores.")
    print("Lifecycle: scan → review → workflow → triage (`amussis plan triage`) → execute via `amussis next`.\n")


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
        loaded_plan = coerce_mapping(load_plan())
    except PLAN_LOAD_EXCEPTIONS:
        return fallback, False, None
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
            f"({pluralize(remaining, 'item')} remaining)."
        )
    print("The plan is the single source of truth for work order.")
    print("Use `amussis next` which respects the plan.")
    print("Use `amussis plan` to view and update it.\n")


__all__ = ["is_agent_environment", "print_llm_summary"]
