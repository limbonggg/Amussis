"""Per-file review issue import workflow."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import safe_display
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import MergeScanOptions, merge_scan, potential_value
from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang
from amussis.intelligence.review.importing.assessments import store_assessments
from amussis.intelligence.review.importing.cache import (
    refresh_review_file_cache,
    resolve_import_project_root,
)
from amussis.intelligence.review.importing.contracts_types import (
    ReviewImportPayload,
    ReviewIssuePayload,
)
from amussis.intelligence.review.importing.coverage import _contained_file_identity
from amussis.intelligence.review.importing.payload import (
    ReviewImportEnvelope,
    normalize_review_confidence,
    parse_review_import_payload,
    review_tier,
)
if TYPE_CHECKING:
    from amussis.state_io import ScanDiff

from amussis.intelligence.review.importing.resolution import (
    auto_resolve_review_issues,
)
from amussis.intelligence.review.importing.state_helpers import (
    ensure_lang_potentials,
)
from amussis.intelligence.review.selection import hash_file
from amussis.base.coercions import coerce_mapping


def parse_per_file_import_payload(
    data: ReviewImportPayload | dict[str, Any],
) -> tuple[list[ReviewIssuePayload], dict[str, Any] | None]:
    """Parse strict per-file import payload object."""
    payload = parse_review_import_payload(data, mode_name="Per-file")
    return payload.issues, payload.assessments


def _absolutize_review_path(file_path: str, *, project_root: Path) -> str:
    """Return a stable absolute file path for per-file review import matching."""
    candidate = Path(file_path)
    if candidate.is_absolute():
        return str(candidate.resolve())
    return str((project_root / candidate).resolve())


def _resolve_per_file_project_root(project_root: Path | str | None) -> Path:
    """Resolve import root for per-file review imports."""
    return resolve_import_project_root(project_root)


def _skipped_issue(
    index: int,
    missing: list[str],
    issue: ReviewIssuePayload,
) -> dict[str, Any]:
    return {
        "index": index,
        "missing": missing,
        "identifier": issue.get("identifier", "<none>"),
    }


def _build_imported_review_issue(
    *,
    issue: ReviewIssuePayload,
    dimension: str,
    confidence: str,
    contained_file: tuple[Path, str],
    lang_name: str,
) -> dict[str, Any]:
    content_hash = hashlib.sha256(issue["summary"].encode()).hexdigest()[:8]
    imported_file = str(contained_file[0] / contained_file[1])
    imported: dict[str, Any] = dict(
        make_issue(
            detector="review",
            file=imported_file,
            name=f"{dimension}::{issue['identifier']}",
            tier=review_tier(confidence, holistic=False),
            confidence=confidence,
            summary=issue["summary"],
            detail={
                "dimension": dimension,
                "evidence": issue.get("evidence", []),
                "suggestion": issue.get("suggestion", ""),
                "reasoning": issue.get("reasoning", ""),
                "evidence_lines": issue.get("evidence_lines", []),
                "content_hash": content_hash,
            },
        )
    )
    imported["lang"] = lang_name
    return imported


def _process_review_issue(
    index: int,
    issue: ReviewIssuePayload,
    *,
    required_fields: tuple[str, ...],
    per_file_prompts: dict[str, dict[str, object]],
    resolved_project_root: Path,
    lang_name: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    missing = [key for key in required_fields if key not in issue]
    if missing:
        return None, _skipped_issue(index, missing, issue)

    confidence = normalize_review_confidence(issue.get("confidence", "low"))

    dimension = issue["dimension"]
    if dimension not in per_file_prompts:
        return None, _skipped_issue(
            index,
            [f"invalid dimension: {safe_display(dimension)}"],
            issue,
        )

    contained_file = _contained_file_identity(
        str(issue["file"]), project_root=resolved_project_root
    )
    if contained_file is None:
        return None, _skipped_issue(
            index,
            [
                "file outside project root: "
                f"{safe_display(str(issue.get('file', '')))}"
            ],
            issue,
        )

    return (
        _build_imported_review_issue(
            issue=issue,
            dimension=dimension,
            confidence=confidence,
            contained_file=contained_file,
            lang_name=lang_name,
        ),
        None,
    )


def _collect_review_issues(
    issues_list: list[ReviewIssuePayload],
    *,
    per_file_prompts: dict[str, dict[str, object]],
    resolved_project_root: Path,
    lang_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    required_fields = ("file", "dimension", "identifier", "summary", "confidence")
    review_issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for idx, issue in enumerate(issues_list):
        imported, skipped_entry = _process_review_issue(
            idx,
            issue,
            required_fields=required_fields,
            per_file_prompts=per_file_prompts,
            resolved_project_root=resolved_project_root,
            lang_name=lang_name,
        )
        if imported is not None:
            review_issues.append(imported)
        if skipped_entry is not None:
            skipped.append(skipped_entry)
    return review_issues, skipped


def _review_file_sets(
    review_issues: list[dict[str, Any]],
    reviewed_files: list[str],
    *,
    resolved_project_root: Path,
) -> tuple[set[str], set[str]]:
    valid_reviewed_files = {issue["file"] for issue in review_issues}
    reviewed_files_rel = {
        str(file_path).strip()
        for file_path in reviewed_files
        if isinstance(file_path, str) and file_path.strip()
    }
    reviewed_files_abs = {
        _absolutize_review_path(file_path, project_root=resolved_project_root)
        for file_path in reviewed_files_rel
    }
    review_potential_files = valid_reviewed_files | {
        *reviewed_files_rel,
        *reviewed_files_abs,
    }
    return valid_reviewed_files, review_potential_files


def _merge_review_import(
    state: StateModel,
    review_issues: list[dict[str, Any]],
    *,
    lang_name: str,
    review_potential_count: int,
    ignore: list[str] | None,
    ignore_metadata: dict[str, Any] | None,
) -> ScanDiff:
    potentials = ensure_lang_potentials(state, lang_name)
    potentials["review"] = review_potential_count
    return merge_scan(
        state,
        review_issues,
        options=MergeScanOptions(
            lang=lang_name,
            scan_path=scan_path_of(state, lang_name),
            project_root=str(get_project_root()),
            import_merge=True,
            ignore=ignore,
            ignore_metadata=ignore_metadata,
            potentials={"review": potential_value(potentials.get("review"))},
            merge_potentials=True,
            record_scan=False,
        ),
    )


def _should_resolve_absent_review(
    issue: Issue,
    reimported_files: set[str],
) -> bool:
    return (
        issue.get("detector") == "review"
        and not coerce_mapping(issue.get("detail")).get("holistic")
        and issue.get("file", "") in reimported_files
    )


def _auto_resolve_absent_reviews(
    state: StateModel,
    review_issues: list[dict[str, Any]],
    diff: ScanDiff,
    reimported_files: set[str],
    utc_now_fn: Callable[[], str],
) -> None:
    new_ids = {issue["id"] for issue in review_issues}
    auto_resolve_review_issues(
        state,
        new_ids=new_ids,
        diff=diff,
        note="not reported in latest per-file re-import",
        should_resolve=lambda issue: _should_resolve_absent_review(
            issue, reimported_files
        ),
        utc_now_fn=utc_now_fn,
    )


def _store_per_file_assessments(
    state: StateModel,
    assessments: dict[str, Any],
    utc_now_fn: Callable[[], str],
) -> None:
    store_assessments(
        state,
        assessments,
        source="per_file",
        utc_now_fn=utc_now_fn,
    )


def _finalize_per_file_import(
    *,
    state: StateModel,
    issues_list: list[ReviewIssuePayload],
    diff: ScanDiff,
    skipped: list[dict[str, Any]],
    reviewed_files: list[str],
    resolved_project_root: Path,
    utc_now_fn: Callable[[], str],
) -> ScanDiff:
    if skipped:
        diff["skipped"] = len(skipped)
        diff["skipped_details"] = skipped
    update_review_cache(
        state,
        issues_list,
        reviewed_files=reviewed_files,
        project_root=resolved_project_root,
        utc_now_fn=utc_now_fn,
    )
    return diff


def import_review_issues(
    issues_data: ReviewImportPayload,
    state: StateModel,
    lang_name: str,
    *,
    project_root: Path | str | None = None,
    ignore: list[str] | None = None,
    ignore_metadata: dict[str, Any] | None = None,
    utc_now_fn=utc_now,
) -> ScanDiff:
    """Import agent-produced per-file review issues into state."""
    payload: ReviewImportEnvelope = parse_review_import_payload(
        issues_data, mode_name="Per-file"
    )
    issues_list = payload.issues
    assessments = payload.assessments
    reviewed_files = payload.reviewed_files
    resolved_project_root = _resolve_per_file_project_root(project_root)
    if assessments:
        _store_per_file_assessments(state, assessments, utc_now_fn)

    _, per_file_prompts, _ = load_dimensions_for_lang(lang_name)
    review_issues, skipped = _collect_review_issues(
        issues_list,
        per_file_prompts=per_file_prompts,
        resolved_project_root=resolved_project_root,
        lang_name=lang_name,
    )

    valid_reviewed_files, review_potential_files = _review_file_sets(
        review_issues,
        reviewed_files,
        resolved_project_root=resolved_project_root,
    )
    diff = _merge_review_import(
        state,
        review_issues,
        lang_name=lang_name,
        review_potential_count=len(review_potential_files),
        ignore=ignore,
        ignore_metadata=ignore_metadata,
    )

    _auto_resolve_absent_reviews(
        state,
        review_issues,
        diff,
        valid_reviewed_files,
        utc_now_fn,
    )
    return _finalize_per_file_import(
        state=state,
        issues_list=issues_list,
        diff=diff,
        skipped=skipped,
        reviewed_files=reviewed_files,
        resolved_project_root=resolved_project_root,
        utc_now_fn=utc_now_fn,
    )


def update_review_cache(
    state: StateModel,
    issues_data: list[ReviewIssuePayload],
    *,
    reviewed_files: list[str] | None = None,
    project_root: Path | str | None = None,
    utc_now_fn=utc_now,
) -> None:
    """Update per-file review cache with timestamps and content hashes."""
    issues_by_file: dict[str, int] = {}
    for issue in issues_data:
        file_path = issue.get("file")
        if not isinstance(file_path, str):
            continue
        issues_by_file[file_path] = issues_by_file.get(file_path, 0) + 1

    refresh_review_file_cache(
        state,
        reviewed_files=reviewed_files,
        issues_by_file=issues_by_file,
        project_root=project_root,
        hash_file_fn=hash_file,
        utc_now_fn=utc_now_fn,
    )
