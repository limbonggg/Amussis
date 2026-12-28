"""``amussis dev workflow`` — friction metrics over the progression log.

Pure projection, no new state: ``command_attempt`` events (written by the
CLI funnel) give attempts/completions/refusals per stage and cadence, and
the plan's ``execution_log`` gives the bookkeeping ratio. A *triage cycle*
ends at each ``triage_complete`` progression event; attempts after the
last one form the open cycle. Execution-log entries join a cycle by
timestamp window ``(previous boundary, boundary]``.
"""

from __future__ import annotations

import argparse
import logging
import statistics
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from amussis.base.exception_sets import CommandError, PLAN_LOAD_EXCEPTIONS
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.emit import emit_document
from amussis.engine.plan_state import load_plan
from amussis.state_ops import load_progression

logger = logging.getLogger(__name__)

PRODUCTIVE_ACTIONS = frozenset({"resolve", "done", "focus"})
BOOKKEEPING_ACTIONS = frozenset({
    "cluster_create",
    "cluster_add",
    "cluster_update",
    "cluster_remove",
    "reorder",
    "promote",
})


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _stage_label(event: dict[str, Any]) -> str:
    command = event.get("command")
    if not isinstance(command, str) or not command:
        command = "unknown"
    subcommand = event.get("subcommand")
    if isinstance(subcommand, str) and subcommand:
        return f"{command}:{subcommand}"
    return command


def _event_ts(event: dict[str, Any]) -> datetime | None:
    return _parse_ts(event.get("timestamp", event.get("ts")))


def _median_gap_seconds(timestamps: list[datetime]) -> float | None:
    if len(timestamps) < 2:
        return None
    ordered = sorted(timestamps)
    gaps = [
        (later - earlier).total_seconds()
        for earlier, later in zip(ordered, ordered[1:], strict=False)
    ]
    return float(statistics.median(gaps))


def _record_attempt_outcome(
    outcome: object,
    stage: str,
    outcomes: Counter[str],
    completions_by_stage: Counter[str],
) -> None:
    if isinstance(outcome, str) and outcome:
        outcomes[outcome] += 1
    if outcome == "success":
        completions_by_stage[stage] += 1


def _is_blocked_event(event: dict[str, Any], outcome: object) -> bool:
    return event.get("exit_code") == 3 or outcome == "blocked_gate"


def _remember_block_message(block: dict[str, Any], message: object) -> None:
    if not isinstance(message, str) or not message.strip() or block["message"]:
        return
    first_line = message.strip().splitlines()[0].strip()
    if first_line:
        block["message"] = first_line[:200]


def _record_blocked_attempt(
    event: dict[str, Any],
    stage: str,
    blocked_by_error_code: Counter[str],
    blocked_by_stage_error_code: Counter[str],
    blocked_by_stage: dict[str, dict[str, Any]],
) -> None:
    error_code = event.get("error_code")
    code = error_code if isinstance(error_code, str) and error_code else "unknown"
    blocked_by_error_code[code] += 1
    # CommandError.code is a coarse class constant ("blocked"), so
    # the plain breakdown collapses every gate into one bucket; the
    # stage-qualified key keeps per-stage refusals distinguishable.
    blocked_by_stage_error_code[f"{stage}|{code}"] += 1
    # Carry the gate's short message (first line) so the
    # table can name the blocker without re-running the command.
    block = blocked_by_stage.setdefault(
        stage, {"count": 0, "code": code, "message": ""}
    )
    block["count"] += 1
    _remember_block_message(block, event.get("message"))


def _retry_ratios(
    attempts_by_stage: Counter[str],
    completions_by_stage: Counter[str],
) -> dict[str, float | None]:
    retry_ratio_by_stage: dict[str, float | None] = {}
    for stage, count in attempts_by_stage.items():
        completions = completions_by_stage.get(stage, 0)
        retry_ratio_by_stage[stage] = count / completions if completions else None
    return retry_ratio_by_stage


def _action_counts(entries: list[dict[str, Any]]) -> Counter[str]:
    by_action: Counter[str] = Counter()
    for entry in entries:
        action = entry.get("action")
        if isinstance(action, str) and action:
            by_action[action] += 1
    return by_action


def _aggregate(
    attempts: list[dict[str, Any]],
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    attempts_by_stage: Counter[str] = Counter()
    completions_by_stage: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    blocked_by_error_code: Counter[str] = Counter()
    blocked_by_stage_error_code: Counter[str] = Counter()
    blocked_by_stage: dict[str, dict[str, Any]] = {}
    timestamps: list[datetime] = []

    for event in attempts:
        stage = _stage_label(event)
        attempts_by_stage[stage] += 1
        outcome = event.get("outcome")
        _record_attempt_outcome(
            outcome, stage, outcomes, completions_by_stage
        )
        if _is_blocked_event(event, outcome):
            _record_blocked_attempt(
                event,
                stage,
                blocked_by_error_code,
                blocked_by_stage_error_code,
                blocked_by_stage,
            )
        parsed = _event_ts(event)
        if parsed is not None:
            timestamps.append(parsed)

    retry_ratio_by_stage = _retry_ratios(
        attempts_by_stage, completions_by_stage
    )
    by_action = _action_counts(entries)
    productive = sum(by_action[action] for action in PRODUCTIVE_ACTIONS)
    bookkeeping = sum(by_action[action] for action in BOOKKEEPING_ACTIONS)

    return {
        "total_attempts": sum(attempts_by_stage.values()),
        "total_completions": sum(completions_by_stage.values()),
        "attempts_by_stage": dict(sorted(attempts_by_stage.items())),
        "completions_by_stage": dict(sorted(completions_by_stage.items())),
        "retry_ratio_by_stage": dict(sorted(retry_ratio_by_stage.items())),
        "outcomes": dict(sorted(outcomes.items())),
        "blocked_by_error_code": dict(sorted(blocked_by_error_code.items())),
        "blocked_by_stage_error_code": dict(
            sorted(blocked_by_stage_error_code.items())
        ),
        "blocked_by_stage": dict(sorted(blocked_by_stage.items())),
        "median_gap_seconds": _median_gap_seconds(timestamps),
        "bookkeeping": {
            "productive": productive,
            "bookkeeping": bookkeeping,
            "ratio": bookkeeping / productive if productive else None,
            "by_action": dict(sorted(by_action.items())),
        },
    }


def _partition_cycles(
    events: list[Any],
) -> tuple[
    list[dict[str, Any]],
    list[tuple[list[dict[str, Any]], dict[str, Any] | None]],
]:
    attempts_all: list[dict[str, Any]] = []
    cycle_specs: list[tuple[list[dict[str, Any]], dict[str, Any] | None]] = []
    current: list[dict[str, Any]] = []
    for raw in events:
        if not isinstance(raw, dict):
            continue
        event_type = raw.get("event_type")
        if event_type == "command_attempt":
            current.append(raw)
            attempts_all.append(raw)
        elif event_type == "triage_complete":
            cycle_specs.append((current, raw))
            current = []
    if current:
        cycle_specs.append((current, None))
    return attempts_all, cycle_specs


def _entry_in_window(
    entry_ts: datetime,
    previous_boundary: datetime | None,
    boundary_ts: datetime | None,
) -> bool:
    if previous_boundary is not None and entry_ts <= previous_boundary:
        return False
    if boundary_ts is not None and entry_ts > boundary_ts:
        return False
    return True


def _window_entries(
    entries_all: list[dict[str, Any]],
    previous_boundary: datetime | None,
    boundary_ts: datetime | None,
    boundary_unplaceable: bool,
) -> list[dict[str, Any]]:
    if boundary_unplaceable:
        return []
    window: list[dict[str, Any]] = []
    for entry in entries_all:
        entry_ts = _parse_ts(entry.get("timestamp"))
        if entry_ts is None:
            continue
        if _entry_in_window(entry_ts, previous_boundary, boundary_ts):
            window.append(entry)
    return window


def _cycle_record(
    index: int,
    boundary_event: dict[str, Any] | None,
    previous_boundary: datetime | None,
) -> dict[str, Any]:
    cycle: dict[str, Any] = {
        "index": index,
        "complete": boundary_event is not None,
        "start": None,
        "end": None,
    }
    if previous_boundary is not None:
        cycle["start"] = previous_boundary.isoformat()
    if boundary_event is not None:
        raw_end = boundary_event.get("timestamp", boundary_event.get("ts"))
        cycle["end"] = raw_end if isinstance(raw_end, str) else None
    return cycle


def compute_workflow_metrics(
    events: list[Any],
    execution_log: list[Any],
) -> dict[str, Any]:
    """Project progression events + execution log into per-cycle metrics.

    Execution-log entries with unparseable timestamps are excluded from
    cycle windows but included in totals, so cycle bookkeeping sums can
    be lower than the totals when such entries exist — by design, since
    a window cannot claim an entry it cannot place. A cycle whose own
    boundary event carries an unparseable timestamp likewise claims no
    execution entries: without an upper bound it would swallow every
    later entry, and the next window (starting from the previous
    boundary, unchanged) picks those entries up exactly once.
    """
    attempts_all, cycle_specs = _partition_cycles(events)
    entries_all = [entry for entry in execution_log if isinstance(entry, dict)]

    cycles: list[dict[str, Any]] = []
    previous_boundary: datetime | None = None
    for index, (attempts, boundary_event) in enumerate(cycle_specs, 1):
        boundary_ts = _event_ts(boundary_event) if boundary_event else None
        boundary_unplaceable = boundary_event is not None and boundary_ts is None
        window_entries = _window_entries(
            entries_all, previous_boundary, boundary_ts, boundary_unplaceable
        )
        cycle = _cycle_record(index, boundary_event, previous_boundary)
        cycle.update(_aggregate(attempts, window_entries))
        cycles.append(cycle)
        if boundary_ts is not None:
            previous_boundary = boundary_ts

    return {"cycles": cycles, "totals": _aggregate(attempts_all, entries_all)}


def _fmt_ratio(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "n/a"


def _fmt_gap(value: float | None) -> str:
    return f"{value:.1f}s" if value is not None else "n/a"


def _render_section(title: str, section: dict[str, Any]) -> list[str]:
    lines = [title]
    lines.append(
        f"  attempts={section['total_attempts']}"
        f" completions={section['total_completions']}"
        f" median-gap={_fmt_gap(section['median_gap_seconds'])}"
    )
    if section["attempts_by_stage"]:
        lines.append("  stage                          attempts  done  retry-ratio")
        for stage, count in section["attempts_by_stage"].items():
            done = section["completions_by_stage"].get(stage, 0)
            ratio = section["retry_ratio_by_stage"].get(stage)
            lines.append(
                f"  {stage:<30} {count:>8}  {done:>4}  {_fmt_ratio(ratio)}"
            )
    else:
        lines.append("  (no command attempts in this window)")
    if section["blocked_by_error_code"]:
        blocked = ", ".join(
            f"{code}={count}"
            for code, count in section["blocked_by_error_code"].items()
        )
        lines.append(f"  blocked (exit 3) by error_code: {blocked}")
        blocked_stage = ", ".join(
            f"{key}={count}"
            for key, count in section["blocked_by_stage_error_code"].items()
        )
        lines.append(f"  blocked (exit 3) by stage+code: {blocked_stage}")
        for stage, block in section.get("blocked_by_stage", {}).items():
            message = block.get("message") or ""
            if message:
                lines.append(
                    f"  top blocker {stage} ({block.get('count', 0)}x): {message}"
                )
    bookkeeping = section["bookkeeping"]
    lines.append(
        f"  bookkeeping: productive={bookkeeping['productive']}"
        f" bookkeeping={bookkeeping['bookkeeping']}"
        f" ratio={_fmt_ratio(bookkeeping['ratio'])}"
    )
    return lines


def render_workflow_table(metrics: dict[str, Any]) -> str:
    """Render the terminal table for :func:`compute_workflow_metrics`."""
    lines: list[str] = []
    for cycle in metrics["cycles"]:
        state = "complete" if cycle["complete"] else "open"
        lines.extend(
            _render_section(
                f"Cycle {cycle['index']} ({state})", cycle
            )
        )
        lines.append("")
    lines.extend(_render_section("Totals", metrics["totals"]))
    return "\n".join(lines)


def cmd_dev_workflow(args: argparse.Namespace) -> None:
    """Print workflow friction metrics from the progression log."""
    as_json = bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )
    events = load_progression()
    try:
        plan = load_plan()
    except (*PLAN_LOAD_EXCEPTIONS, CommandError) as exc:
        # A broken plan must not hide progression metrics.
        log_best_effort_failure(
            logger, "load plan execution log for workflow metrics", exc
        )
        plan = {}
    raw_entries = plan.get("execution_log") if isinstance(plan, dict) else None
    entries = (
        [entry for entry in raw_entries if isinstance(entry, dict)]
        if isinstance(raw_entries, list)
        else []
    )
    metrics = compute_workflow_metrics(events, entries)
    if as_json:
        emit_document(metrics)
        return
    if metrics["totals"]["total_attempts"] == 0:
        print("No command_attempt events recorded yet (.amussis/progression.jsonl).")
        return
    print(render_workflow_table(metrics))


__all__ = [
    "BOOKKEEPING_ACTIONS",
    "PRODUCTIVE_ACTIONS",
    "cmd_dev_workflow",
    "compute_workflow_metrics",
    "render_workflow_table",
]
