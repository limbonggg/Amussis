"""Shared enrich/sense-check quality evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from .enrich_checks import (
    steps_missing_issue_refs,
    steps_referencing_skipped_issues,
    steps_with_bad_paths,
    steps_with_vague_detail,
    steps_without_effort,
    underspecified_steps,
)
from amussis.base.coercions import coerce_mapping

Severity = Literal["failure", "warning"]


@dataclass(frozen=True)
class EnrichQualityIssue:
    """Structured enrich-quality issue with severity and source rows."""

    code: str
    total: int
    rows: list[tuple]
    message: str
    severity: Severity


@dataclass(frozen=True)
class EnrichQualityReport:
    """Structured enrich-quality result for stage flows, confirmations, and runners."""

    failures: list[EnrichQualityIssue]
    warnings: list[EnrichQualityIssue]

    def failure(self, code: str) -> EnrichQualityIssue | None:
        for issue in self.failures:
            if issue.code == code:
                return issue
        return None

    def warning(self, code: str) -> EnrichQualityIssue | None:
        for issue in self.warnings:
            if issue.code == code:
                return issue
        return None


def _append_issue(
    issues: list[EnrichQualityIssue],
    *,
    code: str,
    total: int,
    rows: list[tuple],
    message: str,
    severity: Severity,
) -> None:
    if total <= 0:
        return
    issues.append(
        EnrichQualityIssue(
            code=code,
            total=total,
            rows=rows,
            message=message,
            severity=severity,
        )
    )


def _active_cluster_names(plan: PlanModel, triage_issue_ids: set[str]) -> set[str]:
    """Return cluster names that overlap with the current triage cycle's issue IDs."""
    return {
        name
        for name, cluster in coerce_mapping(plan["clusters"]).items()
        if set(cluster_issue_ids(cluster)) & triage_issue_ids
    }


def _scoped_plan(plan: PlanModel, triage_issue_ids: set[str] | None) -> PlanModel:
    """Narrow plan to only clusters relevant to the current triage cycle.

    ``None`` means no triage scoping is needed. An empty set is an explicitly
    frozen empty scope and therefore excludes historical clusters.
    """
    if triage_issue_ids is None:
        return plan
    if not triage_issue_ids:
        return cast(
            PlanModel,
            {
                **plan,
                "clusters": {
                    name: cluster
                    for name, cluster in coerce_mapping(plan["clusters"]).items()
                    if cluster.get("execution_status") == "active"
                },
            },
        )
    active = _active_cluster_names(plan, triage_issue_ids)
    return cast(
        PlanModel,
        {
            **plan,
            "clusters": {
                name: cluster
                for name, cluster in coerce_mapping(plan["clusters"]).items()
                if name in active
            },
        },
    )


def _resolve_triage_issue_ids(
    plan: PlanModel, triage_issue_ids: set[str] | None
) -> set[str] | None:
    if triage_issue_ids is not None:
        return triage_issue_ids
    raw_scope = (coerce_mapping(plan.get("epic_triage_meta"))).get(
        "active_triage_issue_ids"
    )
    if isinstance(raw_scope, list) and all(
        isinstance(issue_id, str) and issue_id.strip() for issue_id in raw_scope
    ):
        return set(raw_scope)
    return None


def _append_underspecified_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    sense_suffix: str,
) -> None:
    underspec = underspecified_steps(plan)
    total = sum(n for _, n, _ in underspec)
    _append_issue(
        sink["failure"],
        code="underspecified",
        total=total,
        rows=underspec,
        message=f"{total} step(s) still lack detail or issue_refs{sense_suffix}.",
        severity="failure",
    )


def _append_bad_paths_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    repo_root: Path,
    phase_label: str,
    sense_suffix: str,
    severity: Severity,
) -> None:
    bad_paths = steps_with_bad_paths(plan, repo_root)
    total_bad_paths = sum(len(paths) for _, _, paths in bad_paths)
    message = (
        f"{total_bad_paths} file path(s) don't exist on disk{sense_suffix}."
        if phase_label == "sense-check"
        else f"{total_bad_paths} file path(s) in step details don't exist on disk."
    )
    _append_issue(
        sink[severity],
        code="bad_paths",
        total=total_bad_paths,
        rows=bad_paths,
        message=message,
        severity=severity,
    )


def _append_missing_effort_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    phase_label: str,
    sense_suffix: str,
    severity: Severity,
) -> None:
    missing_effort = steps_without_effort(plan)
    total_missing_effort = sum(n for _, n, _ in missing_effort)
    message = (
        f"{total_missing_effort} step(s) have no effort tag{sense_suffix}."
        if phase_label == "sense-check"
        else f"{total_missing_effort} step(s) have no effort tag (trivial/small/medium/large)."
    )
    _append_issue(
        sink[severity],
        code="missing_effort",
        total=total_missing_effort,
        rows=missing_effort,
        message=message,
        severity=severity,
    )


def _append_missing_issue_refs_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    phase_label: str,
    sense_suffix: str,
) -> None:
    missing_refs = steps_missing_issue_refs(plan)
    total_missing_refs = sum(n for _, n, _ in missing_refs)
    message = (
        f"{total_missing_refs} step(s) have no issue_refs{sense_suffix}."
        if phase_label == "sense-check"
        else f"{total_missing_refs} step(s) have no issue_refs for traceability."
    )
    _append_issue(
        sink["failure"],
        code="missing_issue_refs",
        total=total_missing_refs,
        rows=missing_refs,
        message=message,
        severity="failure",
    )


def _append_vague_detail_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    repo_root: Path,
    phase_label: str,
    sense_suffix: str,
) -> None:
    vague_detail = steps_with_vague_detail(plan, repo_root)
    message = (
        f"{len(vague_detail)} step(s) have vague detail{sense_suffix}."
        if phase_label == "sense-check"
        else (
            f"{len(vague_detail)} step(s) have vague detail (no file paths). "
            "Executor-ready means: file path + specific instruction."
        )
    )
    _append_issue(
        sink["failure"],
        code="vague_detail",
        total=len(vague_detail),
        rows=vague_detail,
        message=message,
        severity="failure",
    )


def _append_stale_issue_refs_issue(
    sink: dict[str, list[EnrichQualityIssue]],
    plan: PlanModel,
    sense_suffix: str,
    severity: Severity,
) -> None:
    stale_refs = steps_referencing_skipped_issues(cast(dict[str, Any], plan))
    total_stale_refs = sum(len(refs) for _, _, refs in stale_refs)
    _append_issue(
        sink[severity],
        code="stale_issue_refs",
        total=total_stale_refs,
        rows=stale_refs,
        message=(
            f"{total_stale_refs} step issue_ref(s) point to skipped/wontfixed issues"
            f"{sense_suffix}. Remove stale refs."
        ),
        severity=severity,
    )


def evaluate_enrich_quality(
    plan: PlanModel,
    repo_root: Path,
    *,
    phase_label: str,
    bad_paths_severity: Severity,
    missing_effort_severity: Severity,
    include_missing_issue_refs: bool,
    include_vague_detail: bool,
    stale_issue_refs_severity: Severity | None,
    triage_issue_ids: set[str] | None = None,
) -> EnrichQualityReport:
    """Evaluate executor-readiness checks for enrich-level stage data."""
    triage_issue_ids = _resolve_triage_issue_ids(plan, triage_issue_ids)
    plan = _scoped_plan(plan, triage_issue_ids)

    failures: list[EnrichQualityIssue] = []
    warnings: list[EnrichQualityIssue] = []
    sink: dict[str, list[EnrichQualityIssue]] = {
        "failure": failures,
        "warning": warnings,
    }
    sense_suffix = f" after {phase_label}" if phase_label == "sense-check" else ""

    _append_underspecified_issue(sink, plan, sense_suffix)
    _append_bad_paths_issue(
        sink,
        plan,
        repo_root,
        phase_label,
        sense_suffix,
        bad_paths_severity,
    )
    _append_missing_effort_issue(
        sink,
        plan,
        phase_label,
        sense_suffix,
        missing_effort_severity,
    )
    if include_missing_issue_refs:
        _append_missing_issue_refs_issue(sink, plan, phase_label, sense_suffix)
    if include_vague_detail:
        _append_vague_detail_issue(sink, plan, repo_root, phase_label, sense_suffix)
    if stale_issue_refs_severity is not None:
        _append_stale_issue_refs_issue(
            sink,
            plan,
            sense_suffix,
            stale_issue_refs_severity,
        )

    return EnrichQualityReport(failures=failures, warnings=warnings)


__all__ = ["EnrichQualityIssue", "EnrichQualityReport", "evaluate_enrich_quality"]
