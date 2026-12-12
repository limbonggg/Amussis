"""Issue validation and stale-resolution helpers for holistic review imports."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.engine.contracts.issues import make_issue, utc_now
import amussis.engine._state.filtering as _state_filtering
from amussis.engine.state_api import Issue, StateModel
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_types import (
    ReviewIssuePayload,
    ReviewScopePayload,
)
from amussis.intelligence.review.importing.contracts_validation import (
    validate_review_issue_payload,
)
if TYPE_CHECKING:
    from amussis.engine.state_api import ScanDiff

from amussis.intelligence.review.importing.payload import (
    normalize_review_confidence,
    review_tier,
)
from amussis.intelligence.review.importing.resolution import (
    auto_resolve_review_issues,
)

# Coverage gate for the auto-resolve disposition (RV-P0-3/D-E): a full-sweep
# import may FIX unreported findings only in dimensions whose self-reported
# coverage meets this ratio against the packet-joined expected evidence.
# Below the gate (or with no joined expectation) the finding is quarantined.
COVERAGE_GATE_RATIO = 0.5

# Explicit payload kind that marks an entry a positive observation rather
# than a defect (RV-P2-4). The old summary-prefix heuristic ("good ...",
# "clean ...") silently dropped defect findings whose summary merely
# started with a praise word, so it is gone: only an explicit ``kind``
# (or ``observation``) field opts an entry out of defect filing.
_POSITIVE_KINDS = {"positive", "observation", "praise"}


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

    Returns (review_issues, skipped, dismissed_concerns). Duplicate-
    identifier warnings (RV-P2-5) ride in ``skipped`` entries carrying a
    ``"warning"`` key instead of ``"missing"``; callers split them out —
    they warn, they never refuse the import.
    """
    review_issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    dismissed_concerns: list[dict[str, Any]] = []
    _identifier_dimensions: dict[str, set[str]] = {}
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
        # P2-5: the same identifier filed under two dimensions in one
        # import (a sweep batch plus its per-dimension batch) is almost
        # always the same defect charged twice (RV-P1-4/D-A). The import
        # keeps both — cross-dimension dedup in ``review --merge`` is the
        # deliberate owner — but the double-charge is never silent.
        if isinstance(raw_issue, dict):
            identifier_key = str(raw_issue.get("identifier", "")).strip()
            dimension_key = normalize_dimension_name(
                str(raw_issue.get("dimension", ""))
            )
            if identifier_key and dimension_key:
                seen = _identifier_dimensions.setdefault(identifier_key, set())
                seen.add(dimension_key)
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
        # RV-P2-4: only an explicit ``kind`` opts an entry out of defect
        # filing. A defect summary that merely starts with a praise word
        # ("Clean code violation ...") is a defect and imports.
        kind_text = str(issue.get("kind", "")).strip().lower()
        if kind_text in _POSITIVE_KINDS:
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

    for identifier_key, dimensions_seen in sorted(_identifier_dimensions.items()):
        if len(dimensions_seen) > 1:
            # Warnings ride in ``skipped``'s list only where the caller
            # already renders them; the import outcome additionally
            # surfaces them via diff["warnings"] (see holistic.py). They
            # must NOT count as skipped issues or they would refuse the
            # import under ``_raise_on_partial_skip``.
            skipped.append(
                {
                    "warning": (
                        f"duplicate identifier {identifier_key!r} filed under "
                        f"multiple dimensions ({', '.join(sorted(dimensions_seen))}); "
                        "the same defect may be charged more than once — confirm "
                        "one primary dimension (RV-P2-5)"
                    ),
                    "identifier": identifier_key,
                }
            )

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
        duplicate["last_reopened_at"] = utc_now()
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

def _dimension_coverage_ratios(
    coverage: object,
    expected_evidence: object,
) -> dict[str, float]:
    """Per-dimension read/expected ratios from joined coverage, or ``{}``.

    Only dimensions with a *joined* expectation (``files_expected`` is a
    positive int and the frozen evidence list is present) yield a ratio;
    an unknown expectation never fabricates one. The ratio reuses the
    coverage command's denominator rule (never smaller than the listed
    evidence) so the gate and the display agree.
    """
    ratios: dict[str, float] = {}
    coverage_map = coverage if isinstance(coverage, dict) else {}
    expected_map = expected_evidence if isinstance(expected_evidence, dict) else {}
    for dimension, entry in coverage_map.items():
        if not isinstance(entry, dict):
            continue
        total = entry.get("files_expected")
        if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
            joined = expected_map.get(dimension)
            if isinstance(joined, tuple) and len(joined) == 2:
                files, extra = joined
                total = len(files) + (extra if isinstance(extra, int) else 0)
                if total <= 0:
                    continue
                files_read = entry.get("files_read")
                read = (
                    len({p for p in files_read if isinstance(p, str)})
                    if isinstance(files_read, list)
                    else 0
                )
                ratios[normalize_dimension_name(str(dimension))] = read / total
                continue
            continue
        evidence = entry.get("expected_evidence_files")
        listed = (
            {p for p in evidence if isinstance(p, str)}
            if isinstance(evidence, list)
            else set()
        )
        files_read = entry.get("files_read")
        read_set = (
            {p for p in files_read if isinstance(p, str)}
            if isinstance(files_read, list)
            else set()
        )
        denominator = max(total, len(listed))
        ratios[normalize_dimension_name(str(dimension))] = (
            len(read_set & listed) / denominator if denominator else 0.0
        )
    return ratios


def auto_resolve_stale_holistic(
    state: StateModel,
    new_ids: set[str],
    diff: ScanDiff,
    utc_now_fn,
    *,
    imported_dimensions: set[str] | None = None,
    full_sweep_included: bool | None = None,
    preserve_open_issue_ids: set[str] | None = None,
    resolve_missing: bool = False,
    dimension_coverage: object = None,
    expected_evidence: object = None,
) -> None:
    """Dispose of stale holistic issues not present in the latest import.

    RV-P0-3/D-E: an unreported finding is **quarantined** by default. It is
    only stamped ``fixed`` when the operator opted in with
    ``--resolve-missing``, or when the payload declares a full sweep *and*
    the dimension's joined coverage meets :data:`COVERAGE_GATE_RATIO`.
    ``full_sweep_included`` was previously plumbed but never consulted —
    that was the defect; it is now a load-bearing gate input. Both outcome
    lists land in ``diff`` (``resolved_details`` /
    ``quarantined_details`` + ``quarantine_by_dimension``).
    """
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

    ratios = _dimension_coverage_ratios(dimension_coverage, expected_evidence)

    # Merge-group exception (pre-existing contract, RV-P0-3 boundary): an
    # omitted merge primary whose duplicates ARE reported in this import
    # has an explicit representative, so it fixes (not quarantines) and
    # the restore pass reopens one duplicate as stand-in. Quarantining
    # the primary instead would strand the group with no closed member.
    # Rows may live under the legacy ``issues`` key (migrated to
    # ``work_items`` by the resolution passes below, after this scan),
    # so resolve through the same accessor those passes use.
    from amussis.engine.state_api import work_items_of

    _work_items_for_groups: dict = work_items_of(state) or {}
    if not _work_items_for_groups:
        from amussis.base.coercions import coerce_mapping

        _work_items_for_groups = dict(coerce_mapping(state.get("issues")))
    _reported_primary_ids: set[str] = set()
    for _row_id, _row in _work_items_for_groups.items():
        if not isinstance(_row, dict):
            continue
        _detail = _row.get("detail")
        _merged_from = _detail.get("merged_from") if isinstance(_detail, dict) else None
        if isinstance(_merged_from, list) and any(
            isinstance(m, str) and m in new_ids for m in _merged_from
        ):
            _reported_primary_ids.add(str(_row_id))
        # Reverse direction: a former stand-in (reopen severed its own
        # link) omitted while its primary returns fixes via the
        # primary's merged_from claim naming it.
        if str(_row_id) in new_ids and isinstance(_merged_from, list):
            for m in _merged_from:
                if isinstance(m, str):
                    _reported_primary_ids.add(m)
        _att = _row.get("resolution_attestation")
        if (
            isinstance(_att, dict)
            and _att.get("kind") == "issue_merge"
            and isinstance(_att.get("merged_into"), str)
            and str(_row_id) in new_ids
        ):
            _reported_primary_ids.add(str(_att["merged_into"]))

    def _dimension_of(issue: Issue) -> str:
        detail = issue.get("detail")
        if not isinstance(detail, dict):
            return ""
        return normalize_dimension_name(str(detail.get("dimension", "")))

    def _should_dispose(issue: Issue) -> bool:
        if str(issue.get("id", "")) in preserved_ids:
            return False
        if issue.get("detector") not in ("review", "concerns"):
            return False
        detail = issue.get("detail")
        if not isinstance(detail, dict) or not detail.get("holistic"):
            return False
        return _dimension_of(issue) in scope_dimensions

    def _fixable(issue: Issue) -> bool:
        if str(issue.get("id", "")) in _reported_primary_ids:
            return True
        if resolve_missing:
            return True
        if full_sweep_included is not True:
            return False
        ratio = ratios.get(_dimension_of(issue))
        return ratio is not None and ratio >= COVERAGE_GATE_RATIO

    # Two passes over distinct predicates: quarantinable-first would
    # consume the rows the fix pass needs, and vice versa. The sets are
    # disjoint by construction (fixable implies should-dispose), so run
    # the fix pass first, then quarantine whatever remains open.
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest holistic re-import",
        should_resolve=lambda issue: _should_dispose(issue) and _fixable(issue),
        utc_now_fn=utc_now_fn,
        disposition="fixed",
    )
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note=(
            "not reported in latest holistic re-import; quarantined "
            "pending operator confirmation (reopen or --resolve-missing)"
        ),
        should_resolve=_should_dispose,
        utc_now_fn=utc_now_fn,
        disposition="quarantined",
    )
    _restore_reported_merged_duplicates(state, new_ids, diff)


__all__ = [
    "auto_resolve_stale_holistic",
    "collect_imported_dimensions",
    "validate_and_build_issues",
]
