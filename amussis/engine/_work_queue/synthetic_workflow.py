"""Workflow-specific synthetic work queue item builders."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.engine.plan_state import PlanModel
    from amussis.state_io import StateModel

from amussis.base.coercions import coerce_mapping, coerce_percent, coerce_sequence
from amussis.base.rounding import display_delta, display_score
from amussis.engine.plan_state import (
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_IMPORT_SCORES_ID,
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    is_synthetic_id,
)
from amussis.engine._work_queue.types import WorkflowActionItem
from amussis.engine.state_api import get_strict_score, scan_metrics_available
from amussis.engine.plan_triage import (
    TRIAGE_STAGE_SPECS,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)


def _workflow_action_item(
    *,
    item_id: str,
    summary: str,
    primary_command: str,
    detail: dict[str, object] | None = None,
) -> WorkflowActionItem:
    return {
        "id": item_id,
        "tier": 1,
        "confidence": "high",
        "detector": "workflow",
        "file": ".",
        "kind": "workflow_action",
        "summary": summary,
        "detail": detail or {},
        "primary_command": primary_command,
        "blocked_by": [],
        "is_blocked": False,
    }


def _confirm_attestation_hint(stage: str) -> str:
    if stage == "observe":
        return "I have thoroughly reviewed..."
    if stage == "reflect":
        return "My strategy accounts for..."
    if stage == "organize":
        return "This plan is correct..."
    if stage == "enrich":
        return "Steps are executor-ready..."
    if stage == "sense-check":
        return "Content, structure and value verified..."
    return "..."


def _stage_planning_tools(
    *,
    only_stage: str | None = None,
    manual_fallback: str | None = None,
) -> list[dict[str, str]]:
    tools = []
    if only_stage:
        tools.append(
            {"label": "Stage prompt", "command": triage_stage_prompt_command(only_stage)}
        )
    if manual_fallback:
        tools.append({"label": "Manual stage command", "command": manual_fallback})
    tools.append({"label": "Dashboard", "command": "amussis plan triage"})
    return tools


def _unconfirmed_stage(meta: dict[str, Any]) -> str | None:
    triage_stages = coerce_mapping(meta.get("triage_stages")) or {}
    for stage, _sid in TRIAGE_STAGE_SPECS:
        stage_payload = triage_stages.get(stage)
        if (
            isinstance(stage_payload, dict)
            and stage_payload
            and not stage_payload.get("confirmed_at")
        ):
            return stage
    return None


def _queued_progression_stage(order: set[str]) -> str | None:
    for stage, sid in TRIAGE_STAGE_SPECS:
        if sid not in order:
            continue
        return stage
    return None


def _triage_progression_target(plan: PlanModel) -> tuple[str | None, bool]:
    """Return current triage stage target and whether it requires confirmation."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stage = _unconfirmed_stage(meta)
    if stage is not None:
        return stage, True

    order = set(coerce_sequence(plan.get("queue_order")))
    queued = _queued_progression_stage(order)
    if queued is not None:
        return queued, False
    if "triage::commit" in order:
        return "commit", False
    return None, False


def _create_plan_primary_command(plan: PlanModel) -> str:
    stage, needs_confirm = _triage_progression_target(plan)
    if stage is None:
        return triage_stage_prompt_command("strategize")
    if needs_confirm:
        attestation = _confirm_attestation_hint(stage)
        return (
            f'amussis plan triage --confirm {stage} '
            f'--attestation "{attestation}"'
        )
    if stage == "commit":
        return triage_manual_stage_command("commit")
    return triage_stage_prompt_command(stage)


def _create_plan_planning_tools(plan: PlanModel) -> list[dict[str, str]]:
    stage, needs_confirm = _triage_progression_target(plan)
    if needs_confirm:
        return []
    if stage == "commit":
        return _stage_planning_tools(
            manual_fallback=triage_manual_stage_command("commit"),
        )
    if stage:
        return _stage_planning_tools(
            only_stage=stage,
            manual_fallback=triage_manual_stage_command(stage),
        )
    return _stage_planning_tools(
        only_stage="strategize",
        manual_fallback=triage_manual_stage_command("strategize"),
    )


def _measured_strict_score(state: StateModel) -> float | None:
    """The strict score as a *measured* number, or ``None`` when it is not one.

    ``get_strict_score`` already reads an absent, null or out-of-domain value as
    ``None``, but ``empty_state()`` stores ``strict_score: 0``, so a state that
    was never scanned still read as a confident "strict 0.0/100" — and, against
    a plan start of 40, as a 40-point collapse that never happened.

    A score is a scan metric, so it exists only when ``status`` agrees a scan
    produced metrics. That is the same ``scan_metrics_available`` predicate the
    score line in ``status`` already uses; deriving a second rule here is how
    the two surfaces came to disagree. A real scan that measured a genuine zero
    still reads ``0.0`` — that is information, not an absence.
    """
    if not scan_metrics_available(state):
        return None
    return get_strict_score(state)


def _plan_start_strict(plan: PlanModel, key: str) -> float | None:
    """Read one ``plan_start_scores`` entry as a percentage, or ``None``.

    ``plan.json`` is persisted input. The block can be a list or a string and
    the value can be ``"x"``, ``NaN`` or ``inf``; all of those used to raise
    ``TypeError``/``AttributeError`` out of the subtraction below, or print
    ``(nan)``.
    """
    return coerce_percent(coerce_mapping(plan.get(key)).get("strict"))


def _strict_claim(
    label: str, state: StateModel, plan_start: float | None
) -> tuple[str, float | None, float | None]:
    """Build the score sentence plus the ``(strict, delta)`` to persist.

    An unreadable score makes no claim: the number and the delta are omitted
    rather than rendered from a fabricated zero, because a queue item is a
    statement to the user and the remedy — a scan — is the same either way.
    """
    strict = _measured_strict_score(state)
    if strict is None:
        return f"{label}: strict score unavailable — run `amussis scan`", None, None
    # The claim carries its own delta, so the score keeps the one-decimal
    # precision the delta is measured between: 76.4 against a 75.0 start
    # reads "(+1.4)", and truncating the headline to 76 would contradict it.
    # ``detail`` keeps the raw float either way.
    delta = display_delta(strict, plan_start) if plan_start is not None else None
    delta_str = f" ({'+' if delta > 0 else ''}{delta:.1f})" if delta else ""
    return f"{label}: strict {display_score(strict):.1f}/100{delta_str}", strict, delta


def build_score_checkpoint_item(
    plan: PlanModel, state: StateModel
) -> WorkflowActionItem | None:
    """Build a synthetic work item for ``workflow::score-checkpoint`` if queued."""
    if WORKFLOW_SCORE_CHECKPOINT_ID not in coerce_sequence(plan.get("queue_order")):
        return None

    plan_start = _plan_start_strict(plan, "plan_start_scores")
    summary, strict, delta = _strict_claim("Score checkpoint", state, plan_start)

    return _workflow_action_item(
        item_id=WORKFLOW_SCORE_CHECKPOINT_ID,
        summary=summary,
        detail={
            "strict": strict,
            "plan_start_strict": plan_start,
            "delta": delta,
            "planning_tools": _stage_planning_tools(
                only_stage="strategize",
                manual_fallback=triage_manual_stage_command("strategize"),
            ),
        },
        primary_command=triage_stage_prompt_command("strategize"),
    )


def build_create_plan_item(
    plan: PlanModel,
    state: StateModel | None = None,
) -> WorkflowActionItem | None:
    """Build a synthetic work item for ``workflow::create-plan`` if queued."""
    if WORKFLOW_CREATE_PLAN_ID not in coerce_sequence(plan.get("queue_order")):
        return None
    if state is not None:
        from amussis.engine.plan_triage import open_review_ids

        meta = coerce_mapping(plan.get("epic_triage_meta"))
        triage_was_completed = isinstance(meta, dict) and bool(
            meta.get("last_completed_at")
        )
        if triage_was_completed and not open_review_ids(state):
            return None

    return _workflow_action_item(
        item_id=WORKFLOW_CREATE_PLAN_ID,
        summary="Create prioritized plan from review results",
        detail={
            "planning_tools": _create_plan_planning_tools(plan),
        },
        primary_command=_create_plan_primary_command(plan),
    )


def build_import_scores_item(
    plan: PlanModel, state: StateModel
) -> WorkflowActionItem | None:
    """Build a synthetic work item for ``workflow::import-scores`` if queued."""
    from amussis.engine.plan_ops import pending_import_scores_meta

    if WORKFLOW_IMPORT_SCORES_ID not in coerce_sequence(plan.get("queue_order")):
        return None
    meta = pending_import_scores_meta(plan, state)
    import_file = (meta.import_file if meta is not None else "").strip() or "issues.json"
    quoted_import_file = shlex.quote(import_file)
    packet_sha = meta.packet_sha256 if meta is not None else ""
    explanation = (
        "Review issues were imported but assessment scores were skipped "
        "(untrusted source). Re-import the same batch with attestation to update dimension scores."
    )
    if import_file != "issues.json":
        explanation += f" Expected import file: `{import_file}`."
    if packet_sha:
        explanation += f" Expected packet sha256: `{packet_sha}`."

    return _workflow_action_item(
        item_id=WORKFLOW_IMPORT_SCORES_ID,
        summary="Import assessment scores with attestation",
        detail={
            "explanation": explanation,
            "expected_import_file": import_file,
            "packet_sha256": packet_sha,
        },
        primary_command=(
            f"amussis review --import {quoted_import_file} --attested-external "
            '--attest "This review was completed without seeing prior scores."'
        ),
    )


def build_communicate_score_item(
    plan: PlanModel, state: StateModel
) -> WorkflowActionItem | None:
    """Build a synthetic work item for ``workflow::communicate-score`` if queued."""
    if WORKFLOW_COMMUNICATE_SCORE_ID not in coerce_sequence(plan.get("queue_order")):
        return None

    prev_start = _plan_start_strict(plan, "previous_plan_start_scores")
    if prev_start is None:
        prev_start = _plan_start_strict(plan, "plan_start_scores")
    summary, strict, delta = _strict_claim(
        "Communicate updated score to user", state, prev_start
    )

    return _workflow_action_item(
        item_id=WORKFLOW_COMMUNICATE_SCORE_ID,
        summary=summary,
        detail={
            "strict": strict,
            "previous_plan_start_strict": prev_start,
            "delta": delta,
        },
        primary_command=(
            f'amussis plan resolve "{WORKFLOW_COMMUNICATE_SCORE_ID}" '
            '--note "Score communicated" --confirm'
        ),
    )


def build_run_scan_item(plan: PlanModel) -> WorkflowActionItem | None:
    """Build a synthetic item for the first post-flight scan step."""
    from amussis.engine.plan_ops import postflight_scan_pending

    if not postflight_scan_pending(plan):
        return None

    item = _workflow_action_item(
        item_id=WORKFLOW_RUN_SCAN_ID,
        summary="Run post-flight scan to refresh queue and surface follow-up review work.",
        detail={
            "phase": "postflight_scan",
        },
        primary_command="amussis scan",
    )
    item["execution_visibility"] = "always"
    return item


def _temporary_skipped_ids(plan: PlanModel) -> list[str]:
    skipped = coerce_mapping(plan.get("skipped"))
    deferred: list[str] = []
    for issue_id, entry in skipped.items():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("kind", "temporary")) == "temporary":
            candidate = str(issue_id)
            if is_synthetic_id(candidate):
                continue
            deferred.append(candidate)
    deferred.sort()
    return deferred


def _deferred_cluster_breakdown(
    plan: PlanModel,
    deferred_ids: list[str],
) -> tuple[int, int]:
    deferred_set = set(deferred_ids)
    if not deferred_set:
        return 0, 0

    clusters = coerce_mapping(plan.get("clusters"))

    covered_by_cluster: set[str] = set()
    cluster_count = 0
    for cluster in clusters.values():
        if not isinstance(cluster, dict):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        matched = {str(issue_id) for issue_id in issue_ids if str(issue_id) in deferred_set}
        if not matched:
            continue
        cluster_count += 1
        covered_by_cluster.update(matched)

    individual_count = len(deferred_set - covered_by_cluster)
    return cluster_count, individual_count


def build_deferred_disposition_item(plan: PlanModel) -> WorkflowActionItem | None:
    """Build a synthetic item prompting deferred backlog disposition."""
    deferred_ids = _temporary_skipped_ids(plan)
    if not deferred_ids:
        return None

    count = len(deferred_ids)
    cluster_count, individual_count = _deferred_cluster_breakdown(plan, deferred_ids)
    cluster_label = "cluster" if cluster_count == 1 else "clusters"
    individual_label = "item" if individual_count == 1 else "items"
    reactivate_cmd = 'amussis plan unskip "*"'
    subset_reactivate_cmd = "amussis plan unskip <cluster-or-id>"
    inspect_cmd = "amussis plan queue --include-skipped"
    inspect_item_cmd = "amussis show <cluster-or-id>"
    backlog_cmd = 'amussis plan backlog "*"'
    subset_backlog_cmd = "amussis plan backlog <cluster-or-id>"
    wontfix_cmd = (
        'amussis plan skip --permanent "*" '
        '--note "<why this deferred work should stay wontfix>" '
        '--attest "Reviewed these deferred items; they should stay wontfix." '
        "--confirm"
    )
    subset_wontfix_cmd = (
        "amussis plan skip --permanent <cluster-or-id> "
        '--note "<why this deferred work should stay wontfix>" '
        '--attest "Reviewed these deferred items; they should stay wontfix."'
    )

    item = _workflow_action_item(
        item_id=WORKFLOW_DEFERRED_DISPOSITION_ID,
        summary=(
            "Deferred backlog decision required: "
            f"{cluster_count} {cluster_label} + {individual_count} individual {individual_label} "
            "must be reactivated, moved to backlog, or marked wontfix."
        ),
        detail={
            "temporary_skipped_count": count,
            "deferred_cluster_count": cluster_count,
            "deferred_individual_count": individual_count,
            "reactivate_command": reactivate_cmd,
            "backlog_command": backlog_cmd,
            "wontfix_command": wontfix_cmd,
            "planning_tools": [
                {
                    "label": "Review deferred backlog",
                    "command": inspect_cmd,
                },
                {
                    "label": "Inspect a specific cluster or item",
                    "command": inspect_item_cmd,
                },
                {
                    "label": "Reactivate a subset",
                    "command": subset_reactivate_cmd,
                },
                {
                    "label": "Move a subset to backlog",
                    "command": subset_backlog_cmd,
                },
                {
                    "label": "Mark a subset as permanent wontfix",
                    "command": subset_wontfix_cmd,
                },
            ],
            "decision_options": [
                {
                    "label": "Reactivate deferred work",
                    "command": reactivate_cmd,
                },
                {
                    "label": "Move deferred work to backlog",
                    "command": backlog_cmd,
                },
                {
                    "label": "Convert deferred work to wontfix",
                    "command": wontfix_cmd,
                },
            ],
        },
        primary_command=reactivate_cmd,
    )
    item["execution_visibility"] = "always"
    return item


__all__ = [
    "build_communicate_score_item",
    "build_create_plan_item",
    "build_deferred_disposition_item",
    "build_import_scores_item",
    "build_run_scan_item",
    "build_score_checkpoint_item",
]
