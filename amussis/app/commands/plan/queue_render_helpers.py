"""Pure and output helpers for the plan queue renderer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from amussis.app.commands.helpers.queue_progress import (
    cluster_absent_from_execution_reason,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.output.emit import emit_document
from amussis.engine.scorecard.projection import scorecard_dimensions_payload
from amussis.state_scoring import measured_score_snapshot


def apply_score_payload(
    payload: dict[str, Any],
    state: dict[str, Any],
    score_snapshot_fn: Callable[[dict[str, Any]], Any] = measured_score_snapshot,
    dimensions_fn: Callable[..., list[dict[str, Any]]] = scorecard_dimensions_payload,
) -> None:
    scores = score_snapshot_fn(state)
    payload["overall_score"] = getattr(
        scores, "overall", state.get("overall_score")
    )
    payload["objective_score"] = getattr(
        scores, "objective", state.get("objective_score")
    )
    payload["strict_score"] = getattr(
        scores, "strict", state.get("strict_score")
    )
    payload["scorecard_dimensions"] = dimensions_fn(
        state,
        dim_scores=coerce_mapping(state.get("dimension_scores")),
    )
    payload["subjective_measures"] = [
        row for row in payload["scorecard_dimensions"] if row.get("subjective")
    ]


def queue_counts(
    items: list[dict[str, Any]], plan: dict[str, Any]
) -> tuple[int, int, int, int]:
    total = len(items)
    skipped_count = sum(1 for it in items if it.get("plan_skipped"))
    plan_skipped_total = len(coerce_mapping(plan.get("skipped")))
    subjective = sum(
        1 for it in items if it.get("kind") == "subjective_dimension"
    )
    return total, skipped_count, plan_skipped_total, subjective


def row_fields(item: dict[str, Any]) -> tuple[str, str, str, str] | None:
    kind = item.get("kind", "issue")
    if kind == "workflow_stage":
        blocked_tag = " [blocked]" if item.get("is_blocked", False) else ""
        summary = f"[TRIAGE] {item.get('summary', '')}{blocked_tag}"
        return "—", "planning", summary, ""
    if kind == "workflow_action":
        return "—", "workflow", item.get("summary", ""), ""
    if kind == "cluster":
        return None
    conf_str = item.get("confidence", "medium")
    detector = item.get("detector", "")
    summary = item.get("summary", "")
    plan_cluster = item.get("plan_cluster")
    cluster_name = (
        plan_cluster.get("name", "")
        if isinstance(plan_cluster, dict)
        else ""
    )
    return conf_str, detector, summary, cluster_name


def plan_for_narrative(plan: dict[str, Any]) -> dict[str, Any] | None:
    if (
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
        or plan.get("skipped")
    ):
        return plan
    return None


def queue_filter_map(
    effective_cluster: str | None,
    include_skipped: bool,
    sort_by: str,
) -> dict[str, object]:
    filters: dict[str, object] = {}
    if effective_cluster:
        filters["cluster"] = effective_cluster
    if include_skipped:
        filters["include_skipped"] = True
    if sort_by != "priority":
        filters["sort"] = sort_by
    return filters


def empty_queue_lines(
    plan: dict[str, Any], effective_cluster: str | None
) -> list[tuple[str, str]]:
    if not effective_cluster:
        return [("\n  Queue is empty.", "green")]
    lines = [
        (f"\n  No items match cluster '{effective_cluster}'.", "green")
    ]
    reason = cluster_absent_from_execution_reason(plan, effective_cluster)
    if reason:
        lines.append((f"  {reason}", "dim"))
    return lines


def emit_queue_json(
    *,
    args: Any,
    state: dict[str, Any],
    settings: Any,
    plan: dict[str, Any],
    queue: dict[str, Any],
    items: list[dict[str, Any]],
    display_items: list[dict[str, Any]],
    effective_cluster: str | None,
    include_skipped: bool,
    sort_by: str,
    top: int,
    payload_builder: Any,
) -> None:
    payload = payload_builder(
        args=args,
        state=state,
        settings=settings,
        plan=plan,
        queue=queue,
        items=items,
        display_items=display_items,
        effective_cluster=effective_cluster,
        include_skipped=include_skipped,
        sort_by=sort_by,
        top=top,
    )
    emit_document(payload)
