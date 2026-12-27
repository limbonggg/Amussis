"""Synthetic work-queue item builders and dimension scoring.

Builds workflow stage items, score checkpoint items, and create-plan
items, plus subjective score lookups. Subjective dimensions are not
queue rows: they surface as canonical assessment requests in state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from amussis.engine.plan_state import PlanModel

if TYPE_CHECKING:
    from amussis.state_io import StateModel

from amussis.base.coercions import (
    coerce_mapping,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.text_utils import slugify
from amussis.engine._work_queue.assessment_refresh import (
    same_cycle_assessment_coverage,
)
from amussis.engine._work_queue.synthetic_subjective import (
    _collect_persisted_requests,
    _enriched_persisted_request,
    _has_open_persisted_request,
    _suppressed_same_cycle_refresh,
    _synthesized_subjective_items,
)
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
    build_triage_snapshot,
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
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


def _strict_score_aliases(entry: dict[str, Any], name: str) -> set[str]:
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
    return aliases


def _resolve_strict_score(entry: dict[str, Any]) -> tuple[float, set[str]] | None:
    name = str(entry.get("name", "")).strip()
    if not name:
        return None
    strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
    strict_val = coerce_percent(strict_raw)
    if strict_val is None:
        return None
    return strict_val, _strict_score_aliases(entry, name)


def subjective_strict_scores(state: StateModel | dict[str, Any]) -> dict[str, float]:
    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not dim_scores:
        return {}

    entries = all_subjective_entries(cast(dict[str, Any], state), dim_scores=dim_scores)
    scores: dict[str, float] = {}
    for entry in entries:
        resolved = _resolve_strict_score(entry)
        if resolved is None:
            continue
        strict_val, aliases = resolved
        for alias in aliases:
            scores[alias] = strict_val
    return scores


def _triage_stage_presence(
    plan: PlanModel, state: StateModel
) -> tuple[set[str], set[str], int]:
    order = coerce_sequence(plan.get("queue_order"))
    present_ids = set(order) & TRIAGE_IDS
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
    if (
        not present_names
        and triage_snapshot.live_open_ids
        and triage_snapshot.triage_has_run
        and triage_snapshot.is_triage_stale
    ):
        present_names = {name for name, _sid in TRIAGE_STAGE_SPECS}
        confirmed = set()
    return present_names, confirmed, len(triage_snapshot.live_open_ids)


def _triage_stage_blocked_by(
    name: str, present_names: set[str], confirmed: set[str]
) -> list[str]:
    deps = TRIAGE_STAGE_DEPENDENCIES.get(name, set())
    return sorted(
        f"triage::{dep}" for dep in deps if dep in present_names and dep not in confirmed
    )


def _triage_stage_item(
    name: str,
    sid: str,
    *,
    present_names: set[str],
    confirmed: set[str],
    open_review_count: int,
    label_map: dict[str, str],
) -> WorkflowStageItem:
    blocked_by = _triage_stage_blocked_by(name, present_names, confirmed)
    prompt_stage = None if name == "commit" else name
    cmd = (
        triage_manual_stage_command(name)
        if prompt_stage is None
        else triage_stage_prompt_command(name)
    )
    label = label_map.get(name, name)
    item: WorkflowStageItem = {
        "id": sid,
        "tier": 1,
        "confidence": "high",
        "detector": "triage",
        "file": ".",
        "kind": "workflow_stage",
        "summary": f"Triage: {label}",
        "detail": {
            "total_review_issues": open_review_count,
            "stage": name,
            "stage_label": label,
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
    return item


def build_triage_stage_items(plan: PlanModel, state: StateModel) -> list[WorkQueueItem]:
    """Build synthetic work items for each ``triage::*`` stage ID in the queue.

    Returns an empty list when no triage stages are pending.
    """
    present_names, confirmed, open_review_count = _triage_stage_presence(plan, state)
    if not present_names:
        return []
    label_map = dict(TRIAGE_STAGE_LABELS)
    return [
        _triage_stage_item(
            name,
            sid,
            present_names=present_names,
            confirmed=confirmed,
            open_review_count=open_review_count,
            label_map=label_map,
        )
        for name, sid in TRIAGE_STAGE_SPECS
        if name in present_names and name not in confirmed
    ]


def _subjective_ids_to_dims(issue_ids: set[str]) -> set[str]:
    return {
        issue_id.removeprefix("subjective::")
        for issue_id in issue_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }


def _subjective_dimension_sets(
    state: StateModel, threshold: float
) -> tuple[set[str], set[str], set[str]]:
    from amussis.engine.plan_triage import (
        current_stale_ids,
        current_under_target_ids,
        current_unscored_ids,
    )

    unscored_dims = _subjective_ids_to_dims(current_unscored_ids(state))
    stale_dims_all = _subjective_ids_to_dims(current_stale_ids(state))
    under_target_dims = _subjective_ids_to_dims(
        current_under_target_ids(state, target_strict=threshold)
    )
    # Stale re-surfaces only when below target (or scoreless); that
    # check runs on projected entries (under-target ids exclude stale).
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
    return unscored_dims, stale_dims_all, wanted_dims


def _subjective_display_by_dim(state: StateModel) -> dict[str, str]:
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
    return display_by_dim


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
    from amussis.engine.plan_ops import (
        lifecycle_scan_count,
        subjective_review_completed_for_scan,
    )

    # A trusted import marks review complete for this scan; honor the
    # marker for synthesis, while persisted requests stay authoritative.
    review_completed = plan is not None and subjective_review_completed_for_scan(
        plan, scan_count=lifecycle_scan_count(state)
    )

    unscored_dims, stale_dims_all, wanted_dims = _subjective_dimension_sets(
        state, threshold
    )
    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")).keys())
    # Persisted open requests pass through below even when no dimension
    # is currently wanted (their persisted reason splits the lanes);
    # only synthesis is gated by ``wanted_dims``. With neither wanted
    # dimensions nor a presented persisted request, skip the rest.
    if not wanted_dims and not _has_open_persisted_request(issues, skipped_ids):
        return []

    display_by_dim = _subjective_display_by_dim(state)
    subjective_scores = subjective_strict_scores(state)
    items, existing_dims = _collect_persisted_requests(
        state,
        issues,
        skipped_ids=skipped_ids,
        unscored_dims=unscored_dims,
        subjective_scores=subjective_scores,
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
    items.extend(
        _synthesized_subjective_items(
            state,
            wanted_dims=wanted_dims,
            existing_dims=existing_dims,
            unscored_dims=unscored_dims,
            stale_dims_all=stale_dims_all,
            review_completed=review_completed,
            covered_revisions=covered_revisions,
            legacy_latest_audit_ts=legacy_latest_audit_ts,
            current_phase=current_phase,
            display_by_dim=display_by_dim,
            skipped_ids=skipped_ids,
        )
    )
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
