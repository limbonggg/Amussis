"""Output helpers for the `next` command."""

from __future__ import annotations

import sys

import json
from collections.abc import Mapping, Sequence
from typing import Any

from amussis.app.commands.helpers.state import refuse_existing_output
from amussis.app.commands.next._serialize import (
    _deduplicated,
    _serialize_cluster_item,
    _serialize_issue_item_base,
    _valid_dependency_metadata,
)
from amussis.app.commands.next.render_support import behavioral_hotspot_multiplier
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import CommandError
from amussis.engine.work_queue import (
    ItemTemporal,
    SerializedClusterMember,
    SerializedQueueItem,
    WorkQueueItem,
    cluster_dependency_warnings,
    item_temporal,
)


def _apply_item_details(
    item: WorkQueueItem, serialized: SerializedQueueItem
) -> list[Any]:
    """Copy optional issue details and return dependency warnings."""
    if item.get("is_blocked"):
        serialized["is_blocked"] = True
    explain = item.get("explain")
    if explain is not None:
        serialized["explain"] = explain

    for key in ("queue_position", "plan_description", "plan_note"):
        value = item.get(key)
        if value:
            serialized[key] = value
    plan_cluster = coerce_mapping(item.get("plan_cluster"))
    if plan_cluster:
        cleaned_plan_cluster = dict(plan_cluster)
        for key in ("dependency_order", "priority", "execution_status"):
            cleaned_plan_cluster.pop(key, None)
        cleaned_plan_cluster.update(_valid_dependency_metadata(plan_cluster))
        if "depends_on_clusters" in cleaned_plan_cluster:
            cleaned_plan_cluster["depends_on_clusters"] = _deduplicated(
                coerce_sequence(cleaned_plan_cluster.get("depends_on_clusters"))
            )
        serialized["plan_cluster"] = cleaned_plan_cluster
    return coerce_sequence(item.get("dependency_warnings"))


def serialize_item(item: WorkQueueItem) -> SerializedQueueItem:
    """Build a serializable output dict from a queue item."""
    if item.get("kind") == "cluster":
        return _serialize_cluster_item(
            item,
            hotspot_fn=behavioral_hotspot_multiplier,
            item_temporal_fn=item_temporal,
        )

    serialized = _serialize_issue_item_base(
        item,
        hotspot_fn=behavioral_hotspot_multiplier,
        item_temporal_fn=item_temporal,
    )

    blocked_by = item.get("blocked_by")
    if blocked_by:
        serialized["blocked_by"] = blocked_by
    dependency_warnings = _apply_item_details(item, serialized)
    if dependency_warnings:
        serialized["dependency_warnings"] = list(dependency_warnings)
    if item.get("plan_skipped"):
        serialized["plan_skipped"] = True
        serialized["plan_skip_kind"] = item.get("plan_skip_kind", "temporary")
        skip_reason = item.get("plan_skip_reason")
        if skip_reason:
            serialized["plan_skip_reason"] = skip_reason

    return serialized


def _plan_has_summary_content(plan: Mapping[str, Any]) -> bool:
    if not plan:
        return False
    return bool(
        plan.get("queue_order")
        or plan.get("skipped")
        or plan.get("clusters")
    )


def _cluster_summary_entry(
    name: str,
    cluster: dict[str, Any],
    warnings_by_cluster: Mapping[str, list[str]],
) -> tuple[dict[str, Any], bool]:
    member_ids = set(coerce_sequence(cluster.get("issue_ids")))
    dependencies = _deduplicated(
        coerce_sequence(cluster.get("depends_on_clusters"))
    )
    cluster_summary: dict[str, Any] = {
        "name": name,
        "description": cluster.get("description"),
        "item_count": len(member_ids),
        "depends_on_clusters": dependencies,
    }
    for key, value in _valid_dependency_metadata(cluster).items():
        cluster_summary[key] = value
    if warnings_by_cluster.get(name):
        cluster_summary["dependency_warnings"] = warnings_by_cluster[name]
    return cluster_summary, bool(dependencies)


def _plan_summary_payload(
    plan: Mapping[str, Any], clusters_summary: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "active": True,
        "focus": plan.get("active_cluster"),
        "clusters": clusters_summary,
        "total_ordered": len(coerce_sequence(plan.get("queue_order"))),
        "total_skipped": len(coerce_mapping(plan.get("skipped"))),
        "plan_overrides_narrative": True,
    }


def _apply_plan_summary(
    payload: dict[str, Any],
    agent_notes: list[str],
    plan: Mapping[str, Any] | None,
    warnings_by_cluster: Mapping[str, list[str]],
) -> None:
    """Attach the living-plan summary and dependency guidance to *payload*."""
    if not plan or not _plan_has_summary_content(plan):
        return
    has_dependencies = False
    clusters_summary: list[dict[str, Any]] = []
    for name, cluster in coerce_mapping(plan.get("clusters")).items():
        cluster_summary, cluster_has_dependencies = _cluster_summary_entry(
            name, cluster, warnings_by_cluster
        )
        has_dependencies = has_dependencies or cluster_has_dependencies
        clusters_summary.append(cluster_summary)
    payload["plan"] = _plan_summary_payload(plan, clusters_summary)

    if has_dependencies:
        agent_notes.append(
            "Cluster dependencies are informational only: queue order and resolve "
            "eligibility are unchanged; file-edit independence is not proven."
        )


def _cluster_memberships(plan: Mapping[str, Any] | None) -> dict[str, list[str]]:
    memberships_by_issue: dict[str, list[str]] = {}
    if not plan:
        return memberships_by_issue
    for membership_name, raw_cluster in coerce_mapping(
        plan.get("clusters")
    ).items():
        if not isinstance(membership_name, str):
            continue
        for issue_id in coerce_sequence(
            coerce_mapping(raw_cluster).get("issue_ids")
        ):
            if isinstance(issue_id, str):
                memberships_by_issue.setdefault(issue_id, []).append(
                    membership_name
                )
    return memberships_by_issue


def _attach_cluster_warnings(
    serialized_item: dict[str, Any],
    warnings_by_cluster: Mapping[str, list[str]],
) -> None:
    cluster_name = serialized_item.get("cluster_name") or serialized_item.get("id")
    if isinstance(cluster_name, str) and warnings_by_cluster.get(cluster_name):
        serialized_item["dependency_warnings"] = warnings_by_cluster[cluster_name]


def _candidate_cluster_names(
    serialized_item: dict[str, Any],
    memberships_by_issue: Mapping[str, list[str]],
) -> list[str]:
    plan_cluster = coerce_mapping(serialized_item.get("plan_cluster"))
    stamped_name = plan_cluster.get("name")
    candidate_names: list[str] = []
    if isinstance(stamped_name, str) and stamped_name:
        candidate_names.append(stamped_name)
    item_id = serialized_item.get("id")
    if isinstance(item_id, str):
        candidate_names.extend(memberships_by_issue.get(item_id, []))
    return candidate_names


def _attach_issue_warnings(
    serialized_item: dict[str, Any],
    memberships_by_issue: Mapping[str, list[str]],
    warnings_by_cluster: Mapping[str, list[str]],
) -> None:
    names = _candidate_cluster_names(serialized_item, memberships_by_issue)
    for candidate_name in dict.fromkeys(names):
        candidate_warnings = warnings_by_cluster.get(candidate_name)
        if candidate_warnings:
            serialized_item["dependency_warnings"] = list(candidate_warnings)
            break


def _attach_dependency_warnings(
    serialized: list[dict[str, Any]],
    memberships_by_issue: Mapping[str, list[str]],
    warnings_by_cluster: Mapping[str, list[str]],
) -> None:
    for serialized_item in serialized:
        if serialized_item.get("kind") == "cluster":
            _attach_cluster_warnings(serialized_item, warnings_by_cluster)
        else:
            _attach_issue_warnings(
                serialized_item, memberships_by_issue, warnings_by_cluster
            )


def _query_queue_section(
    queue: Mapping[str, Any], items: Sequence[WorkQueueItem], command: str
) -> dict[str, Any]:
    mode = "execution" if command == "next" else command
    queue_section: dict[str, Any] = {
        "total": queue.get("total", len(items)),
        "mode": mode,
    }
    shown_total = queue.get("shown_total")
    if shown_total is not None:
        queue_section["shown_total"] = shown_total
    return queue_section


def _query_agent_notes(command: str) -> list[str]:
    if command == "backlog":
        return [
            "This is backlog discovery, not the active execution queue.",
            "Use `amussis next` for the current execution item.",
            "Do NOT treat backlog rank as permission to bypass the living plan.",
        ]
    return [
        "Do NOT use `amussis plan skip` unless the user explicitly asks you to skip an item.",
        "If you cannot fix an item, report it and move to the next one.",
        "For cluster items: if the autofix_hint finds 0 results, drill into individual issues with the primary_command.",
    ]


def build_query_payload(
    queue: Mapping[str, Any],
    items: Sequence[WorkQueueItem],
    *,
    command: str,
    narrative: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build JSON payload for query.json and non-terminal output modes."""
    serialized = [serialize_item(item) for item in items]
    warnings_by_cluster = cluster_dependency_warnings(plan)
    memberships_by_issue = _cluster_memberships(plan)
    _attach_dependency_warnings(serialized, memberships_by_issue, warnings_by_cluster)
    agent_notes = _query_agent_notes(command)
    payload: dict[str, Any] = {
        "command": command,
        "items": serialized,
        "queue": _query_queue_section(queue, items, command),
        "narrative": narrative,
        "agent_notes": agent_notes,
    }

    _apply_plan_summary(payload, agent_notes, plan, warnings_by_cluster)
    return payload


def format_markdown_for_command(
    items: Sequence[WorkQueueItem],
    *,
    command: str,
    queue_explanation: str | None = None,
) -> str:
    """Render queue items as markdown for the given queue surface."""
    heading = "# Amussis Execution Queue"
    if command == "backlog":
        heading = "# Amussis Backlog"
    lines = [heading, ""]
    if queue_explanation:
        lines.append("## Queue context")
        lines.append("")
        lines.append("```")
        lines.append(queue_explanation)
        lines.append("```")
        lines.append("")
    lines.extend([
        "| Kind | Confidence | Summary | Command |",
        "|------|------------|---------|---------|",
    ])
    for item in items:
        kind = item.get("kind", "issue") or "issue"
        conf = item.get("confidence", "medium")
        summary = str(item.get("summary") or "").replace("|", "\\|")
        command = str(item.get("primary_command") or "").replace("|", "\\|")
        hotspot = behavioral_hotspot_multiplier(item)
        if hotspot is not None:
            summary += f" (behavioral hotspot {hotspot:.2f}x priority)"
        lines.append(f"| {kind} | {conf} | {summary} | {command} |")
    lines.append("")
    return "\n".join(lines)


def format_output_document(
    output_format: str,
    payload: dict[str, Any],
    items: Sequence[WorkQueueItem],
    *,
    command: str = "next",
) -> str:
    """The document ``--output`` writes for *output_format*.

    ``--format md --output F`` used to write JSON: the file branch ran before
    the format was consulted, so the one combination the help text advertises
    ("Write JSON/Markdown to file (with --format json|md)") silently produced
    the other format. ``terminal`` has no document form, so it writes the JSON
    payload -- the machine artifact -- exactly as it always did.
    """
    if output_format == "md":
        return (
            format_markdown_for_command(
                items,
                command=command,
                queue_explanation=payload.get("queue_explanation"),
            )
            + "\n"
        )
    return json.dumps(payload, indent=2) + "\n"

def write_output_file(
    output_file: str,
    payload: dict[str, Any],
    item_count: int,
    *,
    safe_write_text_fn,
    colorize_fn,
    label: str = "queue output",
    output_format: str = "json",
    items: Sequence[WorkQueueItem] = (),
    command: str = "next",
) -> bool:
    """Persist payload to file and print a success hint.

    The confirmation goes to **stderr**: ``--output`` means the payload is the
    file, so stdout has nothing to carry. Printing it there made
    ``amussis next --output F | jq`` fail on prose, and a caller that asked
    for a file has no reason to expect a document on the pipe.

    A write failure does not print here: the caller's ``CommandError`` funnel
    prints exactly one error, so the detail travels in the exception rather
    than in a stderr line the funnel would duplicate.  An existing target is
    refused before writing so its bytes stay untouched.
    """
    refuse_existing_output(output_file)
    try:
        safe_write_text_fn(
            output_file,
            format_output_document(output_format, payload, items, command=command),
        )
        print(
            colorize_fn(
                f"Wrote {item_count} items to {output_file}", "green", stream=sys.stderr
            ),
            file=sys.stderr,
        )
    except OSError as exc:
        payload["output_error"] = str(exc)
        raise CommandError(
            f"Could not write {label} to {output_file}: {exc}"
        ) from exc
    return True


def emit_non_terminal_output(
    output_format: str,
    payload: dict[str, Any],
    items: Sequence[WorkQueueItem],
    *,
    command: str = "next",
) -> bool:
    """Render JSON/markdown output variants."""
    queue_explanation = payload.get("queue_explanation")
    renderers = {
        "json": lambda: print(json.dumps(payload, indent=2)),
        "md": lambda: print(format_markdown_for_command(
            items, command=command, queue_explanation=queue_explanation,
        )),
    }
    renderer = renderers.get(output_format)
    if renderer is None:
        return False
    renderer()
    return True


def next_error_payload(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a ``--format json`` request.

    ``{"error": {"code", "exit_code", "message", "details"}}`` — the same
    envelope ``status --json`` writes, so one consumer can read both commands.
    Without it, a refused ``next --format json`` leaves stdout *empty*: the
    process exits 3 and the only explanation is prose on stderr, which a JSON
    caller has no reason to read. ``jq`` on that stdout gets nothing at all and
    cannot tell "refused" from "the tool crashed before it printed".
    """
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details or {}),
        }
    }


__all__ = [
    "build_query_payload",
    "emit_non_terminal_output",
    "next_error_payload",
    "format_markdown_for_command",
    "format_output_document",
    "serialize_item",
    "write_output_file",
]
