"""Section render helpers for markdown planning output."""

from __future__ import annotations

from collections import defaultdict

from amussis.base.coercions import (
    coerce_mapping,
    coerce_number,
    coerce_sequence,
    coerce_text,
)
from amussis.base.enums import Status
from amussis.engine.plan_ops import (
    SKIP_KIND_SECTION_LABELS,
    USER_SKIP_KINDS,
    get_issue_description,
    get_issue_note,
)


def summary_lines(stats: dict) -> list[str]:
    """One line summarizing how much of the backlog was addressed.

    ``stats`` is persisted input: a status count can be a string, ``null``, or
    a container. A count that is not a number reads as 0, which keeps the line
    renderable without inventing work that was never recorded.
    """
    counts = {
        key: int(coerce_number(stats.get(key), default=0.0))
        for key in (
            "open",
            "fixed",
            "wontfix",
            "auto_resolved",
            "deferred",
            "triaged_out",
        )
    }
    open_count = counts["open"]
    deferred_count = counts["deferred"] + counts["triaged_out"]
    total_issues = sum(counts.values())
    addressed = total_issues - open_count - deferred_count
    pct = round(addressed / total_issues * 100) if total_issues else 100
    deferred_note = f" · {deferred_count} deferred" if deferred_count else ""
    return [
        f"- **{open_count} open** / {total_issues} total ({pct}% addressed{deferred_note})",
        "",
    ]


def _status_count_lines(addressed: list[dict]) -> list[str]:
    by_status: dict[str, int] = defaultdict(int)
    for issue in addressed:
        by_status[issue["status"]] += 1
    return [f"- **{status}**: {count}" for status, count in sorted(by_status.items())]


def _is_explained_wontfix(issue: dict) -> bool:
    return issue["status"] == Status.WONTFIX and bool(issue.get("note"))


def _wontfix_lines(addressed: list[dict]) -> list[str]:
    wontfix = [issue for issue in addressed if _is_explained_wontfix(issue)]
    if not wontfix:
        return []
    lines: list[str] = ["", "### Wontfix (with explanations)", ""]
    for issue in wontfix[:30]:
        lines.append(f"- `{issue['id']}` — {issue['note']}")
    return lines


def addressed_section(issues: dict) -> list[str]:
    addressed = [issue for issue in issues.values() if issue["status"] != Status.OPEN]
    if not addressed:
        return []

    lines: list[str] = ["---", "## Addressed", ""]
    lines.extend(_status_count_lines(addressed))
    lines.extend(_wontfix_lines(addressed))
    lines.append("")
    return lines


def format_plan_item(item: dict, plan: dict) -> list[str]:
    """Render a single plan item as markdown lines.

    Always returns a list, never ``None``: every caller does
    ``lines.extend(format_plan_item(...))``, so a ``None`` return would raise
    ``TypeError`` instead of rendering a section. ``tests/plan/
    test_render_sections_direct.py`` pins that contract.
    """
    confidence = item.get("confidence", "medium")
    summary = item.get("summary", "")
    item_id = item.get("id", "")

    lines: list[str] = [f"- [ ] [{confidence}] {summary}"]
    description = get_issue_description(plan, item_id)
    if description:
        lines.append(f"      → {description}")
    lines.append(f"      `{item_id}`")
    note = get_issue_note(plan, item_id)
    if note:
        lines.append(f"      Note: {note}")
    return lines


def _split_skipped_ids(skipped: dict) -> tuple[set[str], set[str]]:
    user_skipped_ids: set[str] = set()
    system_skipped_ids: set[str] = set()
    for issue_id, entry in skipped.items():
        kind = coerce_text(coerce_mapping(entry).get("kind")) or "temporary"
        if kind in USER_SKIP_KINDS:
            user_skipped_ids.add(issue_id)
        else:
            system_skipped_ids.add(issue_id)
    return user_skipped_ids, system_skipped_ids


def _effective_clusters(plan: dict, clusters: dict) -> dict[str, str]:
    overrides: dict = coerce_mapping(plan.get("overrides"))
    effective_cluster: dict[str, str] = {}
    for issue_id, ov in overrides.items():
        ov_cluster = ov.get("cluster")
        if ov_cluster and ov_cluster in clusters:
            effective_cluster[issue_id] = ov_cluster
    return effective_cluster


def _rendered_queue_ids(
    queue_order: list[str], by_id: dict, visible_ids: set[str]
) -> list[str]:
    return [qid for qid in queue_order if qid in by_id and qid in visible_ids]


def _ghost_ids(
    queue_order: list[str],
    ordered_ids: set[str],
    by_id: dict,
    system_skipped_ids: set[str],
    plan: dict,
) -> list[str]:
    ghost_ids: list[str] = []
    for qid in queue_order:
        if qid not in ordered_ids:
            continue
        if qid in by_id and qid not in system_skipped_ids:
            continue
        if _id_covered_elsewhere(qid, plan):
            continue
        ghost_ids.append(qid)
    return ghost_ids


def _cluster_members(
    clusters: dict,
    visible_ids: set[str],
    by_id: dict,
    effective_cluster: dict[str, str],
    queue_pos: dict[str, int],
) -> dict[str, list[str]]:
    cluster_members: dict[str, list[str]] = {}
    for cluster_name, cluster in clusters.items():
        members = [
            issue_id
            for issue_id in coerce_sequence(cluster.get("issue_ids"))
            if issue_id in visible_ids
            and issue_id in by_id
            and effective_cluster.get(issue_id, cluster_name) == cluster_name
        ]
        members.sort(key=lambda x: queue_pos.get(x, float("inf")))
        if members:
            cluster_members[cluster_name] = members
    return cluster_members


def _append_cluster_section(
    lines: list[str],
    cluster_name: str,
    cluster: dict,
    member_ids: list[str],
    by_id: dict,
    plan: dict,
    emitted: set[str],
) -> None:
    desc = cluster.get("description") or ""
    lines.append(f"### Cluster: {cluster_name}")
    if desc:
        lines.append(f"> {desc}")
    lines.append("")
    for issue_id in member_ids:
        item = by_id.get(issue_id)
        if item:
            lines.extend(format_plan_item(item, plan))
            emitted.add(issue_id)
    lines.append("")


def _unclustered_ids(
    queue_order: list[str],
    visible_ids: set[str],
    emitted: set[str],
    by_id: dict,
) -> list[str]:
    return [
        issue_id
        for issue_id in queue_order
        if issue_id in visible_ids and issue_id not in emitted and issue_id in by_id
    ]


def _has_cluster_issue_ids(clusters: dict) -> bool:
    return any(cluster.get("issue_ids") for cluster in clusters.values())


def _append_unclustered_section(
    lines: list[str],
    queue_order: list[str],
    visible_ids: set[str],
    emitted: set[str],
    by_id: dict,
    clusters: dict,
    plan: dict,
) -> None:
    unclustered = _unclustered_ids(queue_order, visible_ids, emitted, by_id)
    if not unclustered:
        return
    if _has_cluster_issue_ids(clusters):
        lines.append("### (unclustered ordered items)")
        lines.append("")
    for issue_id in unclustered:
        item = by_id.get(issue_id)
        if item:
            lines.extend(format_plan_item(item, plan))
    lines.append("")


def _append_ghost_disclosure(lines: list[str], ghost_ids: list[str]) -> None:
    if not ghost_ids:
        return
    lines.append(
        f"*{len(ghost_ids)} queued ID(s) not shown (no other plan surface "
        "renders them):* " + ", ".join(f"`{gid}`" for gid in ghost_ids)
    )
    lines.append("")


def plan_user_ordered_section(
    items: list[dict],
    plan: dict,
) -> list[str]:
    """Render the user-ordered queue section, grouped by cluster."""
    queue_order: list[str] = coerce_sequence(plan.get("queue_order"))
    skipped = coerce_mapping(plan.get("skipped"))
    clusters: dict = coerce_mapping(plan.get("clusters"))

    user_skipped_ids, system_skipped_ids = _split_skipped_ids(skipped)
    ordered_ids = set(queue_order) - user_skipped_ids
    if not ordered_ids:
        return []

    visible_ids = ordered_ids - system_skipped_ids
    by_id = {item.get("id"): item for item in items}
    rendered_ids = _rendered_queue_ids(queue_order, by_id, visible_ids)
    ghost_ids = _ghost_ids(
        queue_order, ordered_ids, by_id, system_skipped_ids, plan
    )
    lines: list[str] = [
        "---",
        f"## User-Ordered Queue ({len(rendered_ids)} items)",
        "",
    ]

    effective_cluster = _effective_clusters(plan, clusters)
    queue_pos = {qid: i for i, qid in enumerate(queue_order)}
    cluster_members = _cluster_members(
        clusters, visible_ids, by_id, effective_cluster, queue_pos
    )
    sorted_cluster_names = sorted(
        cluster_members,
        key=lambda cn: queue_pos.get(cluster_members[cn][0], float("inf")),
    )

    emitted: set[str] = set()
    for cluster_name in sorted_cluster_names:
        member_ids = [mid for mid in cluster_members[cluster_name] if mid not in emitted]
        if not member_ids:
            continue
        _append_cluster_section(
            lines,
            cluster_name,
            clusters[cluster_name],
            member_ids,
            by_id,
            plan,
            emitted,
        )

    _append_unclustered_section(
        lines, queue_order, visible_ids, emitted, by_id, clusters, plan
    )
    _append_ghost_disclosure(lines, ghost_ids)
    return lines


def _id_covered_elsewhere(issue_id: str, plan: dict) -> bool:
    """True when a plan surface other than the user-ordered queue renders *id*.

    Skipped and superseded entries render their ID verbatim — but only
    *user* skip kinds are rendered by the Skipped section. A system-kind
    skip (``triaged_out``, ``triage_observe_auto``) is collected but never
    rendered there, so treating it as covered would drop a queued ID from
    every surface; those fall through to the ghost-ID disclosure instead.
    """
    skipped = coerce_mapping(plan.get("skipped"))
    if issue_id in skipped:
        kind = coerce_text(coerce_mapping(skipped.get(issue_id)).get("kind")) or "temporary"
        return kind in USER_SKIP_KINDS
    return issue_id in coerce_mapping(plan.get("superseded"))


def _group_skipped_by_kind(skipped: dict) -> dict[str, list[str]]:
    by_kind: dict[str, list[str]] = {kind: [] for kind in USER_SKIP_KINDS}
    for issue_id, entry in skipped.items():
        kind = coerce_text(coerce_mapping(entry).get("kind")) or "temporary"
        if kind not in by_kind:
            by_kind[kind] = []
        by_kind[kind].append(issue_id)
    return by_kind


def _append_skipped_item(
    lines: list[str],
    issue_id: str,
    skipped: dict,
    by_id: dict,
    plan: dict,
) -> None:
    entry = coerce_mapping(skipped.get(issue_id))
    item = by_id.get(issue_id)
    if item:
        lines.extend(format_plan_item(item, plan))
    else:
        lines.append(f"- ~~{issue_id}~~ (not in current queue)")
    reason = coerce_text(entry.get("reason"))
    if reason:
        lines.append(f"      Reason: {reason}")
    note = coerce_text(entry.get("note"))
    if note and not get_issue_note(plan, issue_id):
        lines.append(f"      Note: {note}")
    review_after = coerce_number(entry.get("review_after"))
    if review_after:
        skipped_at = coerce_number(entry.get("skipped_at_scan"), default=0.0)
        lines.append(f"      Review after: scan {skipped_at + review_after:g}")


def plan_skipped_section(items: list[dict], plan: dict) -> list[str]:
    """Render the skipped items section, grouped by kind."""
    skipped = coerce_mapping(plan.get("skipped"))
    if not skipped:
        return []

    by_id = {item.get("id"): item for item in items}
    by_kind = _group_skipped_by_kind(skipped)
    rendered_count = sum(len(by_kind.get(kind, [])) for kind in USER_SKIP_KINDS)
    lines: list[str] = [
        "---",
        f"## Skipped ({rendered_count} items)",
        "",
    ]

    for kind in USER_SKIP_KINDS:
        ids = by_kind.get(kind, [])
        if not ids:
            continue
        lines.append(f"### {SKIP_KIND_SECTION_LABELS[kind]} ({len(ids)})")
        lines.append("")
        for issue_id in ids:
            _append_skipped_item(lines, issue_id, skipped, by_id, plan)
        lines.append("")
    return lines


def plan_superseded_section(plan: dict) -> list[str]:
    """Render the superseded items section."""
    superseded = coerce_mapping(plan.get("superseded"))
    if not superseded:
        return []

    lines: list[str] = [
        "---",
        f"## Scan Drift ({len(superseded)} items — may need remap)",
        "",
    ]
    for issue_id, entry in superseded.items():
        summary = entry.get("original_summary", "")
        summary_str = f" — {summary}" if summary else ""
        lines.append(f"- ~~{issue_id}~~{summary_str}")
        candidates = entry.get("candidates", [])
        if candidates:
            lines.append(f"  Candidates: {', '.join(candidates[:3])}")
        note = entry.get("note")
        if note:
            lines.append(f"  Note: {note}")
    lines.append("")
    return lines
