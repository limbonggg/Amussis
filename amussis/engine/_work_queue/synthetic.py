"""Synthetic work-queue item builders and dimension scoring.

Builds workflow stage items, score checkpoint items, and create-plan
items, plus subjective score lookups. Subjective dimensions are not
queue rows: they surface as canonical assessment requests in state.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from amussis.base.enums import Status
from amussis.engine.plan_state import PlanModel

if TYPE_CHECKING:
    from amussis.state_io import StateModel

from amussis.base.coercions import (
    coerce_mapping,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.registry import DETECTORS
from amussis.base.text_utils import slugify
from amussis.engine._work_queue.helpers import (
    is_review_issue,
    is_subjective_issue,
    primary_command_for_issue,
    review_issue_weight,
    supported_fixers_for_item,
)
from amussis.engine.plan_triage import (
    build_triage_snapshot,
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._work_queue.assessment_refresh import (
    same_cycle_assessment_coverage,
)
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item,
    build_create_plan_item,
    build_deferred_disposition_item,
    build_import_scores_item,
    build_run_scan_item,
    build_score_checkpoint_item,
)
from amussis.engine._work_queue.types import WorkQueueItem, WorkflowStageItem
from amussis.engine.contracts.state_reads import subjective_synthesis_suppressed
from amussis.engine.plan_triage import (
    TRIAGE_IDS,
    TRIAGE_STAGE_DEPENDENCIES,
    TRIAGE_STAGE_LABELS,
    TRIAGE_STAGE_SPECS,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)
from amussis.engine.scorecard.projection import (
    all_subjective_entries,
)


def _canonical_subjective_dimension_key(display_name: str) -> str:
    """Map a display label (e.g. 'Mid elegance') to its canonical dimension key."""
    cleaned = display_name.replace(" (subjective)", "").strip()
    target = cleaned.lower()

    for dim_key, label in DISPLAY_NAMES.items():
        if str(label).lower() == target:
            return str(dim_key)
    return slugify(cleaned)


def _subjective_dimension_aliases(display_name: str) -> set[str]:
    """Return normalized aliases used to match display labels with issue dimension keys."""
    cleaned = display_name.replace(" (subjective)", "").strip()
    canonical = _canonical_subjective_dimension_key(cleaned)
    return {
        cleaned.lower(),
        cleaned.replace(" ", "_").lower(),
        slugify(cleaned),
        canonical.lower(),
        slugify(canonical),
    }


def subjective_strict_scores(state: StateModel | dict[str, Any]) -> dict[str, float]:
    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not dim_scores:
        return {}

    entries = all_subjective_entries(cast(dict[str, Any], state), dim_scores=dim_scores)
    scores: dict[str, float] = {}
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
        strict_val = coerce_percent(strict_raw)
        if strict_val is None:
            continue
        dim_key = _canonical_subjective_dimension_key(name)
        aliases = _subjective_dimension_aliases(name)
        for cli_key in entry.get("cli_keys", []):
            key = str(cli_key).strip().lower()
            if not key:
                continue
            aliases.add(key)
            aliases.add(slugify(key))
        aliases.add(dim_key.lower())
        aliases.add(slugify(dim_key))
        for alias in aliases:
            scores[alias] = strict_val
    return scores


def build_triage_stage_items(plan: PlanModel, state: StateModel) -> list[WorkQueueItem]:
    """Build synthetic work items for each ``triage::*`` stage ID in the queue.

    Returns an empty list when no triage stages are pending.
    """
    order = coerce_sequence(plan.get("queue_order"))
    order_set = set(order)
    present_ids = order_set & TRIAGE_IDS
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    confirmed = confirmed_triage_stage_names(meta)
    recorded_unconfirmed = recorded_unconfirmed_triage_stage_names(meta)
    present_names = {
        name
        for name, sid in TRIAGE_STAGE_SPECS
        if sid in present_ids
    }
    present_names.update(recorded_unconfirmed)
    triage_snapshot = build_triage_snapshot(plan, state)
    recovery_needed = (
        not present_names
        and bool(triage_snapshot.live_open_ids)
        and triage_snapshot.triage_has_run
        and triage_snapshot.is_triage_stale
    )
    if recovery_needed:
        present_names = {name for name, _sid in TRIAGE_STAGE_SPECS}
        confirmed = set()
    if not present_names:
        return []

    open_review_count = len(triage_snapshot.live_open_ids)

    label_map = dict(TRIAGE_STAGE_LABELS)
    items: list[WorkQueueItem] = []
    for name, sid in TRIAGE_STAGE_SPECS:
        if name not in present_names:
            continue
        if name in confirmed:
            continue

        deps = TRIAGE_STAGE_DEPENDENCIES.get(name, set())
        blocked_by = sorted(
            f"triage::{dep}" for dep in deps if dep in present_names and dep not in confirmed
        )

        prompt_stage = None if name == "commit" else name
        cmd = (
            triage_manual_stage_command(name)
            if prompt_stage is None
            else triage_stage_prompt_command(name)
        )

        item: WorkflowStageItem = {
            "id": sid,
            "tier": 1,
            "confidence": "high",
            "detector": "triage",
            "file": ".",
            "kind": "workflow_stage",
            "summary": f"Triage: {label_map.get(name, name)}",
            "detail": {
                "total_review_issues": open_review_count,
                "stage": name,
                "stage_label": label_map.get(name, name),
                "stage_prompt": (
                    triage_stage_prompt_command(name)
                    if prompt_stage is not None
                    else ""
                ),
                "manual_fallback": triage_manual_stage_command(name),
            },
            "blocked_by": blocked_by,
            "is_blocked": bool(blocked_by),
        }
        item["primary_command"] = cmd
        items.append(item)
    return items


def _suppressed_same_cycle_refresh(
    *,
    state: dict[str, Any],
    dimension_key: str,
    stale: bool,
    current_phase: str | None,
    covered_revisions: dict[str, set[str]],
    legacy_latest_audit_ts: str,
) -> bool:
    """True when this cycle's trusted refresh already covers a stale dimension."""
    if not stale:
        return False
    if current_phase != "plan":
        return False
    assessments = coerce_mapping(state.get("subjective_assessments")) or {}
    payload = assessments.get(dimension_key)
    if not isinstance(payload, dict):
        return False
    if payload.get("placeholder") or payload.get("provisional_override"):
        return False
    refresh_reason = str(payload.get("refresh_reason", "")).strip()
    if not refresh_reason.startswith("review_issue_"):
        return False
    assessed_at = str(payload.get("assessed_at", "")).strip()
    if assessed_at == "":
        return False
    if refresh_reason == "review_issue_fixed":
        try:
            assessed_time, imported_time, stale_time = (
                datetime.fromisoformat(timestamp)
                for timestamp in (
                    assessed_at,
                    legacy_latest_audit_ts,
                    str(payload.get("stale_since", "")).strip(),
                )
            )
        except (TypeError, ValueError):
            return False
        if any(
            timestamp.utcoffset() is None
            for timestamp in (assessed_time, imported_time, stale_time)
        ):
            return False
        return stale_time < assessed_time and assessed_time >= imported_time
    return assessed_at in covered_revisions.get(dimension_key, set()) or (
        bool(legacy_latest_audit_ts) and assessed_at >= legacy_latest_audit_ts
    )


def _enriched_persisted_request(
    state: StateModel, issue_id: object, issue: dict[str, Any],
    unscored_dims: set[str], subjective_scores: dict[str, float],
) -> WorkQueueItem:
    """Return a persisted request with queue metadata; stored fields win.

    Missing fields are enriched; unscored keeps ``subjective_score=None``.
    """
    item = cast(WorkQueueItem, dict(issue))
    item.setdefault("id", str(issue_id))
    item.setdefault("kind", "issue")
    detail = coerce_mapping(issue.get("detail"))
    dimension = str(detail.get("dimension", "")).strip().lower()
    reason = str(detail.get("reason", "")).strip().lower()
    item.setdefault(
        "initial_review", reason == "unassessed" or dimension in unscored_dims
    )
    meta = DETECTORS.get(str(item.get("detector", "")))
    item.setdefault("action_type", meta.action_type if meta else "manual_fix")
    item["is_review"] = is_review_issue(item)
    item["is_subjective"] = is_subjective_issue(item)
    item.setdefault(
        "review_weight", review_issue_weight(item) if item["is_review"] else None
    )
    stored_score = coerce_percent(item.get("subjective_score"))
    if stored_score is not None:
        item["subjective_score"] = stored_score
    elif item["is_subjective"]:
        dim_name = str(detail.get("dimension_name", ""))
        dim_key = str(detail.get("dimension", "")) or slugify(dim_name)
        item["subjective_score"] = subjective_scores.get(
            dim_key, subjective_scores.get(dim_name.lower())
        )
    else:
        item["subjective_score"] = None
    if not item.get("primary_command"):
        item["primary_command"] = primary_command_for_issue(
            item, supported_fixers=supported_fixers_for_item(state, item)
        )
    if (
        item["action_type"] == "auto_fix"
        and not str(item["primary_command"]).startswith("amussis autofix ")
    ):
        item["action_type"] = "manual_fix"
    return item


def build_subjective_items(
    state: StateModel,
    issues: dict,
    *,
    threshold: float = 100.0,
    plan: PlanModel | None = None,
) -> list[WorkQueueItem]:
    """Build canonical assessment-request items for owed dimensions.

    Dimensions needing (re-)review surface as ``subjective_review::.::<dimension>``
    requests (never retired ``subjective::*`` mirrors). Open persisted
    requests pass through; an owed dimension with no request yet gets
    a synthesized one so ``next`` can serve the review door — unless a
    trusted import completed review this scan. ``initial_review`` marks
    unscored dimensions.
    """
    # Objective/CI presentation suppresses synthesis here too, so every
    # caller gets no placeholders; persisted requests stay unpresented.
    if subjective_synthesis_suppressed(state):
        return []
    from amussis.engine.plan_triage import (
        current_stale_ids,
        current_under_target_ids,
        current_unscored_ids,
    )
    from amussis.engine.plan_ops import lifecycle_scan_count, subjective_review_completed_for_scan
    from amussis.engine.state_api import is_assessment_request

    # A trusted import marks review complete for this scan; honor the
    # marker for synthesis, while persisted requests stay authoritative.
    review_completed = plan is not None and subjective_review_completed_for_scan(plan, scan_count=lifecycle_scan_count(state))

    unscored_ids = current_unscored_ids(state)
    stale_ids = current_stale_ids(state)
    under_target_ids = current_under_target_ids(state, target_strict=threshold)
    unscored_dims = {
        issue_id.removeprefix("subjective::")
        for issue_id in unscored_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }
    # Stale re-surfaces only when below target (or scoreless); that
    # check runs on projected entries (under-target ids exclude stale).
    stale_dims_all = {
        issue_id.removeprefix("subjective::")
        for issue_id in stale_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }
    under_target_dims = {
        issue_id.removeprefix("subjective::")
        for issue_id in under_target_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }
    wanted_dims = unscored_dims | under_target_dims

    for entry in all_subjective_entries(
        cast(dict[str, Any], state),
        dim_scores=coerce_mapping(state.get("dimension_scores")) or {},
    ):
        key = _canonical_subjective_dimension_key(str(entry.get("name", "")))
        if key not in stale_dims_all:
            continue
        strict_val = coerce_percent(
            entry["strict"] if "strict" in entry else entry.get("score")
        )
        if strict_val is None or strict_val < threshold:
            wanted_dims.add(key)
    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")).keys())
    # Persisted open requests pass through below even when no dimension
    # is currently wanted (their persisted reason splits the lanes);
    # only synthesis is gated by ``wanted_dims``. With neither wanted
    # dimensions nor a presented persisted request, skip the rest.
    if not wanted_dims and not any(
        isinstance(issue, dict)
        and is_assessment_request(issue)
        and issue.get("status") in {None, Status.OPEN}
        and str(issue_id) not in skipped_ids
        for issue_id, issue in (issues or {}).items()
    ):
        return []

    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    entries = all_subjective_entries(
        cast(dict[str, Any], state), dim_scores=dim_scores
    )
    display_by_dim: dict[str, str] = {}
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        dim_key = _canonical_subjective_dimension_key(name)
        display_by_dim.setdefault(dim_key, name)
        for cli_key in entry.get("cli_keys", []):
            key = str(cli_key).strip().lower()
            if key:
                display_by_dim.setdefault(key, name)

    existing_dims: set[str] = set()
    items: list[WorkQueueItem] = []
    subjective_scores = subjective_strict_scores(state)
    for issue_id, issue in (issues or {}).items():
        if not isinstance(issue, dict) or not is_assessment_request(issue):
            continue
        if issue.get("status") not in {None, Status.OPEN}:
            continue
        if str(issue_id) in skipped_ids:
            continue
        detail = coerce_mapping(issue.get("detail"))
        dimension = str(detail.get("dimension", "")).strip().lower()
        if dimension:
            existing_dims.add(dimension)
        items.append(
            _enriched_persisted_request(
                state, issue_id, issue, unscored_dims, subjective_scores
            )
        )

    covered_revisions, legacy_latest_audit_ts = same_cycle_assessment_coverage(
        cast(dict[str, Any], state),
        cast(dict[str, Any] | None, plan),
        review_completed_this_scan=review_completed,
    )
    from amussis.engine.plan_ops import current_lifecycle_phase

    current_phase = (
        current_lifecycle_phase(cast(PlanModel, plan)) if plan is not None else None
    )

    # Synthesis runs even past the completion marker: same-cycle
    # coverage decides per dimension, so a marker covering only some
    # dimensions must not hide still-owed ones.
    for dim_key in sorted(wanted_dims - existing_dims):
        if review_completed:
            # Past the marker, synthesize only a proven-owed stale dim;
            # without exact coverage the completed review stands.
            payload = coerce_mapping(
                coerce_mapping(state.get("subjective_assessments")).get(dim_key)
            )
            assessed_at = str(payload.get("assessed_at", "")).strip()
            refresh_reason = str(payload.get("refresh_reason", "")).strip()
            proven_owed = dim_key in stale_dims_all and (
                payload.get("placeholder")
                or payload.get("provisional_override")
                or not refresh_reason.startswith("review_issue_")
                or (
                    bool(covered_revisions)
                    and assessed_at not in covered_revisions.get(dim_key, set())
                )
            )
            if not proven_owed and dim_key not in unscored_dims:
                continue
        if _suppressed_same_cycle_refresh(
            state=cast(dict[str, Any], state),
            dimension_key=dim_key,
            stale=dim_key in stale_dims_all,
            current_phase=current_phase,
            covered_revisions=covered_revisions,
            legacy_latest_audit_ts=legacy_latest_audit_ts,
        ):
            continue
        request_id = f"subjective_review::.::{dim_key}"
        if request_id in skipped_ids:
            continue
        display = display_by_dim.get(dim_key, dim_key)
        is_initial = dim_key in unscored_dims
        reason = "unassessed" if is_initial else "stale"
        item: WorkQueueItem = {
            "id": request_id,
            "detector": "subjective_review",
            "file": ".",
            "tier": 4,
            "confidence": "low",
            "status": Status.OPEN,
            "kind": "issue",
            "summary": (
                f"{display} — no assessment on record, run `amussis review --prepare`"
                if is_initial
                else f"{display} — re-review recommended"
            ),
            "detail": {"dimension": dim_key, "reason": reason},
            "initial_review": is_initial,
        }
        items.append(item)
    return items


__all__ = [
    "build_communicate_score_item",
    "build_create_plan_item",
    "build_deferred_disposition_item",
    "build_import_scores_item",
    "build_run_scan_item",
    "build_score_checkpoint_item",
    "build_subjective_items",
    "build_triage_stage_items",
    "subjective_strict_scores",
]
