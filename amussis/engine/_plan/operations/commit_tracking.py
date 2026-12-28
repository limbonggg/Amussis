"""Pure operations for commit tracking within the living plan."""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_percent, coerce_sequence
from amussis.engine.contracts.plan_types import (
    CommitRecord,
    PlanModel,
)
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


def add_uncommitted_issues(plan: PlanModel, issue_ids: list[str]) -> int:
    """Add issue IDs to the uncommitted list (deduplicates).  Returns count added."""
    uncommitted: list[str] = plan.setdefault("uncommitted_issues", [])
    existing = set(uncommitted)
    added = 0
    for fid in issue_ids:
        if fid not in existing:
            uncommitted.append(fid)
            existing.add(fid)
            added += 1
    return added


def purge_uncommitted_ids(plan: PlanModel, issue_ids: list[str]) -> int:
    """Remove issue IDs from the uncommitted list.  Returns count removed."""
    to_remove = set(issue_ids)
    uncommitted: list[str] = coerce_sequence(plan.get("uncommitted_issues"))
    original = len(uncommitted)
    plan["uncommitted_issues"] = [fid for fid in uncommitted if fid not in to_remove]
    return original - len(plan.get("uncommitted_issues"))


def get_uncommitted_issues(plan: PlanModel) -> list[str]:
    """Return the current uncommitted issue IDs."""
    return list(coerce_sequence(plan.get("uncommitted_issues")))


def record_commit(
    plan: PlanModel,
    sha: str,
    *,
    branch: str | None = None,
    issue_ids: list[str] | None = None,
    note: str | None = None,
    cluster_name: str | None = None,
) -> CommitRecord:
    """Move uncommitted issues into a new CommitRecord.

    If *issue_ids* is None, all uncommitted issues are recorded.
    """
    branch_value = None if branch is None else str(branch)
    note_value = None if note is None else str(note)
    cluster_value = None if cluster_name is None else str(cluster_name)
    uncommitted = coerce_sequence(plan.get("uncommitted_issues"))
    if issue_ids is None:
        ids_to_record = list(uncommitted)
    else:
        ids_to_record = list(issue_ids)

    record: CommitRecord = {
        "sha": sha,
        "branch": branch_value,
        "issue_ids": ids_to_record,
        "recorded_at": utc_now(),
        "note": note_value,
    }
    record["cluster_name"] = cluster_value

    commit_log: list[CommitRecord] = plan.setdefault("commit_log", [])
    commit_log.append(record)

    recorded_set = set(ids_to_record)
    plan["uncommitted_issues"] = [fid for fid in uncommitted if fid not in recorded_set]

    return record


def find_commit_for_issue(plan: PlanModel, issue_id: str) -> CommitRecord | None:
    """Find the CommitRecord that contains a given issue ID."""
    for record in coerce_sequence(plan.get("commit_log")):
        if not isinstance(record, dict):
            continue
        if issue_id in coerce_sequence(record.get("issue_ids")):
            return cast(CommitRecord, record)
    return None


def commit_tracking_summary(plan: PlanModel) -> dict[str, int]:
    """Return summary counts: uncommitted, committed, total."""
    uncommitted = len(coerce_sequence(plan.get("uncommitted_issues")))
    committed = sum(
        len(coerce_sequence(r.get("issue_ids")))
        for r in coerce_sequence(plan.get("commit_log"))
        if isinstance(r, dict)
    )
    return {
        "uncommitted": uncommitted,
        "committed": committed,
        "total": uncommitted + committed,
    }


def _issue_summary(state: StateModel, issue_id: str) -> str:
    """Extract a short summary for a issue ID from state."""
    issue: Mapping[str, Any] = (
        work_items_of(state) or coerce_mapping(state.get("issues"))
    ).get(issue_id, {})
    summary = issue.get("summary", "")
    if summary:
        return summary[:80]
    return issue_id


def _current_strict_score(current_dim: dict[str, Any]) -> float | None:
    try:
        from amussis.engine._scoring.results.core import compute_health_score

        return compute_health_score(current_dim, score_key="strict")
    except (ImportError, TypeError, ValueError, KeyError):
        return None


def _scope_qualification(start: Mapping[str, Any]) -> str | None:
    # Seeding stamps partial-scope baselines; the PR body must not present a
    # scoped start as a full-project baseline. Engine-local read of the same
    # stamped keys (this layer cannot import the app display helper).
    qualification = start.get("scope_qualification")
    if isinstance(qualification, str) and qualification.strip():
        return qualification.strip()
    if start.get("partial_scope") is True:
        return "measured on incomplete potentials"
    return None


def _score_delta_line(plan: PlanModel, state: StateModel) -> str:
    """Build a score delta summary line from plan_start_scores to current."""
    start = coerce_mapping(plan.get("plan_start_scores"))
    current_dim = coerce_mapping(state.get("dimension_scores"))
    if not start or not current_dim:
        return ""

    start_strict = coerce_percent(start.get("strict"))
    if start_strict is None:
        return ""

    current_strict = _current_strict_score(current_dim)
    if current_strict is None:
        return ""

    delta = current_strict - start_strict
    sign = "+" if delta >= 0 else ""
    qualification = _scope_qualification(start)
    suffix = (
        f" (plan-start baseline partial scope: {qualification})"
        if qualification
        else ""
    )
    return f"Score: {start_strict:.1f} → {current_strict:.1f} strict ({sign}{delta:.1f}){suffix}"


def _issue_lines(state: StateModel, issue_ids: list[str]) -> list[str]:
    lines: list[str] = []
    for fid in issue_ids:
        summary = _issue_summary(state, fid)
        if summary and summary != fid:
            lines.append(f"- `{fid}` — {summary}")
        else:
            lines.append(f"- `{fid}`")
    return lines


def _commit_record_lines(
    state: StateModel, record: Mapping[str, Any]
) -> tuple[list[str], int]:
    sha = str(record.get("sha") or "?")[:7]
    note = record.get("note") or ""
    issue_ids = coerce_sequence(record.get("issue_ids"))
    header = f"**{sha}**"
    if note:
        header += f" — {note}"
    return [header, *_issue_lines(state, issue_ids), ""], len(issue_ids)


def _summary_sentence(total_issues: int, commit_count: int) -> str:
    issue_word = "issue" if total_issues == 1 else "issues"
    commit_word = "commit" if commit_count == 1 else "commits"
    return f"{total_issues} {issue_word} resolved across {commit_count} {commit_word}"


def _commit_section_lines(
    plan: PlanModel, state: StateModel, commit_log: list[object]
) -> list[str]:
    lines: list[str] = ["### Commits", ""]
    total_issues = 0
    for record in commit_log:
        if not isinstance(record, dict):
            continue
        record_lines, issue_count = _commit_record_lines(state, record)
        lines.extend(record_lines)
        total_issues += issue_count
    lines.append("### Summary")
    lines.append(_summary_sentence(total_issues, len(commit_log)))
    score_line = _score_delta_line(plan, state)
    if score_line:
        lines.append(score_line)
    return lines


def generate_pr_body(plan: PlanModel, state: StateModel) -> str:
    """Generate the PR description markdown from commit_log."""
    lines: list[str] = ["## Code Health Improvements", ""]

    commit_log: list[object] = coerce_sequence(plan.get("commit_log"))
    if commit_log:
        lines.extend(_commit_section_lines(plan, state, commit_log))
    else:
        lines.append("*No commits recorded yet.*")

    return "\n".join(lines)


def _collect_fid_scopes(uncommitted: list[str]) -> tuple[set[str], set[str]]:
    detectors: set[str] = set()
    dirs: set[str] = set()
    for fid in uncommitted:
        parts = fid.split("::")
        detectors.add(parts[0])
        if len(parts) >= 2:
            file_part = parts[1]
            slash_idx = file_part.rfind("/")
            if slash_idx > 0:
                dirs.add(file_part[: slash_idx + 1])
    return detectors, dirs


def _scope_summary(detectors: set[str], dirs: set[str]) -> str:
    summary_parts: list[str] = []
    if len(detectors) == 1:
        summary_parts.append(f"{next(iter(detectors))}")
    else:
        summary_parts.append(
            f"{len(detectors)} detector{'s' if len(detectors) != 1 else ''}"
        )
    if len(dirs) == 1:
        summary_parts.append(f"in {next(iter(dirs))}")
    return " ".join(summary_parts)


def suggest_commit_message(
    plan: PlanModel,
    template: str,
) -> str:
    """Generate a suggested commit message from uncommitted issues."""
    uncommitted = coerce_sequence(plan.get("uncommitted_issues"))
    if not uncommitted:
        return ""

    detectors, dirs = _collect_fid_scopes(uncommitted)
    return template.format(
        status="autofix",
        count=len(uncommitted),
        summary=_scope_summary(detectors, dirs),
    )


def filter_issue_ids_by_pattern(issue_ids: list[str], patterns: list[str]) -> list[str]:
    """Filter issue IDs by glob patterns (used for --only)."""
    result: list[str] = []
    for fid in issue_ids:
        for pattern in patterns:
            if fnmatch.fnmatch(fid, pattern):
                result.append(fid)
                break
    return result


__all__ = [
    "add_uncommitted_issues",
    "commit_tracking_summary",
    "filter_issue_ids_by_pattern",
    "find_commit_for_issue",
    "generate_pr_body",
    "get_uncommitted_issues",
    "purge_uncommitted_ids",
    "record_commit",
    "suggest_commit_message",
]
