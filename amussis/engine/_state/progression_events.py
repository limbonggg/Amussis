"""Progression event builders — pure constructors for progression envelopes.

Pure functions only: each ``build_*_event`` returns the event dict that
``progression_io.append_progression_event`` persists.  No locking, no
filesystem access.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import (
    coerce_mapping,
    coerce_number,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.enums import Status
from amussis.engine.contracts.issues import is_synthetic_id
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import scan_count_for_lang, work_items_of

PROGRESSION_VERSION = 1


def _scores_snapshot(state: Mapping[str, Any]) -> dict[str, Any]:
    """Extract ProgressionScores from state.

    The measured snapshot, not the raw stored tuple: a scan measured only
    by incomplete potentials must be recorded as unavailable (None), never
    as the seeded numeric placeholder a fresh state carries. Genuinely
    measured scores (including dirty partial-scope measurements) keep
    their numbers.
    """
    from amussis.state_score_snapshot import measured_score_snapshot

    snap = measured_score_snapshot(state)
    return {
        "overall": snap.overall,
        "objective": snap.objective,
        "strict": snap.strict,
        "verified_strict": snap.verified,
    }


def _dimensions_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    """Extract dimension scores from state."""
    dim_scores = state.get("dimension_scores")
    if not isinstance(dim_scores, dict):
        return {}
    result: dict[str, Any] = {}
    for key, value in dim_scores.items():
        if not isinstance(value, dict):
            continue
        entry: dict[str, Any] = {}
        score = coerce_percent(value.get("score"))
        if score is not None:
            entry["score"] = score
        strict = coerce_percent(value.get("strict"))
        if strict is not None:
            entry["strict"] = strict
        if entry:
            result[key] = entry
    return result


def extract_review_payload_detail(
    import_payload: dict[str, Any] | None,
) -> tuple[dict[str, str], list[dict[str, str]], dict[str, str]]:
    """Extract dimension notes summary, issue summaries, and provenance from import payload.

    Returns (dimension_notes_summary, review_issue_summaries, provenance).
    """
    dim_notes: dict[str, str] = {}
    issue_summaries: list[dict[str, str]] = []
    prov: dict[str, str] = {}
    if not isinstance(import_payload, dict):
        return dim_notes, issue_summaries, prov

    raw_notes = import_payload.get("dimension_notes")
    if isinstance(raw_notes, dict):
        for dim_key, note_data in raw_notes.items():
            if not isinstance(note_data, dict):
                continue
            evidence = note_data.get("evidence")
            if isinstance(evidence, list) and evidence:
                dim_notes[dim_key] = str(evidence[0])[:200]

    raw_issues = import_payload.get("issues")
    if isinstance(raw_issues, list):
        for issue in raw_issues[:50]:
            if isinstance(issue, dict):
                issue_summaries.append({
                    "dimension": str(issue.get("dimension", "")),
                    "summary": str(issue.get("summary", ""))[:200],
                    "confidence": str(issue.get("confidence", "")),
                })

    raw_prov = import_payload.get("provenance")
    if isinstance(raw_prov, dict):
        for prov_key in ("kind", "runner", "packet_sha256"):
            val = raw_prov.get(prov_key)
            if isinstance(val, str) and val:
                prov[prov_key] = val

    return dim_notes, issue_summaries, prov


def _open_issue_count(state: dict[str, Any]) -> int:
    issues = work_items_of(state)
    return sum(
        1 for issue in issues.values()
        if isinstance(issue, dict) and issue.get("status") == Status.OPEN
    )


def _queue_summary(plan: dict[str, Any] | None) -> dict[str, int]:
    if not isinstance(plan, dict):
        return {}
    order = plan.get("queue_order")
    skipped = plan.get("skipped")
    if not isinstance(order, list):
        return {}
    skipped_ids = set(skipped.keys()) if isinstance(skipped, dict) else set()
    summary: dict[str, int] = {}
    for item in order:
        if not isinstance(item, str) or item in skipped_ids:
            continue
        bucket = "objective"
        if is_synthetic_id(item):
            bucket = item.split("::", 1)[0] or "synthetic"
        summary[bucket] = summary.get(bucket, 0) + 1
    return summary


def _make_envelope(
    event_type: str,
    state: dict[str, Any] | None,
    *,
    source_command: str,
    phase_before: str | None,
    phase_after: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Build a full progression event envelope."""
    scan_count = scan_count_for_lang(state) if isinstance(state, dict) else None
    envelope: dict[str, Any] = {
        "schema_version": PROGRESSION_VERSION,
        "event_type": event_type,
        "timestamp": utc_now(),
        "source_command": source_command,
        "phase_before": phase_before,
        "phase_after": phase_after,
        "payload": payload,
    }
    if scan_count is not None:
        envelope["scan_count"] = scan_count
    return envelope


def build_command_attempt_event(
    *,
    command: str,
    subcommand: str | None,
    outcome: str,
    exit_code: int,
    error_code: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build the flat ``command_attempt`` friction-signal envelope.

    Deliberately carries no arguments, patterns, or attestation content:
    only the top-level command, the argparse-dest subcommand path, the
    outcome class, the exit code, and the machine error code when the
    funnel had one. ``subcommand``/``error_code`` are omitted rather than
    nulled when absent so a reader can tell "no subcommand" apart from a
    recorded one by key presence alone.
    """
    event: dict[str, Any] = {
        "schema_version": PROGRESSION_VERSION,
        "event_type": "command_attempt",
        "timestamp": timestamp if timestamp is not None else utc_now(),
        "command": command,
        "outcome": outcome,
        "exit_code": int(exit_code),
    }
    if subcommand:
        event["subcommand"] = subcommand
    if error_code:
        event["error_code"] = error_code
    return event


def build_scan_preflight_event(
    *,
    result: str,
    reason: str,
    queue_count: int,
    phase_before: str | None,
    phase_after: str | None,
) -> dict[str, Any]:
    return _make_envelope(
        "scan_preflight",
        None,
        source_command="scan",
        phase_before=phase_before,
        phase_after=phase_after,
        payload={
            "result": result,
            "reason": reason,
            "queue_item_count": queue_count,
        },
    )


def build_scan_complete_event(
    state: dict[str, Any],
    diff: dict[str, Any],
    *,
    lang: str | None,
    phase_before: str | None,
    phase_after: str | None,
    execution_summary: dict[str, int] | None,
    prev_dimension_scores: dict[str, Any] | None = None,
    resolved_ids: list[str] | None = None,
    skipped_ids: list[str] | None = None,
    deferred: bool = False,
) -> dict[str, Any]:
    from amussis.engine._state.scoring import suppression_metrics

    supp = suppression_metrics(state)
    payload: dict[str, Any] = {
        "dimension_scores": _dimensions_snapshot(state),
        "scan_diff": {
            "new": diff.get("new", 0),
            "auto_resolved": diff.get("auto_resolved", 0),
            "reopened": diff.get("reopened", 0),
            "total_current": diff.get("total_current", 0),
        },
        "open_count": _open_issue_count(state),
        "suppressed_pct": supp.get("last_suppressed_pct", 0.0),
        "lang": lang,
        "execution_summary": execution_summary or {},
        "deferred": bool(deferred),
    }
    if prev_dimension_scores:
        payload["prev_dimension_scores"] = prev_dimension_scores
    if prev_dimension_scores:
        current_dims = payload["dimension_scores"]
        deltas: dict[str, float] = {}
        for dim_key, cur in current_dims.items():
            prev_dim = prev_dimension_scores.get(dim_key, {})
            cur_strict = coerce_number(cur.get("strict"))
            prev_strict = coerce_number(prev_dim.get("strict"))
            if cur_strict is not None and prev_strict is not None:
                deltas[dim_key] = round(cur_strict - prev_strict, 2)
        if deltas:
            payload["dimension_deltas"] = deltas
    if resolved_ids:
        payload["resolved_ids"] = resolved_ids
    if skipped_ids:
        payload["skipped_ids"] = skipped_ids
    return _make_envelope(
        "scan_complete",
        state,
        source_command="scan",
        phase_before=phase_before,
        phase_after=phase_after,
        payload=payload,
    )


def build_postflight_scan_event(
    *,
    scan_count_marker: int,
    phase_before: str | None,
    phase_after: str | None,
) -> dict[str, Any]:
    return _make_envelope(
        "postflight_scan_completed",
        None,
        source_command="scan",
        phase_before=phase_before,
        phase_after=phase_after,
        payload={"scan_count_marker": scan_count_marker},
    )


def build_review_complete_event(
    state: dict[str, Any],
    *,
    assessment_mode: str,
    covered_count: int,
    new_ids_count: int,
    phase_before: str | None,
    phase_after: str | None,
    covered_dimensions: list[str] | None = None,
    new_review_ids: list[str] | None = None,
    dimension_notes_summary: dict[str, str] | None = None,
    review_issue_summaries: list[dict[str, str]] | None = None,
    import_file: str | None = None,
    provenance: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dimension_scores": _dimensions_snapshot(state),
        "open_count": _open_issue_count(state),
        "assessment_mode": assessment_mode,
        "covered_dimension_count": covered_count,
        "covered_dimensions": covered_dimensions or [],
        "new_review_ids_count": new_ids_count,
        "new_review_ids": new_review_ids or [],
        "dimension_notes_summary": dimension_notes_summary or {},
        "review_issue_summaries": review_issue_summaries or [],
    }
    if import_file:
        payload["import_file"] = import_file
    if provenance:
        payload["provenance"] = provenance
    return _make_envelope(
        "subjective_review_completed",
        state,
        source_command="review",
        phase_before=phase_before,
        phase_after=phase_after,
        payload=payload,
    )


def build_triage_complete_event(
    plan: dict[str, Any],
    state: dict[str, Any],
    *,
    completion_mode: str,
    strategy_summary: str,
    organized: int,
    total: int,
    clusters: dict[str, Any],
    phase_before: str | None,
    phase_after: str | None,
) -> dict[str, Any]:
    dispositions = (
        coerce_mapping(coerce_mapping(plan.get("epic_triage_meta")).get("issue_dispositions"))
    )
    verdict_counts: dict[str, int] = {}
    if isinstance(dispositions, dict):
        for disp in dispositions.values():
            verdict = disp.get("verdict") if isinstance(disp, dict) else None
            if isinstance(verdict, str):
                verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1

    skip_count = len(coerce_mapping(plan.get("skipped")))

    cluster_summaries: list[dict[str, Any]] = []
    for name, cluster in clusters.items():
        if not isinstance(cluster, dict):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        if not issue_ids:
            continue
        cluster_summaries.append({
            "name": name,
            "thesis": str(cluster.get("thesis") or cluster.get("description") or "")[:200],
            "issue_count": len(issue_ids),
        })

    return _make_envelope(
        "triage_complete",
        state,
        source_command="plan triage",
        phase_before=phase_before,
        phase_after=phase_after,
        payload={
            "completion_mode": completion_mode,
            "strategy_summary": strategy_summary,
            "cluster_count": len(clusters),
            "cluster_summaries": cluster_summaries,
            "organized_count": organized,
            "total_review_count": total,
            "verdict_counts": verdict_counts,
            "skip_count": skip_count,
        },
    )


def build_entered_planning_event(
    state: dict[str, Any] | None,
    *,
    trigger_action: str,
    issue_ids: list[str] | None,
    phase_before: str | None,
    phase_after: str | None,
    source_command: str = "resolve",
) -> dict[str, Any]:
    return _make_envelope(
        "entered_planning_mode",
        state,
        source_command=source_command,
        phase_before=phase_before,
        phase_after=phase_after,
        payload={
            "trigger_action": trigger_action,
            "issue_ids": issue_ids,
        },
    )


def build_execution_drain_event(
    state: dict[str, Any],
    *,
    trigger_action: str,
    issue_ids: list[str],
    cluster_name: str | None,
    phase_before: str | None,
    phase_after: str | None,
    source_command: str = "resolve",
) -> dict[str, Any]:
    return _make_envelope(
        "execution_drain",
        state,
        source_command=source_command,
        phase_before=phase_before,
        phase_after=phase_after,
        payload={
            "open_count": _open_issue_count(state),
            "trigger_action": trigger_action,
            "issue_ids": issue_ids,
            "cluster_name": cluster_name,
        },
    )


def build_plan_checkpoint_event(
    state: dict[str, Any],
    plan: dict[str, Any],
    *,
    phase_before: str | None,
    phase_after: str | None,
    trigger: str,
    source_command: str,
    plan_start_scores_snapshot: dict[str, Any] | None = None,
    prev_plan_start_scores_snapshot: dict[str, Any] | None = None,
    resolved_since_last: list[str] | None = None,
    skipped_since_last: list[str] | None = None,
    execution_summary: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build the canonical score checkpoint event.

    *plan_start_scores_snapshot* and *prev_plan_start_scores_snapshot* are
    captured by ``ReconcileResult`` at the moment communicate-score fires,
    before post-reconcile clearing can wipe them.  When provided they take
    precedence over the (possibly already cleared) plan dict values.
    """
    payload: dict[str, Any] = {
        "scores": _scores_snapshot(state),
        "dimension_scores": _dimensions_snapshot(state),
        "plan_start_scores": (
            dict(plan_start_scores_snapshot)
            if isinstance(plan_start_scores_snapshot, dict)
            else dict(coerce_mapping(plan.get("plan_start_scores")) or {})
        ),
        "previous_plan_start_scores": (
            dict(prev_plan_start_scores_snapshot)
            if isinstance(prev_plan_start_scores_snapshot, dict)
            else dict(coerce_mapping(plan.get("previous_plan_start_scores")) or {})
        ),
        "open_count": _open_issue_count(state),
        "queue_summary": _queue_summary(plan),
        "trigger": trigger,
        "execution_summary": execution_summary or {},
    }
    if resolved_since_last:
        payload["resolved_since_last"] = resolved_since_last
    if skipped_since_last:
        payload["skipped_since_last"] = skipped_since_last
    return _make_envelope(
        "plan_checkpoint",
        state,
        source_command=source_command,
        phase_before=phase_before,
        phase_after=phase_after,
        payload=payload,
    )


__all__ = [
    "PROGRESSION_VERSION",
    "build_command_attempt_event",
    "build_entered_planning_event",
    "build_execution_drain_event",
    "build_plan_checkpoint_event",
    "build_postflight_scan_event",
    "build_review_complete_event",
    "build_scan_complete_event",
    "build_scan_preflight_event",
    "build_triage_complete_event",
    "extract_review_payload_detail",
]
