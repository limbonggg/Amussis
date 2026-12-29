"""Helpers extracted from scan reporting agent context."""

from __future__ import annotations

from typing import Any

from amussis.base.output.terminal import safe_display
from amussis.base.rounding import display_delta, display_score
from amussis.intelligence.narrative.served_queue import subjective_review_head
from amussis.state_io import StateModel


def _drag_value(entry: dict) -> float:
    return float(entry.get("overall_drag", 0) or 0)


def _positive_drags(breakdown: dict[str, Any]) -> list[dict]:
    entries = breakdown.get("entries", [])
    drags = [
        entry
        for entry in entries
        if isinstance(entry, dict) and _drag_value(entry) > 0.01
    ]
    return sorted(drags, key=lambda entry: -_drag_value(entry))


def _print_drag_entry(entry: dict) -> None:
    score = display_score(float(entry["score"]))
    print(
        f"  - {safe_display(entry['name'], limit=0)}: "
        f"-{float(entry['overall_drag']):.2f} pts "
        f"(score {score:.1f}%, "
        f"{float(entry['pool_share'])*100:.1f}% of "
        f"{safe_display(entry['pool'], limit=0)} pool)"
    )


def _print_drag_section(drags: list[dict]) -> None:
    print("Biggest score drags (fixing these dimensions has the most impact):")
    for entry in drags[:5]:
        _print_drag_entry(entry)
    print()


def _stats_ignored_counts(
    diff: dict[str, Any] | None,
) -> tuple[Any, Any]:
    if not diff:
        return 0, 0
    return diff.get("ignored", 0), diff.get("ignore_patterns", 0)


def _strict_gap(
    overall_score: float | None, strict_score: float | None
) -> float:
    if overall_score is not None and strict_score is not None:
        return display_delta(overall_score, strict_score)
    return 0.0


def _print_stats_ignored(ignored: Any, ignore_pats: Any, strict_gap: float) -> None:
    print(
        f"Ignored: {ignored} (by {ignore_pats} patterns) | "
        f"Strict vs lenient: {strict_gap} pts"
    )
    print("Focus on strict score — wontfix and ignore inflate the lenient score.")


def _narrative_top_action(
    actions: list[Any],
    state: StateModel | None,
    plan: dict[str, Any] | None,
) -> str:
    review_head = (
        subjective_review_head(state, plan)
        if state is not None and plan
        else None
    )
    if review_head is not None:
        summary = safe_display(str(review_head.get("summary", "")), limit=0)
        return f"`amussis next` — {summary or 'subjective review'}"
    top = actions[0]
    return f"`{top['command']}` — {top['description']}"


def _plan_snapshot_fields(loaded_plan: dict[str, Any]) -> dict[str, object]:
    queue_order = loaded_plan.get("queue_order")
    clusters = loaded_plan.get("clusters")
    skipped = loaded_plan.get("skipped")
    active = loaded_plan.get("active_cluster")
    return {
        "queue_order": queue_order if isinstance(queue_order, list) else [],
        "clusters": clusters if isinstance(clusters, dict) else {},
        "skipped": skipped if isinstance(skipped, dict) else {},
        "active_cluster": active if isinstance(active, str) and active else None,
    }
