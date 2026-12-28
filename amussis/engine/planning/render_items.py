"""Plan item section rendering helpers."""

from __future__ import annotations

from collections import defaultdict

from amussis.base.config import target_strict_for_state
from amussis.engine.planning.types import PlanState
from amussis.engine.work_queue import (
    QueueBuildOptions,
    QueueContext,
    build_execution_queue,
)

build_work_queue = build_execution_queue


def _subjective_threshold_for_state(
    state: PlanState | dict | None, context: QueueContext | None = None
) -> float:
    if context is not None:
        return context.target_strict
    return target_strict_for_state(state)


def _is_subjective_queue_item(item: dict) -> bool:
    return item.get("kind") == "subjective_dimension" or (
        item.get("kind") == "issue" and item.get("detector") == "subjective_review"
    )


def _queue_item_lines(item: dict) -> list[str]:
    if _is_subjective_queue_item(item):
        lines = [
            f"- [ ] [subjective] {item.get('summary', '')}",
            f"      `{item.get('id', '')}`",
        ]
        if item.get("primary_command"):
            lines.append(f"      action: `{item['primary_command']}`")
        return lines

    conf_badge = f"[{item.get('confidence', 'medium')}]"
    return [
        f"- [ ] {conf_badge} {item.get('summary', '')}",
        f"      `{item.get('id', '')}`",
    ]


def _format_file_section(filepath: str, file_items: list) -> list[str]:
    display_path = "Codebase-wide" if filepath == "." else filepath
    lines = [f"### `{display_path}` ({len(file_items)} issues)", ""]
    for item in file_items:
        lines.extend(_queue_item_lines(item))
    lines.append("")
    return lines


def format_queue_item_sections(
    open_items: list[dict],
    *,
    include_header: bool = True,
) -> list[str]:
    """Render per-file sections from an already-built queue item list."""
    if not open_items:
        return []

    by_file: dict[str, list] = defaultdict(list)
    for item in open_items:
        by_file[item.get("file", ".")].append(item)

    lines: list[str] = []
    if include_header:
        lines.extend(
            [
                "---",
                f"## Open Items ({len(open_items)})",
                "",
            ]
        )

    sorted_files = sorted(by_file.items(), key=lambda item: (-len(item[1]), item[0]))
    for filepath, file_items in sorted_files:
        lines.extend(_format_file_section(filepath, file_items))
    return lines


def plan_item_sections(
    issues: dict,
    *,
    state: PlanState | None = None,
    plan: dict | None = None,
    context: QueueContext | None = None,
) -> list[str]:
    """Build per-file sections from the execution queue."""
    queue_state: PlanState | dict = state or {"issues": issues}
    if "issues" not in queue_state:
        queue_state = {**queue_state, "issues": issues}

    queue = build_work_queue(
        queue_state,
        options=QueueBuildOptions(
            count=None,
            status="open",
            include_subjective=True,
            subjective_threshold=_subjective_threshold_for_state(state, context),
            plan=plan,
            context=context,
        ),
    )
    return format_queue_item_sections(queue.get("items", []))


__all__ = ["plan_item_sections", "format_queue_item_sections"]
