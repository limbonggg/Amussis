"""Describe/note/reopen/focus/scan-gate handlers for plan overrides."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory, state_path
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.base.enums import Status
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.base.config import operator_scope_overrides, target_strict_for_state
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import (
    invalidate_postflight_scan,
    lifecycle_scan_count,
)
from amussis.engine.plan_ops import reconcile_plan
from amussis.engine.plan_triage import (
    clear_protected_triage_artifacts,
)
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.state_ops import is_review_defect_work_item
from amussis.state_ops import resolve_issues
from amussis.engine.work_queue import update_investigation
from amussis.engine.plan_ops import (
    annotate_issue,
    append_log_entry,
    clear_focus,
    clusters_holding,
    sync_manual_cluster_statuses,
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
    issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
    if not issue_ids:
        raise UsageError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns) + ". Nothing was annotated.",
        )

    def _apply_note(state_map: StateModel, plan_map: PlanModel) -> list[str]:
        fresh_ids = resolve_ids_from_patterns(state_map, patterns, plan=plan_map)
        if not fresh_ids:
            raise UsageError(
                "No matching issues found for pattern(s): "
                + ", ".join(patterns) + ". Nothing was annotated.",
            )
        work_items: object = state_map.get("work_items")
        if not isinstance(work_items, dict):
            work_items = state_map.get("issues")
        if not isinstance(work_items, dict):
            work_items = {}
        for fid in fresh_ids:
            annotate_issue(plan_map, fid, text)
            item = work_items.get(fid)
            if text and isinstance(item, dict) and is_review_defect_work_item(item):
                update_investigation(state_map, fid, text)
        append_log_entry(plan_map, "note", issue_ids=fresh_ids, actor="user", note=text)
        return fresh_ids

    issue_ids = plan_state_transaction(
        _apply_note, state_path=state_file, plan_path=plan_file
    )
    print(colorize(f"  Set note on {len(issue_ids)} issue(s).", "green"))


def _resolve_reopened_ids(state: StateModel, patterns: list[str]) -> list[str]:
    reopened: list[str] = []
    for pattern in patterns:
        reopened.extend(resolve_issues(state, pattern, Status.OPEN))
    return reopened


def _require_reopen_protected_ids(plan: PlanModel) -> set[str]:
    try:
        return require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Protected review holds are unreadable; nothing was "
            f"reopened. {protection_refusal_detail(exc.detail)}"
        ) from exc


def _requeue_reopened_issues(
    plan: PlanModel,
    reopened: list[str],
    protected_ids: set[str],
) -> int:
    skipped = plan.get("skipped", {})
    count = 0
    order = set(plan.get("queue_order", []))
    for fid in reopened:
        if fid in protected_ids:
            continue
        if fid in skipped:
            skipped.pop(fid)
            count += 1
        if fid not in order:
            plan["queue_order"].append(fid)
            order.add(fid)
            count += 1
    return count


def _refresh_postflight_after_reopen(
    plan: PlanModel,
    state: StateModel,
    reopened: list[str],
    protected_ids: set[str],
    operator_config: Any,
) -> None:
    executable_reopened = [fid for fid in reopened if fid not in protected_ids]
    if not executable_reopened:
        return
    if invalidate_postflight_scan(
        plan,
        issue_ids=executable_reopened,
        state=state,
    ):
        reconcile_plan(
            plan,
            state,
            target_strict=target_strict_for_state(state, config=operator_config),
        )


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

    reopened = _resolve_reopened_ids(state_data, patterns)

    if not reopened:
        raise UsageError("No resolved issues matching: " + " ".join(patterns))

    runtime_config = getattr(getattr(args, "runtime", None), "config", None)
    operator_config = (
        runtime_config if runtime_config is not None else operator_scope_overrides()
    )

    def _apply_reopen(
        state: StateModel,
        plan: PlanModel,
    ) -> tuple[list[str], int]:
        reopened = _resolve_reopened_ids(state, patterns)
        if not reopened:
            raise UsageError(
                "No resolved issues matching: " + " ".join(patterns)
            )

        protected_ids = _require_reopen_protected_ids(plan)
        clear_protected_triage_artifacts(plan, state)
        purge_uncommitted_ids(plan, reopened)
        count = _requeue_reopened_issues(plan, reopened, protected_ids)

        append_log_entry(plan, "reopen", issue_ids=reopened, actor="user")
        # Reopened members are open in state above; sync reactivates any
        # done cluster that gains a genuinely open member, at the write.
        # Scoped to clusters holding the reopened ids.
        sync_manual_cluster_statuses(
            plan,
            state,
            actor="user",
            only_names=clusters_holding(plan, reopened),
        )
        _refresh_postflight_after_reopen(
            plan,
            state,
            reopened,
            protected_ids,
            operator_config,
        )
        return reopened, count

    reopened, count = plan_state_transaction(
        _apply_reopen,
        state_path=state_file,
        plan_path=plan_file,
    )

    print(colorize(f"  Reopened {len(reopened)} issue(s).", "green"))
    if count:
        print(colorize("  Plan updated: items moved back to queue.", "dim"))


def cmd_plan_focus(args: argparse.Namespace) -> None:
    """Set or clear the active cluster focus."""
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
    with plan_lock():
        _scan_gate_locked(args)

def _scan_lifecycle_counts(
    args: argparse.Namespace, scan_count_at_start: int
) -> tuple[int, int, bool]:
    resolved_state_path = state_path(args)
    state_data = load_state(resolved_state_path)
    # Folded lifecycle count (see ``scan_gate_status``).
    lifecycle_current = lifecycle_scan_count(state_data)
    lifecycle_start = scan_count_at_start if scan_count_at_start > 0 else 0
    if lifecycle_start > lifecycle_current:
        lifecycle_start = lifecycle_current
    return lifecycle_start, lifecycle_current, lifecycle_current > lifecycle_start


def _report_scan_gate_status(
    *,
    scan_ran: bool,
    scan_skipped: bool,
    scan_count_at_start: int,
    current_scan_count: int,
) -> None:
    if scan_ran:
        print(colorize("  Scan gate: PASSED", "green"))
        print(
            colorize(
                f"  Scans at cycle start: {scan_count_at_start}  Current: {current_scan_count}",
                "dim",
            )
        )
        return
    if scan_skipped:
        print(colorize("  Scan gate: SKIPPED (manually)", "yellow"))
        return
    raise PlanGateBlockedError(
        "Scan gate: BLOCKED.\n"
        f"  Scans at cycle start: {scan_count_at_start}  Current: {current_scan_count}\n"
        "  Run: amussis scan\n"
        '  Or:  amussis plan scan-gate --skip --note "reason"'
    )


def _skip_scan_gate(
    plan: PlanModel,
    note: str | None,
    scan_count_at_start: int,
    current_scan_count: int,
) -> None:
    if not note or not note.strip():
        raise UsageError("--skip requires --note explaining why.")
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

    scan_count_at_start, current_scan_count, scan_ran = _scan_lifecycle_counts(
        args, scan_count_at_start
    )
    scan_skipped = plan.get("scan_gate_skipped", False)

    if not skip:
        _report_scan_gate_status(
            scan_ran=scan_ran,
            scan_skipped=scan_skipped,
            scan_count_at_start=scan_count_at_start,
            current_scan_count=current_scan_count,
        )
        return

    if scan_ran:
        print(colorize("  Scan already ran this cycle — no skip needed.", "green"))
        return

    _skip_scan_gate(plan, note, scan_count_at_start, current_scan_count)


__all__ = [
    "cmd_plan_describe",
    "cmd_plan_focus",
    "cmd_plan_note",
    "cmd_plan_reopen",
    "cmd_plan_scan_gate",
]
