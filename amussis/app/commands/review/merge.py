"""Merge conceptually duplicate open review issues."""

from __future__ import annotations

import argparse
from typing import NamedTuple

from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.base.output.issues import issue_weight
from amussis.base.output.terminal import colorize
from amussis.engine._state.persistence import mutate_state
from amussis.engine._state.schema import StateModel, utc_now
from amussis.engine._state.schema_scores import (
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine.work_queue import list_open_review_issues
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.intelligence.review.merge_decision import (
    ReviewIssueStatePayload,
    _merge_groups,
    _merge_issue_details,
    _open_holistic_review_issues,
    _same_issue_concept,
    _similarity_threshold,
)

class _ScoreSnapshot(NamedTuple):
    overall: float | None
    objective: float | None
    strict: float | None
    verified: float | None

def _score_snapshot(state: StateModel) -> _ScoreSnapshot:
    return _ScoreSnapshot(
        overall=get_overall_score(state),
        objective=get_objective_score(state),
        strict=get_strict_score(state),
        verified=get_verified_strict_score(state),
    )

def _apply_merge_groups(
    merge_groups: list[list[ReviewIssueStatePayload]],
    *,
    dry_run: bool,
    timestamp: str,
) -> list[tuple[str, list[str]]]:
    merged_pairs: list[tuple[str, list[str]]] = []
    for group in merge_groups:
        ranked = sorted(
            group,
            key=lambda issue: (issue_weight(issue)[0], issue.get("id", "")),
            reverse=True,
        )
        primary = ranked[0]
        duplicates = ranked[1:]
        merged_pairs.append((primary.get("id", ""), [d.get("id", "") for d in duplicates]))
        if dry_run:
            continue
        for duplicate in duplicates:
            _merge_issue_details(primary, duplicate)
            duplicate["status"] = "auto_resolved"
            duplicate["resolved_at"] = timestamp
            duplicate["note"] = f"merged into {primary.get('id', '')}"
            duplicate["resolution_attestation"] = {
                "kind": "issue_merge",
                "text": "Merged conceptually duplicate review issue",
                "attested_at": timestamp,
                "scan_verified": False,
                # The duplicate may be re-reported by a later scan while its
                # primary still exists; the link must survive in the
                # duplicate's own row, not only in the primary's detail.
                "merged_into": primary.get("id", ""),
            }
        primary_detail = primary.setdefault("detail", {})
        primary_detail["merged_at"] = timestamp
    return merged_pairs

def _print_merge_preview(
    merge_groups: list[list[ReviewIssueStatePayload]],
    merged_pairs: list[tuple[str, list[str]]],
) -> None:
    print(
        colorize(
            f"\n  Merge groups: {len(merge_groups)} | "
            f"duplicate issues: {sum(len(group) - 1 for group in merge_groups)}",
            "bold",
        )
    )
    for index, (primary_id, duplicate_ids) in enumerate(merged_pairs, 1):
        preview = ", ".join(duplicate_ids[:3])
        if len(duplicate_ids) > 3:
            preview = f"{preview}, +{len(duplicate_ids) - 3} more"
        print(colorize(f"  [{index}] keep {primary_id}", "dim"))
        print(colorize(f"      merge {preview}", "dim"))

def _merge_in_place(
    state: StateModel,
    *,
    similarity: float,
    timestamp: str,
) -> tuple[list[list[ReviewIssueStatePayload]], list[tuple[str, list[str]]], StateModel]:
    """Group and merge duplicates in the document the write door loaded.

    The groups are re-derived from this document rather than from the snapshot
    the command started with: a concurrent writer may have resolved, added, or
    re-worded an issue between the two reads, and merging stale copies would
    write back the pre-race document.
    """
    open_holistic = _open_holistic_review_issues(
        [
            issue
            for issue in list_open_review_issues(state)
            if isinstance(issue, dict)
        ]
    )
    merge_groups = _merge_groups(open_holistic, similarity_threshold=similarity)
    merged_pairs = _apply_merge_groups(
        merge_groups,
        dry_run=False,
        timestamp=timestamp,
    )
    return merge_groups, merged_pairs, state

def do_merge(args: argparse.Namespace) -> None:
    """Merge conceptually duplicate open review issues."""
    # Validate the invocation before touching state: an out-of-range threshold
    # is a usage error, and reporting 'no review issues open' for it would
    # answer a question the user did not ask.
    similarity = _similarity_threshold(args)
    runtime = command_runtime(args)
    state = runtime.state
    state_file = runtime.state_path
    narrative = compute_narrative(state, context=NarrativeContext(command="review"))
    items: list[ReviewIssueStatePayload] = [
        issue for issue in list_open_review_issues(state) if isinstance(issue, dict)
    ]

    if not items:
        print(colorize("\n  No review issues open.\n", "dim"))
        return

    open_holistic = _open_holistic_review_issues(items)
    if len(open_holistic) < 2:
        print(colorize("\n  Not enough holistic review issues to merge.\n", "dim"))
        return

    dry_run = bool(getattr(args, "dry_run", False))
    prev = _score_snapshot(state)
    timestamp = utc_now()

    if dry_run:
        # A preview must not write, so it never enters the write door: the door
        # would serialize the loaded document and could rotate the backup for a
        # byte-level difference the user did not ask for.
        merge_groups = _merge_groups(open_holistic, similarity_threshold=similarity)
        if not merge_groups:
            print(
                colorize(
                    "\n  No duplicate issue concepts found at the current similarity threshold.\n",
                    "dim",
                )
            )
            return
        merged_pairs = _apply_merge_groups(
            merge_groups,
            dry_run=True,
            timestamp=timestamp,
        )
        _print_merge_preview(merge_groups, merged_pairs)
        print(colorize("\n  Dry run only: no state changes written.\n", "yellow"))
        return

    merge_groups, merged_pairs, merged_state = mutate_state(
        lambda current: _merge_in_place(
            current,
            similarity=similarity,
            timestamp=timestamp,
        ),
        state_file,
    )
    if not merge_groups:
        print(
            colorize(
                "\n  No duplicate issue concepts found at the current similarity threshold.\n",
                "dim",
            )
        )
        return

    _print_merge_preview(merge_groups, merged_pairs)
    print(colorize("\n  State updated with merged issue groups.", "green"))
    show_score_with_plan_context(merged_state, prev)
    write_query(
        {
            "command": "review",
            "action": "merge",
            "groups": len(merge_groups),
            "duplicates_merged": sum(len(group) - 1 for group in merge_groups),
            "next_command": "amussis show review --status open",
            "narrative": narrative,
        }
    )
