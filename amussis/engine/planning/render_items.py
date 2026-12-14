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


def format_queue_item_sections(
    open_items: list[dict],
    *,
    include_header: bool = True,
) -> list[str]:
    """Render per-file sections from an already-built queue item list."""
    by_file: dict[str, list] = defaultdict(list)
    for item in open_items:
        by_file[item.get("file", ".")].append(item)

    lines: list[str] = []
    total_count = len(open_items)
    if not open_items:
        return lines

    if include_header:
        lines.extend(
            [
                "---",
                f"## Open Items ({total_count})",
                "",
            ]
        )

    sorted_files = sorted(by_file.items(), key=lambda item: (-len(item[1]), item[0]))
    for filepath, file_items in sorted_files:
        display_path = "Codebase-wide" if filepath == "." else filepath
        lines.append(f"### `{display_path}` ({len(file_items)} issues)")
        lines.append("")
        for item in file_items:
            if item.get("kind") == "subjective_dimension" or (
                item.get("kind") == "issue"
                and item.get("detector") == "subjective_review"
            ):
                lines.append(f"- [ ] [subjective] {item.get('summary', '')}")
                lines.append(f"      `{item.get('id', '')}`")
                if item.get("primary_command"):
                    lines.append(f"      action: `{item['primary_command']}`")
                continue

            conf_badge = f"[{item.get('confidence', 'medium')}]"
            lines.append(f"- [ ] {conf_badge} {item.get('summary', '')}")
            lines.append(f"      `{item.get('id', '')}`")
        lines.append("")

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
