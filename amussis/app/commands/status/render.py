"""Rendering and follow-up helpers for the status command."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from amussis.app.commands.helpers.rendering import (
    print_agent_plan,
    print_ranked_actions,
)
from amussis.app.commands.helpers.subjective import print_subjective_followup
from amussis.app.commands.scan.reporting import (
    dimensions as reporting_dimensions_mod,
)
from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.output.terminal import colorize, print_table, safe_display
from amussis.base.rounding import display_score
from amussis.engine._scoring.detection import merge_potentials
from amussis.engine._scoring.policy.core import DIMENSIONS
from amussis.engine._scoring.results.core import (
    channel_scoring_view,
    compute_score_impact,
)
from amussis.engine._scoring.state_integration import (
    rebuild_strict_dimension_payload,
)
from amussis.engine._state.schema import StateModel, work_items_of

from .render_dimensions import find_lowest_dimension as _find_lowest_dimension
from .render_dimensions import open_review_issue_counts as _open_review_issue_counts
from .render_dimensions import (
    render_objective_dimensions as _render_objective_dimensions,
)
from .render_dimensions import (
    render_subjective_dimensions as _render_subjective_dimensions,
)
from .render_dimensions import (
    scorecard_subjective_entries_for_status as _scorecard_subjective_entries,
)
from .render_io import (
    StatusQueryRequest,
    show_ignore_summary,
    show_tier_progress_table,
    write_status_query,
)
from .render_structural import build_area_rows as _build_area_rows
from .render_structural import collect_structural_areas as _collect_structural_areas
from .render_structural import render_area_workflow as _render_area_workflow
from .summary import (
    print_open_scope_breakdown,
    print_scan_completeness,
    print_scan_metrics,
    score_summary_lines,
)


def _render_dimension_legend(
    scorecard_subjective: list[dict[str, Any]],
    state: StateModel | None = None,
    *,
    objective_backlog: int = 0,
) -> None:
    """Print the legend footer and, when actionable, the stale rerun command."""
    print(
        colorize("  Health = open penalized | Strict = open + wontfix penalized", "dim")
    )
    print(
        colorize(
            "  Action: fix=auto-fixer | move=reorganize | refactor=manual rewrite | manual=review & fix",
            "dim",
        )
    )
    stale_keys = [
        str(e.get("dimension_key"))
        for e in scorecard_subjective
        if e.get("stale") and e.get("dimension_key")
    ]
    if stale_keys:
        print(
            colorize("  [stale] = assessment outdated", "yellow")
        )
        if objective_backlog <= 0:
            n = len(stale_keys)
            # A rendered --dimensions value must stay complete: sanitise each
            # stored dimension key but never collapse names into ``+K more``.
            dims_arg = ",".join(safe_display(key) for key in stale_keys)
            print(
                colorize(
                    f"  {n} stale dimension{'s' if n != 1 else ''}"
                    f": `amussis review --prepare --dimensions {dims_arg} --force-review-rerun`",
                    "yellow",
                )
            )


def show_dimension_table(
    state: StateModel, dim_scores: dict[str, Any], *, objective_backlog: int = 0,
) -> None:
    """Show dimension health table with dual scores and progress bars."""
    print()
    bar_len = 20
    print(
        colorize(
            f"  {'Dimension':<22} {'Checks':>7}  {'Health':>6}  {'Strict':>6}  {'Bar':<{bar_len + 2}} {'Tier'}  {'Action'}",
            "dim",
        )
    )
    print(colorize("  " + "─" * 86, "dim"))

    scorecard_subjective = _scorecard_subjective_entries(state, dim_scores)
    lowest_name = _find_lowest_dimension(dim_scores, scorecard_subjective)
    review_issue_counts = _open_review_issue_counts(state)

    _render_objective_dimensions(dim_scores, lowest_name=lowest_name, bar_len=bar_len, state=state)
    _render_subjective_dimensions(
        scorecard_subjective,
        lowest_name=lowest_name,
        bar_len=bar_len,
        review_issue_counts=review_issue_counts,
    )
    _render_dimension_legend(scorecard_subjective, state=state, objective_backlog=objective_backlog)
    print()


def _render_plan_focus(plan: dict[str, Any] | None) -> bool:
    if not plan or not plan.get("active_cluster"):
        return False
    cluster_name = plan["active_cluster"]
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name, {})
    queue_set = set(coerce_sequence(plan.get("queue_order")))
    remaining = sum(1 for fid in coerce_sequence(cluster.get("issue_ids")) if fid in queue_set)
    desc = cluster.get("description") or ""
    desc_str = f" — {desc}" if desc else ""
    print(
        colorize(
            f"  Focus: {cluster_name} ({remaining} items remaining){desc_str}",
            "cyan",
        )
    )
    print()
    return True


@dataclass(frozen=True)
class _FocusContext:
    """One scoring channel's view of the focus dimension.

    ``mode`` is the channel every number on the focus line is drawn from:
    ``"strict"`` pairs the strict percentage with the strict item count and a
    strict point delta, ``"lenient"`` does the same for the health channel.
    Mixing channels is what let a dimension at 0% print "fix 0 items".
    """

    kind: str | None
    mode: str
    score: float | None
    failing: int | None
    mixed_counts: bool
    can_estimate_impact: bool

def _count(value: object) -> int | None:
    """Read a persisted count as a non-negative int, or *None* when unreadable."""
    return coerce_count(value)

def _score(value: object) -> float | None:
    """Read a persisted score, or *None* when the stored value is not a score.

    There is deliberately no default: a corrupt score must not be reported as a
    number at all. Defaulting to 100.0 would print the dimension as perfect and
    drop it from the focus ranking — the mirror of the "zero that scores clean"
    this module already avoids. A value outside the documented 0-100 domain is
    corrupt the same way, so it reads as unknown rather than as a 500% focus.
    """
    return coerce_percent(value)

def _strict_channel(dim_score: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """The stored strict count and detector stats, when both were persisted.

    The count is read through :func:`_count` for the same reason every other
    persisted number is: a stored ``NaN`` or ``Infinity`` is valid JSON and made
    ``int()`` raise here, taking the whole ``status`` render down. A negative
    count is corrupt rather than zero, so it reports the channel as missing and
    lets :func:`_with_rebuilt_strict_channel` recover the real count instead of
    silently degrading to the health channel.
    """
    failing = _count(dim_score.get("strict_failing"))
    detectors = dim_score.get("strict_detectors")
    if failing is None or not isinstance(detectors, dict):
        return None
    return failing, detectors

def _with_rebuilt_strict_channel(
    dim_scores: dict[str, Any],
    state: StateModel,
    lowest_name: str,
) -> dict[str, Any]:
    """Backfill the strict channel for a dimension persisted before it was stored."""
    value = dim_scores.get(lowest_name)
    if not isinstance(value, dict) or not value:
        return dim_scores
    if _strict_channel(value) is not None:
        return dim_scores
    rebuilt = rebuild_strict_dimension_payload(state, value)
    if rebuilt is None:
        return dim_scores
    enriched = dict(dim_scores)
    enriched[lowest_name] = {
        **value,
        "strict": rebuilt["score"],
        "strict_failing": rebuilt["failing"],
        "strict_detectors": rebuilt["detectors"],
    }
    return enriched

def _score_key(mode: str) -> str:
    """The persisted dimension-score key for a focus channel.

    ``compute_health_score`` reads ``score`` for the health channel and
    ``strict`` for the strict one; naming the field ``lenient`` would only work
    by falling back from a key that does not exist.
    """
    return "strict" if mode == "strict" else "score"

def _mechanical_focus_context(dim_score: dict[str, Any]) -> _FocusContext:
    """Pick the channel that describes this dimension's remaining work."""
    lenient_failing = _count(dim_score.get("failing"))
    strict_failing = _count(dim_score.get("strict_failing"))
    if strict_failing is None:
        # No strict channel was persisted and it could not be rebuilt from the
        # findings (a carried-forward dimension, or state scored from inputs
        # this render cannot see). Never pair the strict percentage with the
        # lenient count: use the health channel whole, or report no count.
        if lenient_failing is not None and lenient_failing > 0:
            return _FocusContext(
                kind="mechanical",
                mode="lenient",
                score=_score(dim_score.get("score", dim_score.get("strict"))),
                failing=lenient_failing,
                mixed_counts=False,
                can_estimate_impact=True,
            )
        return _FocusContext(
            kind="mechanical",
            mode="strict",
            score=_score(dim_score.get("strict", dim_score.get("score"))),
            failing=None,
            mixed_counts=False,
            can_estimate_impact=False,
        )

    strict_detectors = dim_score.get("strict_detectors")
    # Strict failures are a superset of lenient ones, so the strict count is the
    # honest one to pair with the strict percentage. The health channel is used
    # only when it reports work that strict does not, so a nonzero count is
    # never dropped. An unreadable lenient count is not evidence of work, so the
    # strict view is reported — and labelled, since the two cannot be compared.
    if strict_failing > 0 or not lenient_failing:
        return _FocusContext(
            kind="mechanical",
            mode="strict",
            score=_score(dim_score.get("strict", dim_score.get("score"))),
            failing=strict_failing,
            mixed_counts=strict_failing != lenient_failing,
            can_estimate_impact=isinstance(strict_detectors, dict),
        )
    return _FocusContext(
        kind="mechanical",
        mode="lenient",
        score=_score(dim_score.get("score", dim_score.get("strict"))),
        failing=lenient_failing,
        mixed_counts=True,
        can_estimate_impact=True,
    )

def _lowest_focus_context(
    lowest_name: str,
    dim_scores: dict[str, Any],
    scorecard_subjective: list[dict[str, Any]],
) -> _FocusContext:
    for dim in DIMENSIONS:
        if dim.name != lowest_name:
            continue
        dim_score = dim_scores.get(dim.name)
        if not isinstance(dim_score, dict) or not dim_score:
            return _FocusContext(None, "strict", None, 0, False, False)
        return _mechanical_focus_context(dim_score)

    for entry in scorecard_subjective:
        if entry.get("name") != lowest_name:
            continue
        return _FocusContext(
            kind="subjective",
            mode="strict",
            score=_score(entry.get("strict", entry.get("score"))),
            failing=0,
            mixed_counts=False,
            can_estimate_impact=False,
        )
    return _FocusContext(None, "strict", None, 0, False, False)


def _mechanical_focus_impact(
    *,
    lowest_name: str,
    dim_scores: dict[str, Any],
    state: StateModel,
    score_key: str,
) -> tuple[float, str | None, int | None] | None:
    """Best single-detector estimate of the focus dimension's score gain.

    Each detector is estimated against **its own** failing count in the chosen
    channel; the largest estimate wins. Passing the dimension's whole issue total
    to every detector — as the previous loop did — charged one detector with
    fixing failures belonging to the others, and returning the first positive
    result made the printed "+X pts" depend on ``target_dim.detectors`` order.
    The winner's name and its own count come back too, so the focus line can
    label the estimate's scope instead of pairing a single detector's delta with
    the dimension's total item count.

    Returns ``None`` when the dimension is unknown; ``(0.0, None, None)`` is the
    documented no-estimate answer.
    """
    target_dim = next((d for d in DIMENSIONS if d.name == lowest_name), None)
    if target_dim is None:
        return None
    potentials = merge_potentials(coerce_mapping(state.get("potentials")))
    # Re-score from the stored payloads unchanged: the impact estimate needs each
    # dimension's sample size (``checks``), and stripping it made every impact 0.0.
    # The detector payload must describe the same channel as ``score_key``:
    # strict weighted failures count wontfix findings that lenient does not.
    scoring_view = channel_scoring_view(dim_scores, score_key=score_key)
    dim_payload = coerce_mapping(coerce_mapping(scoring_view.get(lowest_name)).get("detectors"))
    best = 0.0
    best_detector: str | None = None
    best_count: int | None = None
    for detector in target_dim.detectors:
        # The view already substituted the channel's detector payload, whose
        # per-detector count key is ``failing`` in both channels (only the
        # dimension-level field is ``strict_failing``).
        failing = coerce_count(
            coerce_mapping(dim_payload.get(detector)).get("failing")
        )
        if failing is None or failing <= 0:
            continue
        candidate = compute_score_impact(
            scoring_view,
            potentials,
            detector,
            failing,
            score_key=score_key,
        )
        if candidate <= 0:
            continue
        # Strict ``>`` would keep whichever equal-scoring detector the registry
        # happens to list first, making the printed detector name order
        # dependent. Break ties by name so the label is deterministic too.
        if candidate > best or (
            candidate == best and (best_detector is None or detector < best_detector)
        ):
            best = candidate
            best_detector = detector
            best_count = failing
    return best, best_detector, best_count


def show_focus_suggestion(
    dim_scores: dict[str, Any], state: StateModel, *, plan: dict[str, Any] | None = None
) -> None:
    """Show the lowest-scoring dimension as the focus area."""
    if _render_plan_focus(plan):
        return

    scorecard_subjective = _scorecard_subjective_entries(state, dim_scores)
    lowest_name = _find_lowest_dimension(dim_scores, scorecard_subjective)
    if not lowest_name:
        return

    dim_scores = _with_rebuilt_strict_channel(dim_scores, state, lowest_name)
    context = _lowest_focus_context(
        lowest_name,
        dim_scores,
        scorecard_subjective,
    )
    if context.kind is None or context.score is None:
        # An unreadable score is not a perfect one: say nothing rather than
        # claim the dimension is clean (a 100.0 fallback would do exactly that).
        return
    # The percentage the focus line prints is the one the reader sees on the
    # dimension table above it: the stored and rebuilt channels can hold an
    # unrounded float, and raw ``>= 100`` plus ``:.1f`` reported "Focus: X
    # (100.0%)" for a 99.96 that the table shows as 99.9. Compare and print the
    # displayed value so the gate, the name, and the number agree.
    focus_score = display_score(context.score)
    if focus_score >= 100:
        return
    if context.kind == "subjective":
        print(
            colorize(
                f"  Focus: {safe_display(lowest_name, limit=0)} ({focus_score:.1f}%) — re-review to improve",
                "cyan",
            )
        )
        print()
        return

    impact: float | None = None
    impact_detector: str | None = None
    impact_count: int | None = None
    if context.can_estimate_impact and context.failing is not None:
        estimate = _mechanical_focus_impact(
            lowest_name=lowest_name,
            dim_scores=dim_scores,
            state=state,
            score_key=_score_key(context.mode),
        )
        if estimate is None:
            return
        impact, impact_detector, impact_count = estimate
    impact_str = f" for +{impact:.1f} pts" if impact is not None and impact > 0 else ""
    # Name the channel whenever the two views disagree about how much work is
    # left, so the count is never read as belonging to the other one.
    view_str = ""
    if context.mixed_counts:
        view_str = " (strict view)" if context.mode == "strict" else " (health view)"
    if context.failing is None:
        # The strict percentage is known but its item count is not: say what is
        # true instead of printing a zero that reads as "nothing to fix".
        detail_str = "fix the failures the strict view counts"
    elif (
        impact_detector is not None
        and impact_count is not None
        and impact_count != context.failing
    ):
        # The delta is one detector's true single-detector estimate, not the
        # dimension total. Say which detector it is so the printed pair cannot
        # be read as "fix every item for this many points".
        noun = "issue" if impact_count == 1 else "issues"
        detail_str = (
            f"fix {impact_count} {impact_detector} {noun} of {context.failing}"
            f"{view_str}"
        )
    else:
        detail_str = f"fix {context.failing} items{view_str}"
    print(
        colorize(
            f"  Focus: {safe_display(lowest_name, limit=0)} ({focus_score:.1f}%) — {detail_str}{impact_str}",
            "cyan",
        )
    )
    print()


def show_subjective_followup(
    state: StateModel,
    dim_scores: dict[str, Any],
    *,
    target_strict_score: float,
    objective_backlog: int = 0,
) -> None:
    """Show concrete subjective follow-up commands when applicable."""
    if not dim_scores:
        return

    subjective = _scorecard_subjective_entries(state, dim_scores)
    if not subjective:
        return

    followup = reporting_dimensions_mod.build_subjective_followup(
        state,
        subjective,
        threshold=target_strict_score,
        max_quality_items=3,
        max_integrity_items=5,
    )
    if print_subjective_followup(followup, objective_backlog=objective_backlog):
        print()


def show_agent_plan(
    narrative: dict[str, Any], *, plan: dict[str, Any] | None = None
) -> None:
    """Show concise action plan derived from narrative.actions.

    When a living *plan* is active, renders plan focus/progress instead.
    """
    if plan and (plan.get("queue_order") or plan.get("clusters")):
        print_agent_plan(
            [],
            plan=plan,
            header="  AGENT PLAN (use `amussis next` to see your next task):",
        )
        return

    actions = narrative.get("actions", [])
    if not actions:
        return

    print(
        colorize(
            "  AGENT PLAN (use `amussis next --count 20` to inspect more items):",
            "yellow",
        )
    )
    top = actions[0]
    print(colorize(f"  Agent focus: `{top['command']}` — {top['description']}", "cyan"))

    if print_ranked_actions(actions):
        print()


def show_structural_areas(state: StateModel) -> None:
    """Show structural debt grouped by area when T3/T4 debt is significant."""
    sorted_areas = _collect_structural_areas(state)
    if sorted_areas is None:
        return

    print(colorize("\n  ── Structural Debt by Area ──", "bold"))
    print(
        colorize(
            "  Create a task doc for each area → farm to sub-agents for decomposition",
            "dim",
        )
    )
    print()

    rows = _build_area_rows(sorted_areas)
    print_table(
        ["Area", "Items", "Tiers", "Open", "Debt", "Weight"], rows, [42, 6, 10, 5, 5, 7]
    )

    _render_area_workflow(sorted_areas)


def show_review_summary(state: StateModel) -> None:
    """Show review work items summary if any exist."""
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    review_open = [
        f
        for f in issues.values()
        if f.get("status") == "open" and f.get("detector") == "review"
    ]
    if not review_open:
        return
    uninvestigated = sum(
        1 for f in review_open if not coerce_mapping(f.get("detail")).get("investigation")
    )
    parts = [f"{len(review_open)} issue{'s' if len(review_open) != 1 else ''} open"]
    if uninvestigated:
        parts.append(f"{uninvestigated} uninvestigated")
    # ``show review`` is read-only; the recording command is ``plan note``.
    # Naming only the view left the count with no visible way to fall.
    hint = "`amussis show review --status open`"
    if uninvestigated:
        hint += ', record one with `amussis plan note <id> "..."`'
    print(colorize(f"  Review: {', '.join(parts)} — {hint}", "cyan"))
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    if "Test health" in dim_scores:
        print(
            colorize(
                "  Test health tracks coverage + review; review work items track issues found.",
                "dim",
            )
        )
    print()


__all__ = [
    "StatusQueryRequest",
    "print_open_scope_breakdown",
    "print_scan_completeness",
    "print_scan_metrics",
    "score_summary_lines",
    "show_agent_plan",
    "show_dimension_table",
    "show_focus_suggestion",
    "show_ignore_summary",
    "show_review_summary",
    "show_structural_areas",
    "show_subjective_followup",
    "show_tier_progress_table",
    "write_status_query",
]
