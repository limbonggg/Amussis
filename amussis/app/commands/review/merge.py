"""Merge conceptually duplicate open review issues."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import cast

from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError
from amussis.base.output.issues import issue_weight
from amussis.base.output.terminal import colorize
from amussis.state_io import mutate_state
from amussis.state_io import StateModel, utc_now
from amussis.state_score_snapshot import ScoreSnapshot, score_snapshot
from amussis.engine.work_queue import list_open_review_issues
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.intelligence.narrative.types import NarrativeResult
from amussis.intelligence.review.merge_decision import ReviewIssueStatePayload
import amussis.intelligence.review.merge_decision as merge_decision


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
            key=lambda issue: (
                issue_weight(cast(dict, issue))[0],
                issue.get("id", ""),
            ),
            reverse=True,
        )
        primary = ranked[0]
        duplicates = ranked[1:]
        merged_pairs.append((primary.get("id", ""), [d.get("id", "") for d in duplicates]))
        if dry_run:
            continue
        for duplicate in duplicates:
            merge_decision.merge_issue_details(primary, duplicate)
            duplicate["status"] = Status.AUTO_RESOLVED
            duplicate["resolved_at"] = timestamp
            duplicate["note"] = f"merged into {primary.get('id', '')}"
            duplicate["resolution_attestation"] = {
                "kind": "issue_merge",
                "text": "Merged conceptually duplicate review issue",
                "attested_at": timestamp,
                "scan_verified": False,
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
    open_holistic = merge_decision.open_holistic_review_issues(
        [
            cast(ReviewIssueStatePayload, issue)
            for issue in list_open_review_issues(cast(dict, state))
            if isinstance(issue, dict)
        ]
    )
    merge_groups = merge_decision.merge_groups(open_holistic, similarity_threshold=similarity)
    merged_pairs = _apply_merge_groups(
        merge_groups,
        dry_run=False,
        timestamp=timestamp,
    )
    return merge_groups, merged_pairs, state

def similarity_threshold(args: argparse.Namespace) -> float:
    """Parse and validate the ``--similarity`` CLI threshold."""
    try:
        similarity = float(getattr(args, "similarity", 0.8))
    except (TypeError, ValueError):
        similarity = 0.8
    if not 0.0 <= similarity <= 1.0:
        raise UsageError(f"--similarity must be between 0 and 1, got: {similarity}")
    return similarity


def _run_dry_merge(
    open_holistic: list[ReviewIssueStatePayload],
    *,
    similarity: float,
    timestamp: str,
) -> None:
    merge_groups = merge_decision.merge_groups(
        open_holistic, similarity_threshold=similarity
    )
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


def _merge_and_report(
    state_file: Path | None,
    *,
    similarity: float,
    timestamp: str,
    prev: ScoreSnapshot,
    narrative: NarrativeResult,
) -> None:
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


def do_merge(args: argparse.Namespace) -> None:
    """Merge conceptually duplicate open review issues."""
    similarity = similarity_threshold(args)
    # A dry run reports what a merge would do; loading its runtime
    # write-capably would consolidate state it promises not to touch.
    dry_run = bool(getattr(args, "dry_run", False))
    runtime = command_runtime(args, read_only=dry_run)
    state = runtime.state
    state_file = runtime.state_path
    narrative = compute_narrative(state, context=NarrativeContext(command="review"))
    items: list[ReviewIssueStatePayload] = [
        cast(ReviewIssueStatePayload, issue)
        for issue in list_open_review_issues(cast(dict, state))
        if isinstance(issue, dict)
    ]

    if not items:
        print(colorize("\n  No review issues open.\n", "dim"))
        return

    open_holistic = merge_decision.open_holistic_review_issues(items)
    if len(open_holistic) < 2:
        print(colorize("\n  Not enough holistic review issues to merge.\n", "dim"))
        return

    prev = score_snapshot(state)
    timestamp = utc_now()

    if dry_run:
        _run_dry_merge(open_holistic, similarity=similarity, timestamp=timestamp)
        return
    _merge_and_report(
        state_file,
        similarity=similarity,
        timestamp=timestamp,
        prev=prev,
        narrative=narrative,
    )
