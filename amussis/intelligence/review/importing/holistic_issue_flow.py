"""Issue validation and stale-resolution helpers for holistic review imports."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.engine.contracts.issues import make_issue, utc_now
from amussis.engine.state_api import Issue, StateModel
from amussis.engine.state_api import merge_group_adjacency, merge_group_representative
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_types import (
    ReviewIssuePayload,
    ReviewScopePayload,
)
from amussis.intelligence.review.importing.contracts_validation import (
    validate_review_issue_payload,
)
from amussis.intelligence.review.importing.holistic_coverage import (
    _dimension_coverage_ratios,
)
from amussis.intelligence.review.importing.holistic_issue_flow_helpers import (
    _allowed_dimension_names,
    _build_imported_holistic_issue,
    _duplicate_identifier_warnings,
    _is_reopenable_merged_duplicate,
    _legacy_primary_by_duplicate,
    _normalized_dimension_keys,
    _normalized_scope_dimensions,
    _payload_issue_dimensions,
    _preserved_issue_ids,
    _record_dismissed_concern,
    _record_identifier_dimension,
    _reopen_merged_duplicate,
    _reported_primary_ids,
    _restore_work_items,
    _review_issue_dimensions,
    _skipped_positive_entry,
    _skipped_validation_entry,
    _snapshot_work_items,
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

# Coverage gate for the auto-resolve disposition: a full-sweep
# import may FIX unreported findings only in dimensions whose self-reported
# coverage meets this ratio against the packet-joined expected evidence.
# Below the gate (or with no joined expectation) the finding is quarantined.
COVERAGE_GATE_RATIO = 0.5

# Explicit payload kind that marks an entry a positive observation rather
# than a defect. The old summary-prefix heuristic ("good ...",
# "clean ...") silently dropped defect findings whose summary merely
# started with a praise word, so it is gone: only an explicit ``kind``
# (or ``observation``) field opts an entry out of defect filing.
_POSITIVE_KINDS = {"positive", "observation", "praise"}


def validate_and_build_issues(
    issues_list: list[ReviewIssuePayload],
    holistic_prompts: dict[str, Any],
    lang_name: str,
    *,
    project_root: Path | str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate raw holistic issues and build state-ready issue dicts.

    Returns (review_issues, skipped, dismissed_concerns).
    Duplicate-identifier warnings ride in ``skipped`` entries carrying a
    ``"warning"`` key instead of ``"missing"``; callers split them out —
    they warn, they never refuse the import.
    """
    review_issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    dismissed_concerns: list[dict[str, Any]] = []
    _identifier_dimensions: dict[str, set[str]] = {}
    allowed_dimensions = _allowed_dimension_names(holistic_prompts)

    for idx, raw_issue in enumerate(issues_list):
        issue, issue_errors = validate_review_issue_payload(
            raw_issue,
            label=f"issues[{idx}]",
            allowed_dimensions=allowed_dimensions,
            allow_dismissed=True,
            project_root=project_root,
        )
        # The same identifier filed under two dimensions in one
        # import (a sweep batch plus its per-dimension batch) is almost
        # always the same defect charged twice. The import
        # keeps both — cross-dimension dedup in ``review --merge`` is the
        # deliberate owner — but the double-charge is never silent.
        _record_identifier_dimension(
            raw_issue, _identifier_dimensions, normalize_dimension_name
        )
        if issue_errors:
            skipped.append(
                _skipped_validation_entry(idx, issue_errors, raw_issue)
            )
            continue
        if issue is None:
            raise ValueError(
                "review issue payload missing after validation succeeded"
            )

        if issue.get("concern_verdict") == "dismissed":
            _record_dismissed_concern(issue, dismissed_concerns)
            continue

        summary_text = str(issue.get("summary", ""))
        # Only an explicit ``kind`` opts an entry out of defect
        # filing. A defect summary that merely starts with a praise word
        # ("Clean code violation ...") is a defect and imports.
        kind_text = str(issue.get("kind", "")).strip().lower()
        if kind_text in _POSITIVE_KINDS:
            skipped.append(_skipped_positive_entry(idx, issue))
            continue

        review_issues.append(
            _build_imported_holistic_issue(
                issue,
                summary_text=summary_text,
                lang_name=lang_name,
                make_issue_fn=make_issue,
                normalize_confidence=normalize_review_confidence,
                tier_for=review_tier,
            )
        )

    # Warnings ride in ``skipped``'s list only where the caller
    # already renders them; the import outcome additionally
    # surfaces them via diff["warnings"] (see holistic.py). They
    # must NOT count as skipped issues or they would refuse the
    # import under ``_raise_on_partial_skip``.
    skipped.extend(_duplicate_identifier_warnings(_identifier_dimensions))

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
            imported_dimensions.update(
                _normalized_dimension_keys(
                    scope_dims, valid_dimensions, normalize_dimension_name
                )
            )

    imported_dimensions.update(
        _normalized_dimension_keys(
            _payload_issue_dimensions(issues_list),
            valid_dimensions,
            normalize_dimension_name,
        )
    )
    imported_dimensions.update(
        _normalized_dimension_keys(
            _review_issue_dimensions(review_issues),
            valid_dimensions,
            normalize_dimension_name,
        )
    )
    imported_dimensions.update(
        _normalized_dimension_keys(
            (assessments or {}), valid_dimensions, normalize_dimension_name
        )
    )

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
    work_items = _restore_work_items(state)
    if work_items is None:
        return

    # Legacy rows recorded the merge link only in the primary's
    # ``detail.merged_from``; mirror the upsert index (first claimant).
    legacy_primary_by_duplicate = _legacy_primary_by_duplicate(work_items)

    # Decide against a snapshot taken before any reopening: reopening
    # pops the attestation connecting the stand-in to its group, so
    # later siblings decided against live state could no longer reach
    # it once a refreshed primary's member list is gone too. The
    # snapshot keeps those edges; its status advances as each
    # stand-in reopens, while live rows keep the attestation pop.
    representative_state = _snapshot_work_items(work_items)
    # The snapshot only advances status on reopens, so one adjacency
    # serves the whole pass.
    adjacency = merge_group_adjacency(
        representative_state, legacy_primary_by_duplicate.get
    )

    for duplicate_id in sorted(new_ids):
        duplicate = work_items.get(duplicate_id)
        if not _is_reopenable_merged_duplicate(duplicate):
            continue
        if merge_group_representative(
            duplicate_id,
            representative_state,
            legacy_primary_of=legacy_primary_by_duplicate.get,
            adjacency=adjacency,
        ):
            continue
        _reopen_merged_duplicate(
            duplicate,
            representative_state.get(duplicate_id),
            diff,
            now=utc_now,
        )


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

    An unreported finding is **quarantined** by default. It is
    only stamped ``fixed`` when the operator opted in with
    ``--resolve-missing``, or when the payload declares a full sweep *and*
    the dimension's joined coverage meets :data:`COVERAGE_GATE_RATIO`.
    ``full_sweep_included`` was previously plumbed but never consulted —
    that was the defect; it is now a load-bearing gate input. Both outcome
    lists land in ``diff`` (``resolved_details`` /
    ``quarantined_details`` + ``quarantine_by_dimension``).
    """
    preserved_ids = _preserved_issue_ids(preserve_open_issue_ids)
    scope_dimensions = _normalized_scope_dimensions(
        imported_dimensions, normalize_dimension_name
    )
    if not scope_dimensions:
        return

    ratios = _dimension_coverage_ratios(dimension_coverage, expected_evidence)

    # Merge-group exception (pre-existing contract): an
    # omitted merge primary whose duplicates ARE reported in this import
    # has an explicit representative, so it fixes (not quarantines) and
    # the restore pass reopens one duplicate as stand-in. Quarantining
    # the primary instead would strand the group with no closed member.
    # Rows may live under the legacy ``issues`` key (migrated to
    # ``work_items`` by the resolution passes below, after this scan),
    # so resolve through the same accessor those passes use.
    reported_primary_ids = _reported_primary_ids(state, new_ids)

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
        if str(issue.get("id", "")) in reported_primary_ids:
            return True
        if resolve_missing:
            return True
        if full_sweep_included is not True:
            return False
        ratio = ratios.get(_dimension_of(issue))
        return ratio is not None and ratio >= COVERAGE_GATE_RATIO

    def _should_resolve_fixed(issue: Issue) -> bool:
        return _should_dispose(issue) and _fixable(issue)

    # Two passes over distinct predicates: quarantinable-first would
    # consume the rows the fix pass needs, and vice versa. The sets are
    # disjoint by construction (fixable implies should-dispose), so run
    # the fix pass first, then quarantine whatever remains open.
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest holistic re-import",
        should_resolve=_should_resolve_fixed,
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
