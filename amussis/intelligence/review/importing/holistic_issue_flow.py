"""Issue validation and stale-resolution helpers for holistic review imports."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.engine.contracts.issues import make_issue
import amussis.engine._state.filtering as _state_filtering
from amussis.engine._state.schema import Issue, StateModel
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_types import (
    ReviewIssuePayload,
    ReviewScopePayload,
)
from amussis.intelligence.review.importing.contracts_validation import (
    validate_review_issue_payload,
)
if TYPE_CHECKING:
    from amussis.state_io import ScanDiff

from amussis.intelligence.review.importing.payload import (
    normalize_review_confidence,
    review_tier,
)
from amussis.intelligence.review.importing.resolution import (
    auto_resolve_review_issues,
)

_POSITIVE_PREFIXES = (
    "good ",
    "well ",
    "strong ",
    "clean ",
    "excellent ",
    "nice ",
    "solid ",
)


def _build_holistic_detail(
    *,
    content_hash: str,
    dimension: str,
    related_files: list[str],
    evidence: list[str],
    suggestion: str,
    reasoning: str,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "holistic": True,
        "dimension": dimension,
        "related_files": related_files,
        "evidence": evidence,
        "suggestion": suggestion,
        "reasoning": reasoning,
    }
    detail["summary_hash"] = content_hash
    return detail


def validate_and_build_issues(
    issues_list: list[ReviewIssuePayload],
    holistic_prompts: dict[str, Any],
    lang_name: str,
    *,
    project_root: Path | str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate raw holistic issues and build state-ready issue dicts.

    Returns (review_issues, skipped, dismissed_concerns).
    """
    review_issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    dismissed_concerns: list[dict[str, Any]] = []
    allowed_dimensions = {
        dim for dim in holistic_prompts if isinstance(dim, str) and dim.strip()
    }

    for idx, raw_issue in enumerate(issues_list):
        issue, issue_errors = validate_review_issue_payload(
            raw_issue,
            label=f"issues[{idx}]",
            allowed_dimensions=allowed_dimensions,
            allow_dismissed=True,
            project_root=project_root,
        )
        if issue_errors:
            skipped.append(
                {
                    "index": idx,
                    "missing": issue_errors,
                    "identifier": (
                        raw_issue.get("identifier", "<none>")
                        if isinstance(raw_issue, dict)
                        else "<none>"
                    ),
                }
            )
            continue
        if issue is None:
            raise ValueError(
                "review issue payload missing after validation succeeded"
            )

        if issue.get("concern_verdict") == "dismissed":
            fingerprint = issue.get("concern_fingerprint", "")
            if fingerprint:
                dismissed_concerns.append(
                    {
                        "fingerprint": fingerprint,
                        "concern_type": issue.get("concern_type", ""),
                        "concern_file": issue.get("concern_file", ""),
                        "reasoning": issue.get("reasoning", ""),
                    }
                )
            continue

        summary_text = str(issue.get("summary", ""))
        if summary_text.lower().startswith(_POSITIVE_PREFIXES):
            skipped.append(
                {
                    "index": idx,
                    "missing": ["positive observation (not a defect)"],
                    "identifier": issue.get("identifier", "<none>"),
                }
            )
            continue

        dimension = issue["dimension"]

        is_confirmed_concern = issue.get("concern_verdict") == "confirmed"
        detector = "concerns" if is_confirmed_concern else "review"

        content_hash = hashlib.sha256(summary_text.encode()).hexdigest()[:8]
        detail = _build_holistic_detail(
            content_hash=content_hash,
            dimension=dimension,
            related_files=issue["related_files"],
            evidence=issue["evidence"],
            suggestion=issue.get("suggestion", ""),
            reasoning=issue.get("reasoning", ""),
        )
        if is_confirmed_concern:
            detail["concern_type"] = issue.get("concern_type", "")
            detail["concern_verdict"] = "confirmed"

        prefix = "concern" if is_confirmed_concern else "holistic"
        issue_file = issue.get("concern_file", "") if is_confirmed_concern else ""
        confidence = normalize_review_confidence(issue.get("confidence", "low"))
        imported: dict[str, Any] = dict(
            make_issue(
                detector=detector,
                file=issue_file,
                name=f"{prefix}::{dimension}::{issue['identifier']}",
                tier=review_tier(confidence, holistic=True),
                confidence=confidence,
                summary=summary_text,
                detail=detail,
            )
        )
        imported["lang"] = lang_name
        review_issues.append(imported)

    return review_issues, skipped, dismissed_concerns


def collect_imported_dimensions(
    *,
    issues_list: list[ReviewIssuePayload],
    review_issues: list[dict[str, Any]],
    assessments: dict[str, Any] | None,
    review_scope: ReviewScopePayload | dict[str, Any] | None,
    valid_dimensions: set[str],
) -> set[str]:
    """Return normalized dimensions this import explicitly covered."""
    imported_dimensions: set[str] = set()

    if isinstance(review_scope, dict):
        scope_dims = review_scope.get("imported_dimensions")
        if isinstance(scope_dims, list):
            for raw_dim in scope_dims:
                normalized = normalize_dimension_name(str(raw_dim))
                if normalized in valid_dimensions:
                    imported_dimensions.add(normalized)

    for payload_issue in issues_list:
        normalized = normalize_dimension_name(str(payload_issue.get("dimension", "")))
        if normalized in valid_dimensions:
            imported_dimensions.add(normalized)

    for issue in review_issues:
        detail = issue.get("detail")
        if not isinstance(detail, dict):
            continue
        normalized = normalize_dimension_name(str(detail.get("dimension", "")))
        if normalized in valid_dimensions:
            imported_dimensions.add(normalized)

    for raw_dim in (assessments or {}):
        normalized = normalize_dimension_name(str(raw_dim))
        if normalized in valid_dimensions:
            imported_dimensions.add(normalized)

    return imported_dimensions


def _restore_reported_merged_duplicates(
    state: StateModel,
    new_ids: set[str],
    diff: dict[str, Any],
) -> None:
    """Reopen one reported duplicate per closed merge group.

    ``review --merge`` closes a duplicate as ``auto_resolved`` pointing at
    its primary. A later holistic import can re-report the duplicate while
    omitting the primary: the upsert keeps the duplicate closed because the
    primary still exists, then the stale cleanup fixes the omitted primary
    -- leaving no open representative for a finding the import still
    reports. Reconcile against the post-cleanup state: for each reported
    duplicate whose whole merge group is closed, reopen that duplicate as
    the group's stand-in, using the same reopen shape ``upsert_issues``
    uses when a primary disappears. Siblings are resolved in sequence
    against the live state, so an earlier reopened sibling represents the
    group for the later ones, and no merge attestation is ever rewritten:
    unreported duplicates stay closed, a still-represented group keeps its
    duplicates merged, and a primary that returns later finds them merged
    into itself again. Decisions are made against the group as this
    pass found it: a reopen severs the reopened row's own merge link,
    but later siblings still resolve through the pass-start edges,
    and reopens within the pass are visible to later entries.
    """
    if not new_ids:
        return
    work_items: object = state.get("work_items")
    if not isinstance(work_items, dict):
        work_items = state.get("issues")
    if not isinstance(work_items, dict):
        return

    # Legacy rows recorded the merge link only in the primary's
    # ``detail.merged_from``; mirror the upsert index (first claimant).
    legacy_primary_by_duplicate: dict[str, str] = {}
    for primary_id, primary in work_items.items():
        if not isinstance(primary, dict):
            continue
        detail = primary.get("detail")
        merged_from = detail.get("merged_from") if isinstance(detail, dict) else None
        if not isinstance(merged_from, list):
            continue
        for duplicate_id in merged_from:
            if (
                isinstance(duplicate_id, str)
                and duplicate_id
                and duplicate_id not in legacy_primary_by_duplicate
            ):
                legacy_primary_by_duplicate[duplicate_id] = str(primary_id)

    # Decide against a snapshot taken before any reopening: reopening
    # pops the attestation connecting the stand-in to its group, so
    # later siblings decided against live state could no longer reach
    # it once a refreshed primary's member list is gone too. The
    # snapshot keeps those edges; its status advances as each
    # stand-in reopens, while live rows keep the attestation pop.
    representative_state = {
        issue_id: dict(row) if isinstance(row, dict) else row
        for issue_id, row in work_items.items()
    }
    # The snapshot only advances status on reopens, so one adjacency
    # serves the whole pass.
    adjacency = _state_filtering.merge_group_adjacency(
        representative_state, legacy_primary_by_duplicate.get
    )

    for duplicate_id in sorted(new_ids):
        duplicate = work_items.get(duplicate_id)
        if not isinstance(duplicate, dict):
            continue
        if duplicate.get("status") != "auto_resolved" or duplicate.get("suppressed"):
            continue
        attestation = duplicate.get("resolution_attestation")
        if not isinstance(attestation, dict) or attestation.get("kind") != "issue_merge":
            continue
        if _state_filtering.merge_group_representative(
            duplicate_id,
            representative_state,
            legacy_primary_of=legacy_primary_by_duplicate.get,
            adjacency=adjacency,
        ):
            continue
        duplicate["reopen_count"] = duplicate.get("reopen_count", 0) + 1
        duplicate.pop("resolution_attestation", None)
        duplicate.update(
            status="open",
            resolved_at=None,
            resolution_kind=None,
            note=(
                f"Reopened (×{duplicate['reopen_count']}) "
                "— reappeared in import (was auto_resolved)"
            ),
        )
        snapshot_duplicate = representative_state.get(duplicate_id)
        if isinstance(snapshot_duplicate, dict):
            snapshot_duplicate["status"] = "open"
        diff.setdefault("reopened", 0)
        diff["reopened"] += 1

def auto_resolve_stale_holistic(
    state: StateModel,
    new_ids: set[str],
    diff: ScanDiff,
    utc_now_fn,
    *,
    imported_dimensions: set[str] | None = None,
    full_sweep_included: bool | None = None,
    preserve_open_issue_ids: set[str] | None = None,
) -> None:
    """Auto-resolve open holistic issues not present in the latest import."""
    preserved_ids = {
        issue_id.strip()
        for issue_id in (preserve_open_issue_ids or set())
        if isinstance(issue_id, str) and issue_id.strip()
    }
    scope_dimensions = {
        normalize_dimension_name(dim)
        for dim in (imported_dimensions or set())
        if isinstance(dim, str) and dim.strip()
    }
    if not scope_dimensions:
        return

    def _should_resolve(issue: Issue) -> bool:
        if str(issue.get("id", "")) in preserved_ids:
            return False
        if issue.get("detector") not in ("review", "concerns"):
            return False
        detail = issue.get("detail")
        if not isinstance(detail, dict) or not detail.get("holistic"):
            return False
        dimension = normalize_dimension_name(str(detail.get("dimension", "")))
        return dimension in scope_dimensions

    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest holistic re-import",
        should_resolve=_should_resolve,
        utc_now_fn=utc_now_fn,
    )
    _restore_reported_merged_duplicates(state, new_ids, diff)


__all__ = [
    "auto_resolve_stale_holistic",
    "collect_imported_dimensions",
    "validate_and_build_issues",
]
