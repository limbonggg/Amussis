"""Scan preflight guard: warn and gate scan when queue has unfinished items."""

from __future__ import annotations

import argparse
import logging
import sys
import tomllib
from pathlib import Path

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.app.commands.helpers.queue_progress import (
    ScoreDisplayMode,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    score_display_mode,
)
from amussis.app.commands.helpers.state import state_path
from amussis.app.commands.resolve.plan_load import warn_plan_load_degraded_once
from amussis.base.exception_sets import ScanQueueBlockedError, UsageError
from amussis.base.config import ConfigView, load_config
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import WORKFLOW_RUN_SCAN_ID
from amussis.engine.plan_ops import current_lifecycle_phase
from amussis.engine.plan_ops import live_planned_queue_empty
from amussis.state_ops import (
    append_progression_event,
    build_scan_preflight_event,
)
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_execution_queue,
    queue_context,
    resolve_plan_load_status,
)

_logger = logging.getLogger(__name__)


def _provisional_expiry_pending(state: dict) -> bool:
    """True when a manual-override provisional is due to expire on scan."""
    assessments = state.get("subjective_assessments")
    if not isinstance(assessments, dict):
        return False
    try:
        current_count = int(state.get("scan_count") or 0)
    except (TypeError, ValueError):
        return False
    for payload in assessments.values():
        if not isinstance(payload, dict) or not payload.get("provisional_override"):
            continue
        expires_at = payload.get("provisional_until_scan")
        if isinstance(expires_at, int) and expires_at <= current_count + 1:
            return True
    return False


def _only_stale_canonical_requests_remaining(
    state: dict, plan: dict, *, context=None
) -> bool:
    """True when the whole remaining queue is stale re-review requests.

    Canonical assessment requests are owed re-review work; a plain
    rescan must not churn mid-review. The one documented exception is
    the provisional-expiry scan: a stale-only queue with a pending
    provisional expiry rescans so the expiry contract completes
    through its normal door (unassessed/initial reviews never clear).
    """
    if not _provisional_expiry_pending(state):
        return False
    result = build_execution_queue(
        state,
        options=QueueBuildOptions(
            status="open",
            count=None,
            plan=plan if context is None else None,
            include_skipped=False,
            context=context,
        ),
    )
    items = result.get("items", [])
    if not items:
        return False
    for item in items:
        detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        if item.get("detector") != "subjective_review":
            return False
        if str(detail.get("reason", "")).strip().lower() != "stale":
            return False
        if item.get("initial_review"):
            return False
    return True


def _only_run_scan_workflow_remaining(state: dict, plan: dict, *, context=None) -> bool:
    result = build_execution_queue(
        state,
        options=QueueBuildOptions(
            status="open",
            count=None,
            plan=plan if context is None else None,
            include_skipped=False,
            context=context,
        ),
    )
    items = result.get("items", [])
    return len(items) == 1 and items[0].get("id") == WORKFLOW_RUN_SCAN_ID


def _log_preflight(plan: dict | None, result: str, reason: str, queue_count: int) -> None:
    """Best-effort append of scan_preflight progression event."""
    try:
        phase = current_lifecycle_phase(plan) if isinstance(plan, dict) else None
        append_progression_event(
            build_scan_preflight_event(
                result=result, reason=reason,
                queue_count=queue_count, phase_before=phase,
                phase_after=phase,
            )
        )
    except Exception:
        _logger.warning("Failed to append scan_preflight progression event", exc_info=True)


def _is_proc_macro_manifest(manifest: Path) -> bool:
    try:
        with open(manifest, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return False
    lib = data.get("lib")
    return isinstance(lib, dict) and lib.get("proc-macro") is True


def warn_cargo_build_execution(scan_path: Path) -> None:
    """Warn (never gate) when a Rust scan will execute repo build code (SEC-S2).

    Scanning a Rust workspace runs ``cargo clippy``/``check``/``doc`` at the
    workspace root, which compiles and executes workspace ``build.rs``
    scripts and proc-macro crates — arbitrary code from the scanned tree,
    exactly like running ``cargo check`` itself. This lists the concrete
    surfaces found under *scan_path* before any tool runs, so a plain
    ``amussis scan`` on an untrusted clone is never silent about it. A
    consent gate is deferred to the owner decision (D-J); until then this
    is a warning, not a gate.
    """
    try:
        root = Path(scan_path)
        if root.is_file():
            root = root.parent
        if not root.is_dir():
            return
        findings: list[str] = []
        _PRUNED = {".git", "target", "node_modules", ".venv", "venv", "__pycache__"}
        candidates: list[Path] = []
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for entry in entries:
                if entry.is_dir() and not entry.is_symlink():
                    if entry.name not in _PRUNED:
                        stack.append(entry)
                elif entry.name in ("build.rs", "Cargo.toml"):
                    candidates.append(entry)
        for candidate in sorted(candidates):
            if candidate.name == "build.rs":
                findings.append(f"build script: {candidate}")
            elif _is_proc_macro_manifest(candidate):
                findings.append(f"proc-macro crate: {candidate}")
        for config in (root / ".cargo" / "config.toml", root / ".cargo" / "config"):
            if config.exists():
                findings.append(f"cargo config: {config}")
    except OSError:
        return
    if not findings:
        return
    print(
        colorize(
            "  ! Rust scan will compile and execute repository build code "
            "(cargo check equivalence):",
            "yellow",
        ),
        file=sys.stderr,
    )
    for finding in findings:
        print(colorize(f"    - {finding}", "yellow"), file=sys.stderr)
    print(
        colorize(
            "  Building a trusted workspace is required before scanning it; "
            "see reference/trust.md.",
            "yellow",
        ),
        file=sys.stderr,
    )


def scan_queue_preflight(args: argparse.Namespace) -> None:
    """Warn and gate scan when queue has unfinished items."""
    if getattr(args, "measure_only", False):
        # The measurement lane is exempt by construction: it refreshes
        # mechanical truth without touching lifecycle state, so there is
        # no cycle to protect. The flag must be explicit — a plain scan
        # never silently becomes a measurement.
        print(
            colorize(
                "  --measure-only: refreshing mechanical findings without "
                "lifecycle semantics. Plan-start scores and phase are "
                "untouched and provisional expiries do not run; the queue "
                "is still structurally reconciled — resolved mechanical "
                "items leave it.",
                "yellow",
            )
        )
        _log_preflight(None, "allowed", "measure-only lane", 0)
        return
    if getattr(args, "force_rescan", False):
        attest = getattr(args, "attest", None) or ""
        if not validate_attestation(attest, required_phrases=("i understand",)):
            raise UsageError(
                '--force-rescan requires --attest "I understand this is not '
                "the intended workflow and I am intentionally skipping queue "
                'completion"'
            )
        print(
            colorize(
                "  --force-rescan: bypassing queue completion check. "
                "Queue reconciliation still runs.",
                "yellow",
            )
        )
        _log_preflight(None, "bypassed", "force-rescan with attestation", 0)
        return

    if getattr(args, "profile", None) == "ci":
        return

    plan_status = resolve_plan_load_status()
    if plan_status.degraded:
        _logger.debug(
            "scan preflight plan load degraded: %s",
            plan_status.error_kind,
        )
        warn_plan_load_degraded_once(
            command_label="scan preflight",
            error_kind=plan_status.error_kind,
            behavior="Queue gating is disabled until the living plan can be loaded again.",
        )
        return
    plan = plan_status.plan
    if not isinstance(plan, dict):
        return
    if not plan.get("plan_start_scores"):
        return

    try:
        state = state_mod.load_state(state_path(args))
        ctx = queue_context(
            state, config=ConfigView.from_mapping(load_config()), plan=plan
        )
        breakdown = plan_aware_queue_breakdown(state, plan, context=ctx)
        plan_start_strict = get_plan_start_strict(plan)
        mode = score_display_mode(breakdown, plan_start_strict)
    except OSError:
        _logger.debug("scan preflight queue breakdown skipped", exc_info=True)
        return
    if mode is ScoreDisplayMode.LIVE:
        _log_preflight(plan, "allowed", "queue clear", 0)
        return
    if (
        mode is ScoreDisplayMode.PHASE_TRANSITION
        and breakdown.queue_total == 1
        and breakdown.workflow == 1
        and _only_run_scan_workflow_remaining(state, plan, context=ctx)
    ):
        _log_preflight(plan, "allowed", "only workflow::run-scan remaining", 1)
        return
    if _only_stale_canonical_requests_remaining(state, plan, context=ctx):
        _log_preflight(
            plan,
            "allowed",
            "only stale re-review requests remain; provisional expiry pending",
            breakdown.queue_total,
        )
        print(
            colorize(
                "  Provisional review scores expire on this scan; "
                "stale re-review requests do not block it.",
                "yellow",
            )
        )
        return
    nothing_actionable = (
        breakdown.objective_backlog == 0
        and breakdown.subjective == 0
        and breakdown.workflow == 0
    )
    if live_planned_queue_empty(plan) and nothing_actionable:
        _log_preflight(plan, "allowed", "live planned queue empty", 0)
        return
    try:
        snapshot_queue_empty = len(ctx.snapshot.execution_items) == 0
    except Exception as exc:
        # A snapshot that cannot be read is reduced coverage, not a licence to
        # allow the scan: without the probe the queue cannot be shown empty, so
        # the gate falls through to its conservative blocked verdict.
        _logger.debug(
            "scan preflight snapshot queue probe degraded: %s", exc, exc_info=True
        )
        snapshot_queue_empty = False
    if snapshot_queue_empty and nothing_actionable:
        _log_preflight(plan, "allowed", "snapshot execution queue empty", 0)
        return

    remaining = breakdown.queue_total
    _log_preflight(plan, "blocked", f"{remaining} item(s) remaining", remaining)
    raise ScanQueueBlockedError(
        f"{remaining} item{'s' if remaining != 1 else ''}"
        " remaining in your queue.\n"
        "  Scanning mid-cycle regenerates issue IDs and breaks triage state.\n"
        "  Work through items with `amussis next`, then scan when clear.\n\n"
        "  To force a rescan (resets your plan-start score):\n"
        '    amussis scan --force-rescan --attest "I understand this is not '
        "the intended workflow and I am intentionally skipping queue "
        'completion"'
    )


__all__ = ["scan_queue_preflight", "warn_cargo_build_execution"]
