"""Describe/note/reopen/focus/scan-gate handlers for plan overrides."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory, state_path
from amussis.app.commands.helpers.transition_messages import emit_transition_message
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.base.config import target_strict_for_state
from amussis.base.output.terminal import colorize
from amussis.engine._plan.refresh_lifecycle import (
    invalidate_postflight_scan,
)
from amussis.engine._plan.sync import reconcile_plan
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
)
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.engine._state.issue_semantics import is_review_finding
from amussis.engine._state.resolution import resolve_issues
from amussis.engine.work_queue import update_investigation
from amussis.engine.plan_ops import (
    annotate_issue,
    append_log_entry,
    clear_focus,
    describe_issue,
    set_focus,
)
from amussis.engine.plan_state import (
    PlanModel,
    load_plan,
    plan_lock,
    purge_uncommitted_ids,
    save_plan,
)
from amussis.state_io import StateModel, load_state

from .io import (
    _plan_file_for_state,
    plan_state_transaction,
)


def cmd_plan_describe(args: argparse.Namespace) -> None:
    """Set augmented description on issues."""
    state = command_runtime(args).state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])
    text: str = getattr(args, "text", "")

    # The description is written from a document loaded here, so the read and
    # the write are one critical section against the scan's post-scan reconcile.
    with plan_lock():
        plan = load_plan()
        issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
        if not issue_ids:
            raise UsageError(
                "No matching issues found for pattern(s): "
                + ", ".join(patterns) + ". Nothing was described.",
            )

        for fid in issue_ids:
            describe_issue(plan, fid, text or None)
        append_log_entry(
            plan,
            "describe",
            issue_ids=issue_ids,
            actor="user",
            detail={"text": text or None},
        )
        save_plan(plan)
    print(colorize(f"  Set description on {len(issue_ids)} issue(s).", "green"))


def cmd_plan_note(args: argparse.Namespace) -> None:
    """Set note on issues.

    For an open *review* work item the note is also recorded as that item's
    investigation. ``status`` reports how many review items nobody has looked
    at, and this is the command its hint points at, so the two have to agree:
    before this, ``detail["investigation"]`` had no writer and the count could
    never fall.
    """
    state = command_runtime(args).state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])
    text: str | None = getattr(args, "text", None)

    raw_state_path = state_path(args)
    state_file = (
        raw_state_path
        if isinstance(raw_state_path, Path)
        else Path(raw_state_path)
        if raw_state_path
        else None
    )
    plan_file = _plan_file_for_state(state_file)
    plan = load_plan(plan_file)
    # Resolve and match on the pre-loaded plan, then transact. A zero-match
    # note must refuse before the transaction: ``mutate_state_and_plan`` saves
    # both files unconditionally, so a post-transaction refusal would still
    # stamp ``plan["updated"]`` and rotate ``plan.json.bak``.
    issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
    if not issue_ids:
        raise UsageError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns) + ". Nothing was annotated.",
        )

    def _apply_note(state_map: StateModel, plan_map: PlanModel) -> list[str]:
        # Re-resolve against the documents the transaction loaded under the
        # locks: the pre-check above ran on an unlocked read, and a concurrent
        # scan/reconcile could have drained the match in between. Resolving
        # here also means the ids mutated are exactly the ones live now. An
        # empty result raises out of ``mutate_state_and_plan`` before its save
        # block, so nothing is written.
        fresh_ids = resolve_ids_from_patterns(state_map, patterns, plan=plan_map)
        if not fresh_ids:
            raise UsageError(
                "No matching issues found for pattern(s): "
                + ", ".join(patterns) + ". Nothing was annotated.",
            )
        work_items = state_map.get("work_items")
        if not isinstance(work_items, dict):
            work_items = state_map.get("issues")
        if not isinstance(work_items, dict):
            work_items = {}
        for fid in fresh_ids:
            annotate_issue(plan_map, fid, text)
            item = work_items.get(fid)
            # "Investigation" is a review concept: only a review work item has
            # one. Everything else is covered by the plan note above.
            if text and isinstance(item, dict) and is_review_finding(item):
                update_investigation(state_map, fid, text)
        append_log_entry(plan_map, "note", issue_ids=fresh_ids, actor="user", note=text)
        return fresh_ids

    issue_ids = plan_state_transaction(
        _apply_note, state_path=state_file, plan_path=plan_file
    )
    print(colorize(f"  Set note on {len(issue_ids)} issue(s).", "green"))


def cmd_plan_reopen(args: argparse.Namespace) -> None:
    """Reopen resolved issues from plan context."""
    patterns: list[str] = getattr(args, "patterns", [])

    raw_state_path = state_path(args)
    state_file = (
        raw_state_path
        if isinstance(raw_state_path, Path)
        else Path(raw_state_path)
        if raw_state_path
        else None
    )
    state_data = load_state(state_file)
    plan_file = _plan_file_for_state(state_file)

    reopened: list[str] = []
    for pattern in patterns:
        reopened.extend(resolve_issues(state_data, pattern, "open"))

    if not reopened:
        # A zero-match reopen is a usage refusal, not a success: exit 0 with a
        # stdout line is indistinguishable from work done.
        raise UsageError("No resolved issues matching: " + " ".join(patterns))

    def _apply_reopen(
        state: StateModel,
        plan: PlanModel,
    ) -> tuple[list[str], int, str | None]:
        state_map: Any = state
        plan_map: Any = plan
        reopened: list[str] = []
        for pattern in patterns:
            reopened.extend(resolve_issues(state_map, pattern, "open"))
        # The pre-check above read the state unlocked; a concurrent reopen
        # could have drained the match by the time the locks are held. Refuse
        # here too, before any artifact is cleared or a "Reopened 0" line is
        # printed. Raising inside ``fn`` propagates out of
        # ``mutate_state_and_plan`` before its save block.
        if not reopened:
            raise UsageError(
                "No resolved issues matching: " + " ".join(patterns)
            )

        try:
            protected_ids = require_protected_review_issue_ids(plan_map)
        except ProtectedIdsCorrupt as exc:
            raise PlanGateBlockedError(
                "Protected review holds are unreadable; nothing was "
                f"reopened. {protection_refusal_detail(exc.detail)}"
            )
        clear_protected_triage_artifacts(plan_map, state_map)
        purge_uncommitted_ids(plan_map, reopened)

        skipped = plan_map.get("skipped", {})
        count = 0
        order = set(plan_map.get("queue_order", []))
        for fid in reopened:
            if fid in protected_ids:
                continue
            if fid in skipped:
                skipped.pop(fid)
                count += 1
            if fid not in order:
                plan_map["queue_order"].append(fid)
                order.add(fid)
                count += 1

        append_log_entry(plan_map, "reopen", issue_ids=reopened, actor="user")
        phase: str | None = None
        executable_reopened = [fid for fid in reopened if fid not in protected_ids]
        if executable_reopened and invalidate_postflight_scan(
            plan_map,
            issue_ids=executable_reopened,
            state=state_map,
        ):
            result = reconcile_plan(
                plan_map,
                state_map,
                target_strict=target_strict_for_state(state_map),
            )
            if result.lifecycle_phase_changed:
                phase = result.lifecycle_phase
        return reopened, count, phase

    reopened, count, transition_phase = plan_state_transaction(
        _apply_reopen,
        state_path=state_file,
        plan_path=plan_file,
    )

    print(colorize(f"  Reopened {len(reopened)} issue(s).", "green"))
    if count:
        print(colorize("  Plan updated: items moved back to queue.", "dim"))
    if transition_phase:
        emit_transition_message(transition_phase)


def cmd_plan_focus(args: argparse.Namespace) -> None:
    """Set or clear the active cluster focus."""
    # Focus is written from a document loaded inside the body, so the read and
    # the write are one critical section against the scan's post-scan reconcile.
    with plan_lock():
        _focus_locked(args)

def _focus_locked(args: argparse.Namespace) -> None:
    clear_flag = getattr(args, "clear", False)
    cluster_name: str | None = getattr(args, "cluster_name", None)

    plan = load_plan()
    if clear_flag:
        prev = plan.get("active_cluster")
        clear_focus(plan)
        append_log_entry(
            plan, "focus", actor="user", detail={"action": "clear", "previous": prev}
        )
        save_plan(plan)
        print(colorize("  Focus cleared.", "green"))
        return

    if not cluster_name:
        active = plan.get("active_cluster")
        if active:
            print(f"  Focused on: {active}")
        else:
            print("  No active focus.")
        return

    try:
        set_focus(plan, cluster_name)
    except ValueError as ex:
        raise UsageError(str(ex)) from ex
    append_log_entry(
        plan, "focus", cluster_name=cluster_name, actor="user", detail={"action": "set"}
    )
    save_plan(plan)
    print(colorize(f"  Focused on: {cluster_name}", "green"))


def cmd_plan_scan_gate(args: argparse.Namespace) -> None:
    """Check or skip the scan requirement for workflow items."""
    # The gate flag is written from a document loaded inside the body, so the
    # read and the write are one critical section.
    with plan_lock():
        _scan_gate_locked(args)

def _scan_gate_locked(args: argparse.Namespace) -> None:
    skip = getattr(args, "skip", False)
    note: str | None = getattr(args, "note", None)

    plan = load_plan()
    scan_count_at_start = plan.get("scan_count_at_plan_start")

    if scan_count_at_start is None:
        print(colorize("  No active plan cycle (plan_start_scores not seeded).", "dim"))
        print(
            colorize(
                "  Scan gate is not applicable — workflow items gate themselves.", "dim"
            )
        )
        return

    resolved_state_path = state_path(args)
    state_data = load_state(resolved_state_path)
    current_scan_count = int(state_data.get("scan_count", 0) or 0)
    scan_ran = current_scan_count > scan_count_at_start
    scan_skipped = plan.get("scan_gate_skipped", False)

    if not skip:
        if scan_ran:
            print(colorize("  Scan gate: PASSED", "green"))
            print(
                colorize(
                    f"  Scans at cycle start: {scan_count_at_start}  Current: {current_scan_count}",
                    "dim",
                )
            )
        elif scan_skipped:
            print(colorize("  Scan gate: SKIPPED (manually)", "yellow"))
        else:
            # A blocked gate is a refusal, not an answer: the operator asked
            # whether the scan gate is open and it is not.  Exit 3 (blocked)
            # with the remedy on stderr -- stdout stays empty so a wrapper can
            # read the exit code instead of parsing prose.
            raise PlanGateBlockedError(
                "Scan gate: BLOCKED.\n"
                f"  Scans at cycle start: {scan_count_at_start}  Current: {current_scan_count}\n"
                "  Run: amussis scan\n"
                '  Or:  amussis plan scan-gate --skip --note "reason"'
            )
        return

    if scan_ran:
        print(colorize("  Scan already ran this cycle — no skip needed.", "green"))
        return

    if not note or len(note.strip()) < 50:
        # The note is the caller's input and it is too short: the request is
        # well formed but its payload is not, which is exit 2 (usage).
        raise UsageError(
            "--skip requires --note with at least 50 chars explaining why."
        )

    plan["scan_gate_skipped"] = True
    append_log_entry(
        plan,
        "scan_gate_skip",
        actor="user",
        note=note,
        detail={
            "scan_count_at_start": scan_count_at_start,
            "current_scan_count": current_scan_count,
        },
    )
    save_plan(plan)
    print(colorize("  Scan requirement marked as satisfied (logged).", "yellow"))


__all__ = [
    "cmd_plan_describe",
    "cmd_plan_focus",
    "cmd_plan_note",
    "cmd_plan_reopen",
    "cmd_plan_scan_gate",
]
