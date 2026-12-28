"""Post-render nudges and resolution hints for the `next` command."""

from __future__ import annotations

from amussis.app.commands.helpers.queue_progress import (
    QueueBreakdown,
    ScoreDisplayMode,
    format_queue_block,
    print_frozen_score_with_queue_context,
    score_display_mode,
)
from amussis.app.commands.helpers.subjective import (
    build_subjective_followup,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import load_config
from amussis.base.enums import Status
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.output.terminal import log
from amussis.base.rounding import display_score, display_score_int
from amussis.base.shell_quoting import quote_shell_arg
from amussis.base.output.agent_guidance import (
    SUBJECTIVE_REVIEW_GUIDANCE,
    print_agent_guidance,
)
from amussis.state_scoring import compute_health_breakdown
from amussis.state_ops import is_assessment_request
from amussis.engine.work_queue import ATTEST_EXAMPLE, is_auto_fix_item
from amussis.intelligence.integrity import (
    unassessed_subjective_dimensions,
)

from .render_support import (
    is_auto_fix_command,
    scorecard_subjective,
    subjective_coverage_breakdown,
)


def render_uncommitted_reminder(plan: dict | None) -> None:
    """Show a subtle reminder if there are uncommitted resolved issues."""
    if plan is None:
        return
    try:
        config = load_config()
        if not config.get("commit_tracking_enabled", True):
            return

        uncommitted = coerce_sequence(plan.get("uncommitted_issues"))
        if not uncommitted:
            return

        count = len(uncommitted)
        print(colorize(
            f"\n  {count} resolved issue{'s' if count != 1 else ''} uncommitted"
            " — `amussis plan commit-log` to review",
            "dim",
        ))
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        log(f"  uncommitted reminder skipped: {exc}")


def _single_resolution_item(items: list[dict]) -> dict | None:
    if len(items) != 1:
        return None
    item = items[0]
    kind = item.get("kind", "issue")
    if kind in ("cluster", "workflow_stage", "workflow_action"):
        return None
    if kind != "issue":
        return None
    return item


def _print_assessment_resolution_hint(item: dict) -> None:
    dim_key = (coerce_mapping(item.get("detail"))).get("dimension", "")
    primary = item.get("primary_command", "")
    if not primary:
        primary = (
            f"amussis review --prepare --dimensions {quote_shell_arg(str(dim_key))}"
            if dim_key
            else "amussis review --prepare"
        )
    print(colorize("\n  Review with:", "dim"))
    print(f"    {primary}")
    print_agent_guidance(SUBJECTIVE_REVIEW_GUIDANCE)


def _print_regular_resolution_hint(item: dict) -> None:
    primary = item.get("primary_command", "")
    if is_auto_fix_item(item) and is_auto_fix_command(primary):
        print(colorize("\n  Fix with:", "dim"))
        print(f"    {primary}")
        print(colorize("  Or resolve individually:", "dim"))
    else:
        print(colorize("\n  Resolve with:", "dim"))
    item_id = quote_shell_arg(safe_display(item["id"], limit=0))
    print(
        f'    amussis plan resolve {item_id}'
        ' --note "<what you did>" --confirm'
    )
    print(
        f'    amussis plan skip --permanent {item_id} --note "<why>" '
        f'--attest "{ATTEST_EXAMPLE}"'
    )


def render_single_item_resolution_hint(items: list[dict]) -> None:
    item = _single_resolution_item(items)
    if item is None:
        return
    if is_assessment_request(item):
        _print_assessment_resolution_hint(item)
        return
    _print_regular_resolution_hint(item)


def _render_frozen_queue_status(
    *,
    strict_score: float | None,
    plan_start_strict: float | None,
    breakdown: QueueBreakdown | None,
    plan_start_qualification: str | None = None,
) -> bool:
    """Render frozen-score status. Returns True if score was rendered as frozen."""
    mode = score_display_mode(breakdown, plan_start_strict)
    if mode is not ScoreDisplayMode.FROZEN:
        return False
    print_frozen_score_with_queue_context(
        breakdown,
        frozen_strict=plan_start_strict,
        live_score=strict_score,
        frozen_qualification=plan_start_qualification,
    )
    return True


def _render_north_star(
    *,
    strict_score: float | None,
    target_strict_score: float,
    blocking_open: int = 0,
) -> None:
    if strict_score is None:
        return
    # The gap stays on the one-decimal display value (the truthful distance
    # to target); only the lead numeral formats as the integer.
    strict_shown = display_score(float(strict_score))
    gap = round(float(target_strict_score) - strict_shown, 1)
    if gap > 0:
        print(
            colorize(
                f"\n  North star: strict {display_score_int(strict_shown)}/100 → target {target_strict_score:.1f} (+{gap:.1f} needed)",
                "cyan",
            )
        )
        return
    if blocking_open > 0:
        # The documented stop rule is target AND no open blockers: a met
        # target is not "done" while a tier-4/security finding is open.
        verb = "remains" if blocking_open == 1 else "remain"
        print(
            colorize(
                "\n  North star: strict "
                f"{display_score_int(strict_shown)}/100 meets target "
                f"{target_strict_score:.1f}, but "
                f"{pluralize(blocking_open, 'open blocker')} {verb}",
                "yellow",
            )
        )
        return
    print(
        colorize(
            f"\n  North star: strict {display_score_int(strict_shown)}/100 meets target {target_strict_score:.1f}",
            "green",
        )
    )


def _render_live_queue_block(
    *,
    breakdown: QueueBreakdown | None,
    plan_start_strict: float | None,
) -> None:
    """Show queue block when score is not frozen (LIVE or PHASE_TRANSITION)."""
    if breakdown is None or breakdown.queue_total <= 0:
        return
    mode = score_display_mode(breakdown, plan_start_strict)
    if mode is ScoreDisplayMode.FROZEN:
        return
    block = format_queue_block(breakdown)
    for text, style in block:
        print(colorize(text, style))


def _subjective_drag(health_breakdown: dict) -> float:
    return sum(
        float(e.get("overall_drag", 0) or 0)
        for e in health_breakdown.get("entries", [])
        if isinstance(e, dict) and e.get("pool") == "subjective"
    )


def _mechanical_drag(health_breakdown: dict) -> float:
    return sum(
        float(e.get("overall_drag", 0) or 0)
        for e in health_breakdown.get("entries", [])
        if isinstance(e, dict) and e.get("pool") != "subjective"
    )


def _render_subjective_bottleneck(dim_scores: dict) -> None:
    try:
        health_breakdown = compute_health_breakdown(dim_scores)
        subjective_drag = _subjective_drag(health_breakdown)
        mechanical_drag = _mechanical_drag(health_breakdown)
        if subjective_drag <= mechanical_drag or subjective_drag <= 5.0:
            return
        print(colorize(
            f"\n  Subjective dimensions are the main bottleneck "
            f"(-{subjective_drag:.0f} pts vs -{mechanical_drag:.0f} pts mechanical).",
            "yellow",
        ))
        print(colorize(
            "  Code fixes alone won't close the gap — run "
            "`amussis review --prepare` and follow your "
            "skill doc's review workflow to re-score.",
            "yellow",
        ))
    except (ImportError, TypeError, ValueError, KeyError) as exc:
        log(f"  subjective bottleneck banner skipped: {exc}")


def _count_part(count: int, label: str) -> list[str]:
    return [f"{count} {label}"] if count else []


def _open_review_part(count: int) -> list[str]:
    if not count:
        return []
    return [f"{count} review work item{'s' if count != 1 else ''} open"]


def _coverage_open_part(coverage_open: int) -> list[str]:
    if coverage_open <= 0:
        return []
    verb = "needs" if coverage_open == 1 else "need"
    return [f"{pluralize(coverage_open, 'assessment request')} {verb} review"]


def _open_review_count(issues_scoped: dict) -> int:
    return sum(
        1
        for issue in issues_scoped.values()
        if issue.get("status") == Status.OPEN and issue.get("detector") == "review"
    )


def _subjective_summary_parts(
    *,
    followup,
    unassessed_subjective: list[str],
    subjective_entries: list[dict],
    issues_scoped: dict,
    coverage_open: int,
) -> list[str]:
    parts: list[str] = []
    low_dims = len(followup.low_assessed)
    unassessed_count = len(unassessed_subjective)
    stale_count = sum(1 for entry in subjective_entries if entry.get("stale"))
    open_review_count = _open_review_count(issues_scoped)
    if low_dims:
        parts.append(f"{low_dims} dimension{'s' if low_dims != 1 else ''} below target")
    parts.extend(_count_part(stale_count, "stale"))
    parts.extend(_count_part(unassessed_count, "unassessed"))
    parts.extend(_open_review_part(open_review_count))
    parts.extend(_coverage_open_part(coverage_open))
    return parts


def _objective_open(breakdown: QueueBreakdown | None, queue_total: int) -> bool:
    if breakdown is None:
        return queue_total > 0
    return breakdown.objective_backlog > 0 or breakdown.objective_actionable > 0


def _should_render_subjective_bottleneck(
    strict_score: float | None, dim_scores: dict, objective_open: bool
) -> bool:
    return strict_score is not None and bool(dim_scores) and not objective_open


def _print_cycle_tip(queue_total: int) -> None:
    if queue_total <= 10:
        return
    print(colorize(
        "\n  Tip: after structural fixes (splitting files, moving code), rescan to "
        "let cascade effects settle: `amussis scan --path .` — run it anytime; "
        "the cycle boundary fires when the queue drains.",
        "dim",
    ))


def _print_subjective_summary(parts: list[str]) -> None:
    if not parts:
        return
    print(colorize(f"\n  Subjective: {', '.join(parts)}.", "cyan"))
    print(colorize("  Run `amussis show subjective` for details.", "dim"))


def render_followup_nudges(
    state: dict,
    dim_scores: dict,
    issues_scoped: dict,
    *,
    strict_score: float | None,
    target_strict_score: float,
    queue_total: int = 0,
    plan_start_strict: float | None = None,
    plan_start_qualification: str | None = None,
    breakdown: QueueBreakdown | None = None,
) -> None:
    subjective_threshold = target_strict_score
    subjective_entries = scorecard_subjective(state, dim_scores)
    followup = build_subjective_followup(
        state,
        subjective_entries,
        threshold=subjective_threshold,
        max_quality_items=3,
        max_integrity_items=5,
    )
    unassessed_subjective = unassessed_subjective_dimensions(dim_scores)
    rendered_frozen = _render_frozen_queue_status(
        strict_score=strict_score,
        plan_start_strict=plan_start_strict,
        breakdown=breakdown,
        plan_start_qualification=plan_start_qualification,
    )
    if not rendered_frozen:
        from amussis.engine.state_api import blocking_open_ids

        _render_north_star(
            strict_score=strict_score,
            target_strict_score=target_strict_score,
            blocking_open=len(blocking_open_ids(issues_scoped)),
        )
    _render_live_queue_block(
        breakdown=breakdown,
        plan_start_strict=plan_start_strict,
    )

    objective_open = _objective_open(breakdown, queue_total)
    if _should_render_subjective_bottleneck(strict_score, dim_scores, objective_open):
        _render_subjective_bottleneck(dim_scores)

    for style, message in followup.integrity_lines:
        print(colorize(f"\n  {message}", style))

    _print_cycle_tip(queue_total)

    coverage_open, _coverage_reasons, _holistic_reasons = subjective_coverage_breakdown(
        issues_scoped
    )
    parts = _subjective_summary_parts(
        followup=followup,
        unassessed_subjective=unassessed_subjective,
        subjective_entries=subjective_entries,
        issues_scoped=issues_scoped,
        coverage_open=coverage_open,
    )
    _print_subjective_summary(parts)
