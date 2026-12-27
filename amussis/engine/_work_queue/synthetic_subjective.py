"""Helpers for synthetic subjective assessment requests and refresh suppression."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.enums import Status
from amussis.base.registry import DETECTORS
from amussis.base.text_utils import slugify
from amussis.engine.contracts.issues import is_assessment_request
from amussis.engine._work_queue.helpers import (
    is_review_issue,
    is_subjective_issue,
    primary_command_for_issue,
    review_issue_weight,
    supported_fixers_for_item,
)
from amussis.engine._work_queue.types import WorkQueueItem

if TYPE_CHECKING:
    from amussis.engine.contracts.state_types import StateModel


def _is_initial_subjective_request(
    reason: str, dimension: str, unscored_dims: set[str]
) -> bool:
    return reason == "unassessed" or dimension in unscored_dims


def _default_action_type(item: WorkQueueItem) -> str:
    meta = DETECTORS.get(str(item.get("detector", "")))
    return meta.action_type if meta else "manual_fix"


def _persisted_subjective_score(
    item: WorkQueueItem,
    detail: dict[str, Any],
    subjective_scores: dict[str, float],
) -> float | None:
    stored_score = coerce_percent(item.get("subjective_score"))
    if stored_score is not None:
        return stored_score
    if not item["is_subjective"]:
        return None
    dim_name = str(detail.get("dimension_name", ""))
    dim_key = str(detail.get("dimension", "")) or slugify(dim_name)
    return subjective_scores.get(dim_key, subjective_scores.get(dim_name.lower()))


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
        "initial_review",
        _is_initial_subjective_request(reason, dimension, unscored_dims),
    )
    item.setdefault("action_type", _default_action_type(item))
    item["is_review"] = is_review_issue(item)
    item["is_subjective"] = is_subjective_issue(item)
    item.setdefault(
        "review_weight", review_issue_weight(item) if item["is_review"] else None
    )
    item["subjective_score"] = _persisted_subjective_score(
        item, detail, subjective_scores
    )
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


def _is_open_assessment_request(
    issue_id: object, issue: object, skipped_ids: set[str]
) -> bool:
    if not isinstance(issue, dict):
        return False
    if not is_assessment_request(issue):
        return False
    if issue.get("status") not in {None, Status.OPEN}:
        return False
    return str(issue_id) not in skipped_ids


def _has_open_persisted_request(
    issues: dict[str, Any] | None, skipped_ids: set[str]
) -> bool:
    return any(
        _is_open_assessment_request(issue_id, issue, skipped_ids)
        for issue_id, issue in (issues or {}).items()
    )


def _collect_persisted_requests(
    state: StateModel,
    issues: dict[str, Any] | None,
    *,
    skipped_ids: set[str],
    unscored_dims: set[str],
    subjective_scores: dict[str, float],
) -> tuple[list[WorkQueueItem], set[str]]:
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
        items.append(
            _enriched_persisted_request(
                state, issue_id, issue, unscored_dims, subjective_scores
            )
        )
    return items, existing_dims


def _same_cycle_refresh_payload(
    state: dict[str, Any], dimension_key: str
) -> dict[str, Any] | None:
    assessments = coerce_mapping(state.get("subjective_assessments")) or {}
    payload = assessments.get(dimension_key)
    if not isinstance(payload, dict):
        return None
    if payload.get("placeholder") or payload.get("provisional_override"):
        return None
    return payload


def _refresh_issue_identity(payload: dict[str, Any]) -> tuple[str, str] | None:
    refresh_reason = str(payload.get("refresh_reason", "")).strip()
    if not refresh_reason.startswith("review_issue_"):
        return None
    assessed_at = str(payload.get("assessed_at", "")).strip()
    if assessed_at == "":
        return None
    return refresh_reason, assessed_at


def _fixed_refresh_is_current(
    payload: dict[str, Any], assessed_at: str, legacy_latest_audit_ts: str
) -> bool:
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


def _assessed_revision_is_covered(
    dimension_key: str,
    assessed_at: str,
    covered_revisions: dict[str, set[str]],
    legacy_latest_audit_ts: str,
) -> bool:
    if assessed_at in covered_revisions.get(dimension_key, set()):
        return True
    return bool(legacy_latest_audit_ts) and assessed_at >= legacy_latest_audit_ts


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
    payload = _same_cycle_refresh_payload(state, dimension_key)
    if payload is None:
        return False
    identity = _refresh_issue_identity(payload)
    if identity is None:
        return False
    refresh_reason, assessed_at = identity
    if refresh_reason == "review_issue_fixed":
        return _fixed_refresh_is_current(
            payload, assessed_at, legacy_latest_audit_ts
        )
    return _assessed_revision_is_covered(
        dimension_key, assessed_at, covered_revisions, legacy_latest_audit_ts
    )


def _assessment_payload(
    state: StateModel | dict[str, Any], dim_key: str
) -> dict[str, Any]:
    assessments = coerce_mapping(state.get("subjective_assessments"))
    return coerce_mapping(assessments.get(dim_key))


def _stale_dim_proven_owed(
    dim_key: str,
    payload: dict[str, Any],
    *,
    stale_dims_all: set[str],
    covered_revisions: dict[str, set[str]],
) -> bool:
    assessed_at = str(payload.get("assessed_at", "")).strip()
    refresh_reason = str(payload.get("refresh_reason", "")).strip()
    if dim_key not in stale_dims_all:
        return False
    if payload.get("placeholder") or payload.get("provisional_override"):
        return True
    if not refresh_reason.startswith("review_issue_"):
        return True
    if not covered_revisions:
        return False
    return assessed_at not in covered_revisions.get(dim_key, set())


def _review_completed_allows_synthesis(
    state: StateModel | dict[str, Any],
    dim_key: str,
    *,
    stale_dims_all: set[str],
    covered_revisions: dict[str, set[str]],
    unscored_dims: set[str],
) -> bool:
    payload = _assessment_payload(state, dim_key)
    proven_owed = _stale_dim_proven_owed(
        dim_key,
        payload,
        stale_dims_all=stale_dims_all,
        covered_revisions=covered_revisions,
    )
    return proven_owed or dim_key in unscored_dims


def _subjective_review_item(
    dim_key: str, display: str, *, is_initial: bool
) -> WorkQueueItem:
    reason = "unassessed" if is_initial else "stale"
    item: WorkQueueItem = {
        "id": f"subjective_review::.::{dim_key}",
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
    return item


def _synthesized_subjective_items(
    state: StateModel | dict[str, Any],
    *,
    wanted_dims: set[str],
    existing_dims: set[str],
    unscored_dims: set[str],
    stale_dims_all: set[str],
    review_completed: bool,
    covered_revisions: dict[str, set[str]],
    legacy_latest_audit_ts: str,
    current_phase: str | None,
    display_by_dim: dict[str, str],
    skipped_ids: set[str],
) -> list[WorkQueueItem]:
    items: list[WorkQueueItem] = []
    for dim_key in sorted(wanted_dims - existing_dims):
        if review_completed and not _review_completed_allows_synthesis(
            state,
            dim_key,
            stale_dims_all=stale_dims_all,
            covered_revisions=covered_revisions,
            unscored_dims=unscored_dims,
        ):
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
        items.append(
            _subjective_review_item(
                dim_key,
                display_by_dim.get(dim_key, dim_key),
                is_initial=dim_key in unscored_dims,
            )
        )
    return items
