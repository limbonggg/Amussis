"""I/O-oriented status render helpers."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.state_io import StateModel
from amussis.app.commands.helpers.query import write_query
from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_optional_mapping,
    coerce_sequence,
)
from amussis.base.output.terminal import (
    colorize,
    format_count_cell,
    format_percent_cell,
    print_table,
)
from amussis.state_ops import open_scope_breakdown
from amussis.state_scoring import compute_health_breakdown
from amussis.state_io import work_items_of
from amussis.app.commands.helpers.by_language import scan_totals
from amussis.engine.contracts.state_reads import scan_path_of


def _status_plan_payload(plan: dict | None) -> dict:
    if not plan:
        return {}
    if not (plan.get("queue_order") or plan.get("clusters") or plan.get("skipped")):
        return {}
    return {
        "plan": {
            "active": True,
            "focus": plan.get("active_cluster"),
            "total_ordered": len(coerce_sequence(plan.get("queue_order"))),
            "total_skipped": len(coerce_mapping(plan.get("skipped"))),
            "plan_overrides_narrative": True,
        }
    }


def _suppression_style(last_pct: float) -> str:
    if last_pct >= 30:
        return "red"
    if last_pct >= 10:
        return "yellow"
    return "dim"


def _tier_percent(ts: dict) -> float | None:
    """Strict pass rate for one tier, or ``None`` when it cannot be computed.

    Every count is persisted input: one unreadable value makes the total
    unknown, and a percentage over a partial total would overstate progress.
    A tier with no recorded stats has no total at all -- it was never measured.
    """
    counts = [coerce_count(value) for value in ts.values()]
    if any(count is None for count in counts):
        return None
    total = sum(counts)
    resolved = _resolved_counts(ts)
    if total <= 0 or resolved is None:
        return None
    return resolved / total * 100


def _resolved_counts(ts: dict) -> int | None:
    """Issues that count as resolved in the strict rate, or ``None`` if unknown."""
    fixed = coerce_count(ts.get("fixed"))
    auto_resolved = coerce_count(ts.get("auto_resolved"))
    false_positive = coerce_count(ts.get("false_positive"))
    if fixed is None or auto_resolved is None or false_positive is None:
        return None
    return fixed + auto_resolved + false_positive


def _fixed_count_cell(ts: dict) -> str:
    """``fixed + auto_resolved`` in one cell, or ``n/a`` when either is unreadable."""
    fixed = coerce_count(ts.get("fixed"))
    auto_resolved = coerce_count(ts.get("auto_resolved"))
    if fixed is None or auto_resolved is None:
        return format_count_cell(None, width=6)
    return format_count_cell(fixed + auto_resolved, width=6)


def show_tier_progress_table(by_tier: dict) -> None:
    """Fallback display when dimension scores are unavailable.

    A tier absent from ``by_tier`` was never measured: its row reads ``n/a``
    and draws an empty bar. It used to fall back to ``{}``, whose zero total
    fell through to ``100%`` with a full green bar -- four perfect scores for
    four tiers nobody scanned, next to a notice that the state was
    reconstructed and a headline that says the score is unavailable.
    """
    rows = []
    bar_len = 20
    for tier_num in [1, 2, 3, 4]:
        ts = coerce_mapping(by_tier.get(str(tier_num)))
        percent = _tier_percent(ts)
        filled = round(percent / 100 * bar_len) if percent is not None else 0
        bar = colorize("█" * filled, "green") + colorize("░" * (bar_len - filled), "dim")
        rows.append(
            [
                f"Tier {tier_num}",
                bar,
                format_percent_cell(percent, width=6),
                format_count_cell(ts.get("open"), width=6),
                _fixed_count_cell(ts),
                format_count_cell(ts.get("wontfix"), width=6),
            ]
        )
    print_table(
        ["Tier", "Strict Progress", "%", "Open", "Fixed", "Debt"],
        rows,
        [40, 22, 7, 6, 6, 6],
    )


def status_next_command(narrative: dict) -> str:
    actions = narrative.get("actions", [])
    return actions[0]["command"] if actions else "amussis next --count 20"


@dataclass(frozen=True)
class StatusQueryRequest:
    state: StateModel
    stats: dict
    by_tier: dict
    dim_scores: dict
    scorecard_dims: list[dict]
    subjective_measures: list[dict]
    suppression: dict
    narrative: dict
    ignores: list[str]
    overall_score: float | None
    objective_score: float | None
    strict_score: float | None
    verified_strict_score: float | None
    plan: dict | None = None


def write_status_query(request: StatusQueryRequest) -> None:
    state = request.state
    stats = request.stats
    by_tier = request.by_tier
    dim_scores = request.dim_scores
    scorecard_dims = request.scorecard_dims
    subjective_measures = request.subjective_measures
    suppression = request.suppression
    narrative = request.narrative
    ignores = request.ignores
    overall_score = request.overall_score
    objective_score = request.objective_score
    strict_score = request.strict_score
    verified_strict_score = request.verified_strict_score
    plan = request.plan

    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    open_scope = (
        open_scope_breakdown(issues, scan_path_of(state))
        if isinstance(issues, dict)
        else None
    )
    scan_total, scan_stamp = scan_totals(state)
    write_query(
        {
            "command": "status",
            "overall_score": overall_score,
            "objective_score": objective_score,
            "strict_score": strict_score,
            "verified_strict_score": verified_strict_score,
            "dimension_scores": dim_scores,
            "scorecard_dimensions": scorecard_dims,
            "subjective_measures": subjective_measures,
            "stats": stats,
            "scan_count": scan_total,
            "last_scan": scan_stamp,
            "last_measurement_scan": (
                (state.get("scan_metadata") or {}).get("last_measurement_scan")
                if isinstance(state.get("scan_metadata"), dict)
                else None
            ),
            "scan_metadata": coerce_mapping(state.get("scan_metadata")),
            "score_confidence": coerce_optional_mapping(
                state.get("score_confidence")
            ),
            "scan_coverage": coerce_optional_mapping(state.get("scan_coverage")),
            "by_tier": by_tier,
            "ignores": ignores,
            "suppression": suppression,
            "potentials": state.get("potentials"),
            "codebase_metrics": state.get("codebase_metrics"),
            "open_scope": open_scope,
            "score_breakdown": compute_health_breakdown(dim_scores) if dim_scores else None,
            "next_command": status_next_command(narrative),
            "score_temporality": narrative.get("score_temporality"),
            "narrative": narrative,
            **_status_plan_payload(plan),
        }
    )


def _last_scan_suppression_line(suppression: dict) -> tuple[str, str] | None:
    last_ignored = int(suppression.get("last_ignored", 0) or 0)
    last_raw = int(suppression.get("last_raw_issues", 0) or 0)
    last_pct = float(suppression.get("last_suppressed_pct", 0.0) or 0.0)
    if last_raw > 0:
        return (
            f"  Ignore suppression (last scan): {last_ignored}/{last_raw} issues hidden ({last_pct:.1f}%)",
            _suppression_style(last_pct),
        )
    if suppression.get("recent_scans", 0):
        return ("  Ignore suppression (last scan): 0 issues hidden", "dim")
    return None


def _recent_suppression_line(suppression: dict) -> str | None:
    recent_scans = int(suppression.get("recent_scans", 0) or 0)
    recent_raw = int(suppression.get("recent_raw_issues", 0) or 0)
    if recent_scans <= 1 or recent_raw <= 0:
        return None
    recent_ignored = int(suppression.get("recent_ignored", 0) or 0)
    recent_pct = float(suppression.get("recent_suppressed_pct", 0.0) or 0.0)
    return (
        f"    Recent ({recent_scans} scans): {recent_ignored}/{recent_raw} issues hidden "
        f"({recent_pct:.1f}%)"
    )


def show_ignore_summary(ignores: list[str], suppression: dict) -> None:
    """Show ignore list plus suppression accountability from recent scans."""
    print(colorize(f"\n  Ignore list ({len(ignores)}):", "dim"))
    for pattern in ignores[:10]:
        print(colorize(f"    {pattern}", "dim"))

    last_scan_line = _last_scan_suppression_line(suppression)
    if last_scan_line is not None:
        text, style = last_scan_line
        print(colorize(text, style))

    recent_line = _recent_suppression_line(suppression)
    if recent_line is not None:
        print(colorize(recent_line, "dim"))


__all__ = [
    "StatusQueryRequest",
    "show_ignore_summary",
    "show_tier_progress_table",
    "status_next_command",
    "write_status_query",
]
