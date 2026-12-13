"""Strategize stage command flow."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import NamedTuple

from amussis.base.enums import Status
from amussis.state_io import StateModel
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, safe_display
from ..validation.refusals import captured_stdout, refuse_blocked, refuse_usage
from amussis.engine.plan_triage import collect_strategist_input, has_triage_in_queue, inject_triage_stages
from amussis.engine.contracts.state_reads import scan_count_total
from amussis.state_io import mutate_state_and_plan
from amussis.state_ops import append_progression_event, load_progression
from amussis.state_io import utc_now
from amussis.engine.plan_state import mutate_plan, plan_path_for_state

from ..lifecycle import TriageLifecycleDeps, ensure_triage_started
from ..services import TriageServices, default_triage_services, plan_lock_scope
from ...save_transaction import PlanSaveTransaction
from ..display.primitives import print_cascade_clear_feedback
from amussis.engine.plan_triage import record_strategize_stage, resolve_reusable_report
from amussis.base.coercions import coerce_mapping

_logger = logging.getLogger(__name__)


def _focus_dimension_names(briefing: dict, *, limit: int = 0) -> list[str]:
    """Extract focus dimension names from a briefing dict."""
    names = [
        name
        for entry in briefing.get("focus_dimensions", [])
        if isinstance(entry, dict) and (name := str(entry.get("name", "")).strip())
    ]
    return names[:limit] if limit else names


def _known_dimension_names(dimension_scores: dict) -> set[str]:
    """Dimension spellings the engine actually knows for this project.

    State carries both keyspaces side by side: machine keys
    (``naming_quality``) and display names (``Code quality``). A focus
    dimension is valid iff it names a key present in the scored
    dimensions. The mechanical ``DIMENSIONS`` registry is NOT unioned
    in: pre-assessment, ``dimension_scores`` is empty and every
    subjective focus name (the common case) would be refused against a
    5-name mechanical list — exactly the false refusal F10 must avoid.
    """
    return {str(key).strip() for key in (dimension_scores or {}) if str(key).strip()}


def _validate_focus_dimensions(briefing: dict, dimension_scores: dict) -> None:
    """Refuse invented focus-dimension names (F10), listing valid keys.

    Vacuous-accept when no dimensions are scored yet (empty registry)
    — mirrors the observe/confirm vacuity the lens verified as
    defensible; the sin was silent acceptance when knowledge existed.
    """
    known = _known_dimension_names(dimension_scores)
    if not known:
        return
    unknown = [name for name in _focus_dimension_names(briefing) if name not in known]
    if unknown:
        valid = ", ".join(sorted(known)[:20])
        raise refuse_usage(
            "Strategize focus_dimensions name(s) not in the dimension registry: "
            + ", ".join(unknown)
            + f". Valid dimensions: {valid}."
        )


_REQUIRED_STRING_FIELDS = (
    "score_trend",
    "debt_trend",
    "executive_summary",
    "observe_guidance",
    "reflect_guidance",
    "organize_guidance",
    "sense_check_guidance",
)

MIN_EXECUTIVE_SUMMARY_LEN = 100
MIN_GUIDANCE_LEN = 50
GUIDANCE_FIELDS = tuple(
    field for field in _REQUIRED_STRING_FIELDS if field.endswith("_guidance")
)
MIN_FIELD_LENGTHS = {
    "executive_summary": MIN_EXECUTIVE_SUMMARY_LEN,
    **{field: MIN_GUIDANCE_LEN for field in GUIDANCE_FIELDS},
}


def _parse_briefing(report: str) -> dict:
    """Validate the strategist briefing, refusing with exit 2 on bad input.

    Every branch here rejects the *argument* the caller passed, so each one
    raises :class:`TriageValidationError` rather than printing and returning
    ``None`` — a caller that got ``None`` could not tell which field was wrong
    without scraping stdout.
    """
    try:
        briefing = json.loads(report)
    except json.JSONDecodeError as exc:
        raise refuse_usage(f"Strategize report must be valid JSON: {exc}") from exc
    if not isinstance(briefing, dict):
        raise refuse_usage("Strategize report must decode to a JSON object.")
    missing = [
        field
        for field in _REQUIRED_STRING_FIELDS
        if not isinstance(briefing.get(field), str) or not briefing.get(field, "").strip()
    ]
    if missing:
        raise refuse_usage(f"Strategize report missing required fields: {', '.join(missing)}")
    too_short = []
    for field, minimum in MIN_FIELD_LENGTHS.items():
        length = len(briefing[field].strip())
        if length < minimum:
            too_short.append(f"{field} is {length} chars, needs {minimum}+")
    if too_short:
        raise refuse_usage(f"Strategize briefing fields too short: {', '.join(too_short)}")
    focus_dimensions = briefing.get("focus_dimensions")
    if not isinstance(focus_dimensions, list) or not focus_dimensions:
        raise refuse_usage("Strategize report must include at least one focus_dimensions entry.")
    if briefing.get("score_trend") not in {"improving", "stable", "declining", "recovering"}:
        raise refuse_usage("score_trend must be improving, stable, declining, or recovering.")
    if briefing.get("debt_trend") not in {"growing", "stable", "shrinking"}:
        raise refuse_usage("debt_trend must be growing, stable, or shrinking.")
    briefing.setdefault("computed_at", utc_now())
    briefing.setdefault("lookback_scans", 5)
    return briefing


def _append_progression_event(
    *,
    state: StateModel,
    plan: dict,
    briefing: dict,
) -> None:
    try:
        append_progression_event(
            {
                "schema_version": 1,
                "event_type": "strategist_complete",
                "timestamp": utc_now(),
                "source_command": "plan triage",
                "scan_count": scan_count_total(state) or 0,
                "payload": {
                    "score_trend": briefing.get("score_trend", "stable"),
                    "debt_trend": briefing.get("debt_trend", "stable"),
                    "focus_dimensions": _focus_dimension_names(briefing),
                    "anti_pattern_count": len(briefing.get("anti_patterns", []) or []),
                    "rework_warning_count": len(briefing.get("rework_warnings", []) or []),
                },
            }
        )
    except (OSError, ValueError, TypeError):
        _logger.warning("Failed to append strategist_complete progression event", exc_info=True)


_STRATEGIC_ISSUE_REQUIRED_FIELDS = ("identifier", "summary", "priority", "recommendation", "dimensions_affected")
_STRATEGIC_ISSUE_PRIORITIES = {"critical", "high", "medium"}
_PRIORITY_TO_TIER = {"critical": 1, "high": 2, "medium": 3}


def _parse_strategic_issues(briefing: dict) -> list[dict]:
    """Extract and validate strategic_issues from the briefing (optional field)."""
    raw = briefing.get("strategic_issues")
    if not raw:
        return []
    if not isinstance(raw, list):
        print(colorize("  WARNING: strategic_issues must be a list; ignoring.", "yellow"))
        return []
    valid: list[dict] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            print(colorize(f"  WARNING: strategic_issues[{idx}] is not an object; skipping.", "yellow"))
            continue
        missing = [f for f in _STRATEGIC_ISSUE_REQUIRED_FIELDS if not entry.get(f)]
        if missing:
            print(colorize(f"  WARNING: strategic_issues[{idx}] missing {', '.join(missing)}; skipping.", "yellow"))
            continue
        if entry["priority"] not in _STRATEGIC_ISSUE_PRIORITIES:
            print(colorize(
                f"  WARNING: strategic_issues[{idx}] priority '{entry['priority']}' invalid "
                f"(must be critical|high|medium); skipping.",
                "yellow",
            ))
            continue
        if not isinstance(entry["dimensions_affected"], list):
            print(colorize(f"  WARNING: strategic_issues[{idx}] dimensions_affected must be a list; skipping.", "yellow"))
            continue
        valid.append(entry)
    return valid


def _create_strategic_work_items(
    state: StateModel,
    plan: dict,
    strategic_issues: list[dict],
) -> int:
    """Create work items in state and insert IDs at front of queue_order.

    A strategist can reuse an identifier from an older cycle.  Existing skips,
    especially protected false-positive and permanent skips, are deliberate
    plan intent and must not be silently revived by a generated report.  The
    new assessment remains available in the strategist briefing, while the
    skipped ID stays out of the execution queue.

    Returns the number of work items written into ``state``.
    """
    work_items = state.setdefault("work_items", {})
    if not work_items:
        issues = state.get("issues")
        if isinstance(issues, dict):
            work_items = issues
        else:
            state["work_items"] = work_items

    queue_order = plan.setdefault("queue_order", [])
    skipped_ids = set(coerce_mapping(plan.get("skipped")))
    new_ids: list[str] = []
    created = 0

    for entry in strategic_issues:
        issue_id = f"strategy::{entry['identifier']}"
        if issue_id in skipped_ids:
            continue
        work_items[issue_id] = {
            "status": Status.OPEN,
            "detector": "strategy",
            "tier": _PRIORITY_TO_TIER.get(entry["priority"], 3),
            "priority": entry["priority"],
            "summary": entry["summary"],
            "recommendation": entry["recommendation"],
            "dimensions_affected": entry["dimensions_affected"],
            "detail": {
                "dimension": entry["dimensions_affected"][0] if entry["dimensions_affected"] else "unknown",
                "recommendation": entry["recommendation"],
                "source": "strategist",
            },
            "created_at": utc_now(),
        }
        created += 1
        if issue_id not in queue_order:
            new_ids.append(issue_id)

    if new_ids:
        non_strategy = [fid for fid in queue_order if not fid.startswith("strategy::")]
        queue_order[:] = new_ids + non_strategy
        from amussis.engine.plan_state import normalize_queue_workflow_and_triage_prefix
        normalize_queue_workflow_and_triage_prefix(queue_order)
    return created


class _StrategizeCommit(NamedTuple):
    """Post-transaction documents plus the facts the caller renders."""

    state: StateModel
    plan: dict
    cleared: list[str]
    created: int


def _strategize_paths(runtime) -> tuple[Path | None, Path | None]:
    """Return the (state, plan) files this stage must write.

    The plan is derived from the state file so the stage updates the same
    ``plan.json`` the post-scan reconcile writes, even when ``--state`` points
    outside the default state directory.
    """
    state_file = getattr(runtime, "state_path", None)
    if state_file is None:
        return None, None
    state_file = Path(state_file)
    return state_file, plan_path_for_state(state_file)


def _commit_strategize_stage(
    *,
    resolved_services: TriageServices,
    runtime,
    report: str,
    briefing: dict,
    is_reuse: bool,
    strategic_issues: list[dict],
) -> _StrategizeCommit:
    """Write the stage record, its log entry, and any strategic work items.

    The stage used to save the plan three times and state once, each through an
    unlocked write, so a concurrent ``scan`` between the load and the last save
    lost its whole result. Everything now commits through a single locked door:
    ``mutate_state_and_plan`` when the stage creates work items (state and plan
    must land together), ``mutate_plan`` when it only touches the plan (writing
    state would rotate the backup for no change).
    """
    state_file, plan_path = _strategize_paths(runtime)

    def _apply(current_state: StateModel, current_plan: dict) -> _StrategizeCommit:
        meta = coerce_mapping(current_plan.get("epic_triage_meta"))
        current_plan["epic_triage_meta"] = meta
        stages = coerce_mapping(meta.get("triage_stages"))
        meta["triage_stages"] = stages
        meta["strategist_briefing"] = briefing
        cleared = record_strategize_stage(
            stages,
            report=report,
            briefing=briefing,
            is_reuse=is_reuse,
            existing_stage=coerce_mapping(stages.get("strategize")),
        )
        resolved_services.append_log_entry(
            current_plan,
            "triage_strategize",
            actor="user",
            detail={
                "reuse": is_reuse,
                "score_trend": briefing.get("score_trend", "stable"),
                "focus_dimensions": _focus_dimension_names(briefing),
            },
        )
        created = 0
        if strategic_issues:
            created = _create_strategic_work_items(
                current_state, current_plan, strategic_issues
            )
        return _StrategizeCommit(
            state=current_state,
            plan=current_plan,
            cleared=cleared,
            created=created,
        )

    save = resolved_services.save_plan
    already_saved = (
        isinstance(save, PlanSaveTransaction) and save.rotated_at(plan_path)
    )

    if not strategic_issues:
        def _apply_plan(current_plan: dict) -> _StrategizeCommit:
            return _apply(getattr(runtime, "state", None) or {}, current_plan)

        return mutate_plan(_apply_plan, plan_path, rotate_backup=not already_saved)

    if state_file is None:
        raise CommandError("strategize cannot persist work items without a state file.")
    return mutate_state_and_plan(
        _apply,
        state_file,
        plan_path=plan_path,
        rotate_backup=not already_saved,
    )


def cmd_stage_strategize(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Record the STRATEGIZE stage: big-picture cross-cycle analysis."""
    report: str | None = getattr(args, "report", None)
    attestation: str | None = getattr(args, "attestation", None)
    resolved_services = services or default_triage_services()
    runtime = resolved_services.command_runtime(args)
    state = runtime.state

    with plan_lock_scope(resolved_services):
        plan = resolved_services.load_plan()
        if not has_triage_in_queue(plan):
            start_outcome, blocked_reason = captured_stdout(
                ensure_triage_started,
                plan,
                services=resolved_services,
                state=state,
                attestation=attestation,
                deps=TriageLifecycleDeps(
                    has_triage_in_queue=has_triage_in_queue,
                    inject_triage_stages=inject_triage_stages,
                ),
            )
            if start_outcome.status == "blocked":
                raise refuse_blocked(blocked_reason or "Triage cannot start yet.")
            if start_outcome.status == "started":
                print(colorize("  Planning mode auto-started (7 stages queued).", "cyan"))

    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    existing_stage = coerce_mapping(stages.get("strategize"))

    report, is_reuse = resolve_reusable_report(report, existing_stage)
    if not report:
        raise refuse_usage(
            "--report is required for --stage strategize.\n"
            "  Provide the strategist JSON briefing payload."
        )

    progression_events = load_progression()
    strategist_input = collect_strategist_input(state, plan, progression_events=progression_events)
    briefing = _parse_briefing(report)
    # F10: refuse invented focus-dimension names before they propagate
    # into every downstream prompt; valid keys are listed in the refusal.
    _validate_focus_dimensions(
        briefing,
        coerce_mapping(getattr(strategist_input, "current_dimension_scores", None))
        or coerce_mapping(state.get("dimension_scores")),
    )

    # F10: a replaced trend must be visible in the permanent summary, not
    # only a yellow warning line an agent parser skips.
    replaced_trends: list[str] = []
    computed_score_trend = strategist_input.score_trajectory.trend
    briefing_score_trend = briefing.get("score_trend", "stable")
    if briefing_score_trend != computed_score_trend:
        print(colorize(
            f"  WARNING: Briefing score_trend '{briefing_score_trend}' disagrees with "
            f"computed trend '{computed_score_trend}'. Overriding with computed value.",
            "yellow",
        ))
        replaced_trends.append(
            f"score_trend '{briefing_score_trend}' replaced with computed "
            f"'{computed_score_trend}'"
        )
        briefing["score_trend"] = computed_score_trend

    computed_debt_trend = strategist_input.debt_trajectory.trend
    briefing_debt_trend = briefing.get("debt_trend", "stable")
    if briefing_debt_trend != computed_debt_trend:
        print(colorize(
            f"  WARNING: Briefing debt_trend '{briefing_debt_trend}' disagrees with "
            f"computed trend '{computed_debt_trend}'. Overriding with computed value.",
            "yellow",
        ))
        replaced_trends.append(
            f"debt_trend '{briefing_debt_trend}' replaced with computed "
            f"'{computed_debt_trend}'"
        )
        briefing["debt_trend"] = computed_debt_trend

    strategic_issues = _parse_strategic_issues(briefing)
    commit = _commit_strategize_stage(
        resolved_services=resolved_services,
        runtime=runtime,
        report=report,
        briefing=briefing,
        is_reuse=is_reuse,
        strategic_issues=strategic_issues,
    )
    cleared = commit.cleared

    _append_progression_event(
        state=commit.state,
        plan=commit.plan,
        briefing=briefing,
    )
    print(colorize("  Strategize stage recorded and auto-confirmed.", "green"))
    for replaced in replaced_trends:
        print(colorize(f"  Trend override: your value was replaced — {replaced}.", "yellow"))
    print(colorize(f"  Score trend: {briefing.get('score_trend', 'stable')}", "dim"))
    print(colorize(f"  Debt trend: {briefing.get('debt_trend', 'stable')}", "dim"))
    focus_names = _focus_dimension_names(briefing, limit=5)
    if focus_names:
        focus_display = ", ".join(
            safe_display(name, limit=0) for name in focus_names
        )
        print(colorize(f"  Focus dimensions: {focus_display}", "dim"))
    anti_patterns = briefing.get("anti_patterns", []) or []
    if anti_patterns:
        print(colorize(f"  Anti-patterns flagged: {len(anti_patterns)}", "yellow"))
    if is_reuse:
        print(colorize("  Strategist briefing preserved (no changes).", "dim"))
    if cleared:
        print_cascade_clear_feedback(cleared, commit.plan["epic_triage_meta"]["triage_stages"])
    if commit.created:
        print(colorize(f"  Strategic issues created: {commit.created}", "green"))
        for si in strategic_issues:
            print(
                colorize(
                    f"    strategy::{safe_display(si['identifier'], limit=0)} "
                    f"[{safe_display(si['priority'], limit=0)}] — "
                    f"{safe_display(si['summary'], limit=0)}",
                    "dim",
                )
            )
    if strategist_input.rework_loops and not anti_patterns:
        dims = ", ".join(
            safe_display(loop.dimension, limit=0)
            for loop in strategist_input.rework_loops[:3]
        )
        print(colorize(f"  Warning: data shows rework loops ({dims}) but briefing has no anti_patterns.", "yellow"))


__all__ = [
    "GUIDANCE_FIELDS",
    "MIN_EXECUTIVE_SUMMARY_LEN",
    "MIN_FIELD_LENGTHS",
    "MIN_GUIDANCE_LEN",
    "cmd_stage_strategize",
]
