"""Issue validation and stale-resolution helpers for holistic review imports."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.exception_sets import UsageError
from amussis.engine.contracts.issues import make_issue
from amussis.engine.state_api import Issue, StateModel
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
from amussis.intelligence.review.importing.holistic_merge_restore import (
    _restore_reported_merged_duplicates,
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


def require_resolve_missing_attestation(
    resolve_missing: bool,
    attestation: str | None,
) -> str | None:
    """Return the stripped operator attestation; refuse an empty one.

    ``--resolve-missing`` is an operator claim about an omission, never
    evidence from a scan. Without the operator's non-empty statement the
    import must refuse before mutating state instead of stamping an
    unattributed fix.
    """
    if not resolve_missing:
        return None
    text = attestation.strip() if isinstance(attestation, str) else ""
    if not text:
        raise UsageError("--resolve-missing requires a non-empty --attest")
    return text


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
    Duplicate-identifier warnings ride in ``skipped`` entries carrying a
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
        # The same identifier filed under two dimensions in one
        # import (a sweep batch plus its per-dimension batch) is almost
        # always the same defect charged twice. The import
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
        # Only an explicit ``kind`` opts an entry out of defect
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
                        "one primary dimension"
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
    resolve_missing_attest: str | None = None,
    dimension_coverage: object = None,
    expected_evidence: object = None,
) -> None:
    """Dispose of stale holistic issues not present in the latest import.

    An unreported finding is **quarantined** by default. It is only stamped
    ``fixed`` when one of three distinct unverified paths applies:

    * the operator opted in with ``--resolve-missing`` and supplied a
      non-empty ``--attest`` statement: provenance is
      ``operator_resolve_missing`` (with the attestation text, timestamp, and
      ``scan_verified: false``), the counter is ``diff["operator_resolved"]``,
      and the note states the operator confirmed the omission;
    * the payload declares a full sweep *and* the dimension's joined coverage
      meets :data:`COVERAGE_GATE_RATIO`: automatic unverified
      ``agent_import`` provenance counted in ``diff["auto_resolved"]``; or
    * an omitted merge-group primary has a duplicate reported in this import.

    ``full_sweep_included`` was previously plumbed but never consulted —
    that was the defect; it is now a load-bearing gate input. Fixed outcome
    lists land in ``diff["resolved_details"]`` with a ``via`` label, and
    quarantined ones in ``quarantined_details`` +
    ``quarantine_by_dimension``.
    """
    operator_attest = require_resolve_missing_attestation(
        resolve_missing,
        resolve_missing_attest,
    )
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

    # Merge-group exception (pre-existing contract): an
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

    def _merge_primary(issue: Issue) -> bool:
        return str(issue.get("id", "")) in _reported_primary_ids

    def _coverage_gate_fixable(issue: Issue) -> bool:
        if _merge_primary(issue) or operator_attest is not None:
            return False
        if full_sweep_included is not True:
            return False
        ratio = ratios.get(_dimension_of(issue))
        return ratio is not None and ratio >= COVERAGE_GATE_RATIO

    def _operator_fixable(issue: Issue) -> bool:
        return operator_attest is not None and not _merge_primary(issue)

    # Distinct passes preserve the original precedence (merge primary >
    # operator confirmation > coverage gate) while keeping each fixed
    # disposition's provenance and counter separate. The predicates are
    # disjoint by construction, and every fix pass runs before quarantine
    # so an operator can also confirm a previously quarantined row.
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest holistic re-import",
        should_resolve=lambda issue: _should_dispose(issue) and _merge_primary(issue),
        utc_now_fn=utc_now_fn,
        disposition="fixed",
        via="merge_group",
    )
    if operator_attest is not None:
        auto_resolve_review_issues(
            state,
            new_ids=new_ids,
            diff=diff,
            note=(
                "omitted from latest holistic re-import; operator confirmed "
                "the omission via --resolve-missing"
            ),
            should_resolve=lambda issue: _should_dispose(issue)
            and _operator_fixable(issue),
            utc_now_fn=utc_now_fn,
            disposition="fixed",
            attestation_kind="operator_resolve_missing",
            attestation_text=operator_attest,
            outcome_key="operator_resolved",
            via="operator_resolve_missing",
        )
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest holistic re-import",
        should_resolve=lambda issue: _should_dispose(issue)
        and _coverage_gate_fixable(issue),
        utc_now_fn=utc_now_fn,
        disposition="fixed",
        via="coverage_gate",
    )
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note=(
            "not reported in latest holistic re-import; quarantined "
            "pending operator confirmation (reopen or confirm via "
            "--resolve-missing --attest)"
        ),
        should_resolve=_should_dispose,
        utc_now_fn=utc_now_fn,
        disposition="quarantined",
    )
    _restore_reported_merged_duplicates(state, new_ids, diff)


__all__ = [
    "auto_resolve_stale_holistic",
    "collect_imported_dimensions",
    "require_resolve_missing_attestation",
    "validate_and_build_issues",
]
