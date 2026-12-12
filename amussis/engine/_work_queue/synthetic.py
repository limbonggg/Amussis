"""Synthetic work-queue item builders and dimension scoring.

Builds workflow stage items, score checkpoint items, and create-plan
items, plus subjective score lookups. Subjective dimensions are not
queue rows: they surface as canonical assessment requests in state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from amussis.base.enums import Status
from amussis.engine.plan_state import PlanModel

if TYPE_CHECKING:
    from amussis.state_io import StateModel

from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.text_utils import slugify
from amussis.engine._plan.constants import (
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._plan.triage.snapshot import build_triage_snapshot
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._state.issue_semantics import is_review_work_item
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item,
    build_create_plan_item,
    build_deferred_disposition_item,
    build_import_scores_item,
    build_run_scan_item,
    build_score_checkpoint_item,
)
from amussis.engine._work_queue.types import WorkQueueItem, WorkflowStageItem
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
from amussis.intelligence.integrity import (
    unassessed_subjective_dimensions,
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


def build_subjective_items(
    state: StateModel,
    issues: dict,
    *,
    threshold: float = 100.0,
    plan: PlanModel | None = None,
) -> list[WorkQueueItem]:
    """Build canonical assessment-request items for owed dimensions.

    Dimensions needing (re-)review surface as the canonical
    ``subjective_review::.::<dimension>`` requests the scan phase
    mints, never as retired ``subjective::*`` queue mirrors. Existing
    open requests pass through (their persisted reason splits the
    lanes); an owed dimension with no request yet — the state right
    after a fresh scan baseline, before the phase result merges —
    gets a synthesized request so ``next`` can serve the review door
    instead of hiding the work. ``initial_review`` marks unscored
    dimensions.
    """
    from amussis.engine._plan.policy.stale import (
        current_stale_ids,
        current_under_target_ids,
        current_unscored_ids,
    )
    from amussis.engine._state.issue_semantics import is_assessment_request

    unscored_ids = current_unscored_ids(state)
    stale_ids = current_stale_ids(state)
    under_target_ids = current_under_target_ids(state, target_strict=threshold)
    unscored_dims = {
        issue_id.removeprefix("subjective::")
        for issue_id in unscored_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }
    wanted_dims = unscored_dims | {
        issue_id.removeprefix("subjective::")
        for issue_id in stale_ids | under_target_ids
        if isinstance(issue_id, str) and issue_id.startswith("subjective::")
    }
    if not wanted_dims:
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

    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")).keys())
    existing_dims: set[str] = set()
    items: list[WorkQueueItem] = []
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
        existing_item = cast(WorkQueueItem, dict(issue))
        existing_item.setdefault("id", str(issue_id))
        existing_item.setdefault("kind", "issue")
        existing_item["initial_review"] = (
            str(detail.get("reason", "")).strip().lower() == "unassessed"
            or dimension in unscored_dims
        )
        items.append(existing_item)

    for dim_key in sorted(wanted_dims - existing_dims):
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
