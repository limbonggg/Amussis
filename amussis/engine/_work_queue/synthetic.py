"""Synthetic work-queue item builders and dimension scoring.

Builds workflow stage items, score checkpoint items, create-plan items,
subjective dimension items, and subjective score lookups.
"""

from __future__ import annotations

from datetime import datetime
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
from amussis.engine._plan.refresh_lifecycle import (
    current_lifecycle_phase,
    subjective_review_completed_for_scan,
)
from amussis.engine._plan.triage.snapshot import build_triage_snapshot
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._state.issue_semantics import is_review_work_item
from amussis.engine._work_queue.assessment_refresh import (
    same_cycle_assessment_coverage,
)
from amussis.engine._work_queue.helpers import detail_dict
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item,
    build_create_plan_item,
    build_deferred_disposition_item,
    build_import_scores_item,
    build_run_scan_item,
    build_score_checkpoint_item,
)
from amussis.engine._work_queue.types import (
    SubjectiveDimensionItem,
    WorkQueueItem,
    WorkflowStageItem,
)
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


def _suppressed_same_cycle_refresh(
    *,
    state: StateModel,
    dimension_key: str,
    stale: bool,
    current_phase: str | None,
    covered_revisions: dict[str, set[str]],
    legacy_latest_audit_ts: str,
) -> bool:
    """True when this cycle's refresh already covers a stale dimension."""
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


def _subjective_prepare_command(cli_keys: list[str]) -> str:
    """Build the ``review --prepare`` command for a subjective dimension."""
    command = "amussis review --prepare"
    if cli_keys:
        command += " --dimensions " + ",".join(cli_keys)
    return command


def _needs_subjective_review(
    *,
    is_unassessed: bool,
    is_stale: bool,
    is_below_target: bool,
    postflight_scan_completed_this_scan: bool,
    review_completed_this_scan: bool,
    strict_val: float | None,
) -> bool:
    """Decide whether a dimension is surfaced as review work.

    Unassessed dimensions always are. A stale dimension needs either no
    numeric score (nothing to stand on) or an accompanying below-target
    reading; below target alone surfaces only after the postflight scan and
    before this scan's review completed.
    """
    if is_unassessed:
        return True
    if is_stale and strict_val is None:
        return True
    return is_below_target and (
        is_stale
        or (postflight_scan_completed_this_scan and not review_completed_this_scan)
    )


def build_subjective_items(
    state: StateModel,
    issues: dict,
    *,
    threshold: float = 100.0,
    plan: PlanModel | None = None,
) -> list[WorkQueueItem]:
    """Create synthetic subjective work items."""
    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not dim_scores:
        return []
    threshold = max(0.0, min(100.0, float(threshold)))

    subjective_entries = all_subjective_entries(
        cast(dict[str, Any], state), dim_scores=dim_scores
    )
    if not subjective_entries:
        return []
    unassessed_dims = {
        str(name).strip()
        for name in unassessed_subjective_dimensions(
            dim_scores
        )
    }

    review_open_by_dim: dict[str, int] = {}
    for issue in issues.values():
        if issue.get("status") != Status.OPEN:
            continue
        if is_review_work_item(issue):
            dim_key = str(detail_dict(issue).get("dimension", "")).strip().lower()
            if dim_key:
                review_open_by_dim[dim_key] = review_open_by_dim.get(dim_key, 0) + 1

    items: list[WorkQueueItem] = []
    plan_model: PlanModel | None = None
    if isinstance(plan, dict):
        plan_model = cast(PlanModel, plan)
    current_phase = (
        current_lifecycle_phase(plan_model) if plan_model is not None else None
    )
    current_scan_count = int(state.get("scan_count", 0) or 0)
    postflight_scan_completed_this_scan = False
    if isinstance(plan, dict):
        refresh_state = plan.get("refresh_state")
        if isinstance(refresh_state, dict):
            postflight_scan_completed_this_scan = (
                refresh_state.get("postflight_scan_completed_at_scan_count")
                == current_scan_count
            )
    review_completed_this_scan = (
        subjective_review_completed_for_scan(
            plan_model, scan_count=current_scan_count
        )
        if plan_model is not None
        else False
    )
    covered_revisions, legacy_latest_audit_ts = same_cycle_assessment_coverage(
        cast(dict[str, Any], state),
        cast(dict[str, Any] | None, plan),
        review_completed_this_scan=review_completed_this_scan,
    )

    for entry in subjective_entries:
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
        strict_val = coerce_percent(strict_raw)
        dim_key = _canonical_subjective_dimension_key(name)
        aliases = set(_subjective_dimension_aliases(name))
        cli_keys = [
            str(key).strip().lower()
            for key in entry.get("cli_keys", [])
            if str(key).strip()
        ]
        aliases.update(cli_keys)
        aliases.update(slugify(key) for key in cli_keys)
        open_review = sum(review_open_by_dim.get(alias, 0) for alias in aliases)
        is_unassessed = bool(entry.get("placeholder")) or (
            name in unassessed_dims
            or (
                strict_val is not None
                and strict_val <= 0.0
                and coerce_count(entry.get("failing")) == 0
            )
        )
        is_stale = bool(entry.get("stale"))
        is_below_target = strict_val is not None and strict_val < threshold
        if not _needs_subjective_review(
            is_unassessed=is_unassessed,
            is_stale=is_stale,
            is_below_target=is_below_target,
            postflight_scan_completed_this_scan=postflight_scan_completed_this_scan,
            review_completed_this_scan=review_completed_this_scan,
            strict_val=strict_val,
        ):
            continue
        if _suppressed_same_cycle_refresh(
            state=state,
            dimension_key=dim_key,
            stale=is_stale,
            current_phase=current_phase,
            covered_revisions=covered_revisions,
            legacy_latest_audit_ts=legacy_latest_audit_ts,
        ):
            continue
        if open_review > 0:
            primary_command = "amussis show review --status open"
        else:
            primary_command = _subjective_prepare_command(cli_keys)
        reason_tags = []
        if is_unassessed:
            reason_tags.append("unassessed")
        if is_below_target:
            reason_tags.append("below target")
        if is_stale:
            reason_tags.append("stale")
        reasons = ", ".join(reason_tags)
        score_cell = "n/a" if strict_val is None else f"{strict_val:.1f}"
        summary = f"Subjective review needed: {name} ({score_cell}%) [{reasons}]"
        item: SubjectiveDimensionItem = {
            "id": f"subjective::{slugify(dim_key)}",
            "detector": "subjective_assessment",
            "file": ".",
            "confidence": "medium",
            "summary": summary,
            "detail": {
                "dimension_name": name,
                "dimension": dim_key,
                "failing": coerce_count(entry.get("failing")),
                "strict_score": strict_val,
                "open_review_issues": open_review,
                "cli_keys": cli_keys,
            },
            "status": Status.OPEN,
            "kind": "subjective_dimension",
        }
        item["primary_command"] = primary_command
        item["initial_review"] = is_unassessed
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
