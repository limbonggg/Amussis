"""Output helpers for the `next` command."""

from __future__ import annotations

import sys

import json
from collections.abc import Mapping, Sequence
from typing import Any

from amussis.app.commands.helpers.state import refuse_existing_output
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

_CLUSTER_MEMBER_SAMPLE_LIMIT = 25


def _deduplicated(values: Sequence[Any]) -> list[str]:
    """Order-preserving dedup of string declared dependencies."""
    deduped: list[str] = []
    for value in values:
        if isinstance(value, str) and value not in deduped:
            deduped.append(value)
    return deduped


def _valid_dependency_metadata(source: Mapping[str, Any]) -> dict[str, Any]:
    """Only typed int/int/str dependency metadata crosses into output."""
    metadata: dict[str, Any] = {}
    for key in ("dependency_order", "priority"):
        value = source.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            metadata[key] = value
    execution_status = source.get("execution_status")
    if isinstance(execution_status, str):
        metadata["execution_status"] = execution_status
    return metadata


def _temporal_of(item: WorkQueueItem) -> ItemTemporal | None:
    """Temporal provenance for work-item kinds; ``None`` for synthetic items.

    Synthetic queue items (workflow stages, subjective dimensions,
    clusters) carry no persisted work-item history, so stamping them
    with a fabricated "never resolved" would claim a history they do
    not have. Only concrete issue items — and cluster members, which are
    issues — get the block.
    """
    if item.get("kind") not in (None, "issue"):
        return None
    return ItemTemporal(**item_temporal(item))


def _serialize_cluster_member(member: WorkQueueItem) -> SerializedClusterMember:
    """Serialize a cluster member without nested plan metadata."""
    serialized: SerializedClusterMember = {
        "id": member.get("id"),
        "confidence": member.get("confidence"),
        "detector": member.get("detector"),
        "file": member.get("file"),
        "summary": member.get("summary"),
        "status": member.get("status"),
    }
    serialized["kind"] = member.get("kind", "issue")
    serialized["primary_command"] = member.get("primary_command")
    member_temporal = _temporal_of(member)
    if member_temporal is not None:
        serialized["temporal"] = member_temporal
    hotspot = behavioral_hotspot_multiplier(member)
    if hotspot is not None:
        serialized["behavioral_hotspot"] = hotspot
    return serialized


def _serialize_cluster_item(item: WorkQueueItem) -> SerializedQueueItem:
    """Serialize cluster queue meta-items with sampled members."""
    members_raw = item.get("members", [])
    serialized_members = [
        _serialize_cluster_member(member)
        for member in members_raw[:_CLUSTER_MEMBER_SAMPLE_LIMIT]
    ]
    member_count = int(item.get("member_count", len(members_raw)))
    serialized_cluster: SerializedQueueItem = {
        "id": item.get("id"),
        "action_type": item.get("action_type", "manual_fix"),
        "summary": item.get("summary"),
        "member_count": member_count,
        "members": serialized_members,
        "cluster_name": item.get("cluster_name", item.get("id")),
        "cluster_auto": item.get("cluster_auto", True),
        "detector": item.get("detector"),
        "depends_on_clusters": _deduplicated(
            coerce_sequence(item.get("depends_on_clusters"))
        ),
    }
    serialized_cluster["kind"] = "cluster"
    serialized_cluster["primary_command"] = item.get("primary_command")
    queue_position = item.get("queue_position")
    if queue_position:
        serialized_cluster["queue_position"] = queue_position
    if member_count > len(serialized_members):
        serialized_cluster["members_truncated"] = True
        serialized_cluster["members_sample_limit"] = _CLUSTER_MEMBER_SAMPLE_LIMIT

    autofix_hint = item.get("autofix_hint")
    if autofix_hint:
        serialized_cluster["autofix_hint"] = autofix_hint
    action_steps = coerce_sequence(item.get("action_steps"))
    if action_steps:
        serialized_cluster["action_steps"] = action_steps
    for key, value in _valid_dependency_metadata(item).items():
        serialized_cluster[key] = value
    dependency_warnings = coerce_sequence(item.get("dependency_warnings"))
    if dependency_warnings:
        serialized_cluster["dependency_warnings"] = list(dependency_warnings)
    return serialized_cluster


def _serialize_issue_item_base(item: WorkQueueItem) -> SerializedQueueItem:
    """Serialize core issue fields shared across output modes."""
    serialized: SerializedQueueItem = {
        "id": item.get("id"),
        "confidence": item.get("confidence"),
        "detector": item.get("detector"),
        "file": item.get("file"),
        "summary": item.get("summary"),
        "detail": coerce_mapping(item.get("detail")),
        "status": item.get("status"),
    }
    serialized["kind"] = item.get("kind", "issue")
    serialized["primary_command"] = item.get("primary_command")
    temporal = _temporal_of(item)
    if temporal is not None:
        serialized["temporal"] = temporal
    hotspot = behavioral_hotspot_multiplier(item)
    if hotspot is not None:
        serialized["behavioral_hotspot"] = hotspot
    return serialized


def serialize_item(item: WorkQueueItem) -> SerializedQueueItem:
    """Build a serializable output dict from a queue item."""
    if item.get("kind") == "cluster":
        return _serialize_cluster_item(item)

    serialized = _serialize_issue_item_base(item)

    blocked_by = item.get("blocked_by")
    if blocked_by:
        serialized["blocked_by"] = blocked_by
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
    dependency_warnings = coerce_sequence(item.get("dependency_warnings"))
    if dependency_warnings:
        serialized["dependency_warnings"] = list(dependency_warnings)
    if item.get("plan_skipped"):
        serialized["plan_skipped"] = True
        serialized["plan_skip_kind"] = item.get("plan_skip_kind", "temporary")
        skip_reason = item.get("plan_skip_reason")
        if skip_reason:
            serialized["plan_skip_reason"] = skip_reason

    return serialized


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
    memberships_by_issue: dict[str, list[str]] = {}
    if plan:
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
    for serialized_item in serialized:
        if serialized_item.get("kind") == "cluster":
            cluster_name = serialized_item.get("cluster_name") or serialized_item.get(
                "id"
            )
            if isinstance(cluster_name, str) and warnings_by_cluster.get(cluster_name):
                serialized_item["dependency_warnings"] = warnings_by_cluster[
                    cluster_name
                ]
            continue
        plan_cluster = coerce_mapping(serialized_item.get("plan_cluster"))
        stamped_name = plan_cluster.get("name")
        candidate_names: list[str] = []
        if isinstance(stamped_name, str) and stamped_name:
            candidate_names.append(stamped_name)
        item_id = serialized_item.get("id")
        if isinstance(item_id, str):
            candidate_names.extend(memberships_by_issue.get(item_id, []))
        for candidate_name in dict.fromkeys(candidate_names):
            candidate_warnings = warnings_by_cluster.get(candidate_name)
            if candidate_warnings:
                serialized_item["dependency_warnings"] = list(candidate_warnings)
                break

    mode = "execution" if command == "next" else command
    queue_section: dict[str, Any] = {
        "total": queue.get("total", len(items)),
        "mode": mode,
    }
    shown_total = queue.get("shown_total")
    if shown_total is not None:
        queue_section["shown_total"] = shown_total

    agent_notes = [
        "Do NOT use `amussis plan skip` unless the user explicitly asks you to skip an item.",
        "If you cannot fix an item, report it and move to the next one.",
        "For cluster items: if the autofix_hint finds 0 results, drill into individual issues with the primary_command.",
    ]
    if command == "backlog":
        agent_notes = [
            "This is backlog discovery, not the active execution queue.",
            "Use `amussis next` for the current execution item.",
            "Do NOT treat backlog rank as permission to bypass the living plan.",
        ]

    payload: dict[str, Any] = {
        "command": command,
        "items": serialized,
        "queue": queue_section,
        "narrative": narrative,
        "agent_notes": agent_notes,
    }

    has_dependencies = False
    if plan and (
        plan.get("queue_order")
        or plan.get("skipped")
        or plan.get("clusters")
    ):
        clusters_summary = []
        for name, cluster in coerce_mapping(plan.get("clusters")).items():
            member_ids = set(coerce_sequence(cluster.get("issue_ids")))
            dependencies = _deduplicated(
                coerce_sequence(cluster.get("depends_on_clusters"))
            )
            has_dependencies = has_dependencies or bool(dependencies)
            cluster_summary = {
                "name": name,
                "description": cluster.get("description"),
                "item_count": len(member_ids),
                "depends_on_clusters": dependencies,
            }
            for key, value in _valid_dependency_metadata(cluster).items():
                cluster_summary[key] = value
            if warnings_by_cluster.get(name):
                cluster_summary["dependency_warnings"] = warnings_by_cluster[name]
            clusters_summary.append(cluster_summary)
        payload["plan"] = {
            "active": True,
            "focus": plan.get("active_cluster"),
            "clusters": clusters_summary,
            "total_ordered": len(coerce_sequence(plan.get("queue_order"))),
            "total_skipped": len(coerce_mapping(plan.get("skipped"))),
            "plan_overrides_narrative": True,
        }

    if has_dependencies:
        agent_notes.append(
            "Cluster dependencies are informational only: queue order and resolve "
            "eligibility are unchanged; file-edit independence is not proven."
        )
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
