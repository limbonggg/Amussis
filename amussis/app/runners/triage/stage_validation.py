"""Post-subagent validation and auto-attestation for triage runners."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.output.terminal import safe_display
from amussis.engine.plan_triage import TriageInput
from amussis.app.commands.plan.triage.diagnostics import Diagnostic

from amussis.app.commands.plan.triage.completion_flow import count_log_activity_since
from amussis.engine._plan.triage.observe_batches import observe_dimension_breakdown
from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine._plan.triage.review_coverage import (
    open_review_ids_from_state,
    triage_open_review_ids_from_state,
)
from amussis.engine._plan.triage.stages.evidence_parsing import (
    parse_observe_evidence,
    parse_value_check_decision_ledger,
    validate_observe_evidence,
    validate_reflect_skip_evidence,
    validate_report_has_file_paths,
    validate_report_references_clusters,
)
from amussis.engine._plan.triage.stages.helpers import (
    active_triage_issue_scope,
    scoped_manual_clusters_with_issues,
    unclustered_review_issues,
    unenriched_clusters,
    value_check_targets,
)
from amussis.app.commands.plan.triage.validation.completion_policy import evaluate_completion_readiness
from amussis.engine._plan.triage.validation.enrich_checks import (
    _cluster_file_overlaps,
    _clusters_with_directory_scatter,
    _clusters_with_high_step_ratio,
)
from amussis.engine._plan.triage.validation.enrich_quality import evaluate_enrich_quality


@dataclass(frozen=True)
class EnrichQualityFailure:
    """Structured enrich-quality validation failure."""

    code: str
    message: str
    display_message: str | None = None


def run_enrich_quality_checks(
    plan: dict,
    repo_root: Path,
    *,
    phase_label: str,
    triage_issue_ids: set[str] | None = None,
) -> list[EnrichQualityFailure]:
    """Run enrich-level executor-readiness checks for a phase."""
    report = evaluate_enrich_quality(
        plan,
        repo_root,
        phase_label=phase_label,
        bad_paths_severity="failure",
        missing_effort_severity="failure",
        include_missing_issue_refs=True,
        include_vague_detail=True,
        stale_issue_refs_severity="failure",
        triage_issue_ids=triage_issue_ids,
    )
    code_map = {"underspecified": "underspecified_steps", "bad_paths": "missing_paths"}
    return [
        EnrichQualityFailure(
            code=code_map.get(issue.code, issue.code),
            message=issue.message,
            display_message=safe_display(issue.message, limit=0),
        )
        for issue in report.failures
    ]


def _validate_observe_stage(
    *,
    stages: dict,
    triage_input: TriageInput | None,
) -> tuple[bool, Diagnostic | None]:
    """Validate recorded observe-stage content."""
    if "observe" not in stages:
        return False, Diagnostic.static("Observe stage not recorded.")
    report = coerce_mapping(stages["observe"]).get("report", "")
    if len(report) < 100:
        return False, Diagnostic.from_template(
            "Observe report too short ({length} chars, need 100+).",
            length=len(report),
        )
    cited = coerce_mapping(stages["observe"]).get("cited_ids", [])
    # ``triage_stages`` is persisted plan data. The count is compared and
    # divided before this line, so a string/dict/``null`` raised ``TypeError``
    # and ``NaN``/``inf`` silently waived every check. An unreadable count is
    # "no count recorded" — the same contract as ``<= 0`` below — so the
    # threshold is skipped rather than the confirmation crashing.
    issue_count = coerce_count(coerce_mapping(stages["observe"]).get("issue_count"))
    if issue_count is None:
        issue_count = 0
    if issue_count <= 0:
        return True, None
    min_citations = min(5, max(1, issue_count // 10))
    if len(cited) < min_citations:
        return False, Diagnostic.from_template(
            "Observe report cites only {count} issue(s) (need {minimum}+). "
            "Reference specific issue hashes to prove you read them.",
            count=len(cited),
            minimum=min_citations,
        )
    review_issues = (
        getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {}))
        if triage_input
        else {}
    )
    valid_ids = set(review_issues.keys())
    evidence = parse_observe_evidence(report, valid_ids)
    ev_failures = validate_observe_evidence(evidence, issue_count)
    blocking = [failure for failure in ev_failures if failure.blocking]
    if blocking:
        return False, Diagnostic.from_pair(blocking[0].message, blocking[0].display_message)
    return True, None


def _validate_strategize_stage(plan: dict, stages: dict) -> tuple[bool, Diagnostic | None]:
    """Validate recorded strategize-stage content."""
    if "strategize" not in stages:
        return False, Diagnostic.static("Strategize stage not recorded.")
    if not coerce_mapping(stages["strategize"]).get("confirmed_at"):
        return False, Diagnostic.static("Strategize stage was not confirmed.")
    briefing = coerce_mapping(coerce_mapping(plan.get("epic_triage_meta")).get("strategist_briefing"))
    if not isinstance(briefing, dict):
        return False, Diagnostic.static("Strategist briefing not persisted.")
    if len(str(briefing.get("executive_summary", "")).strip()) < 100:
        return False, Diagnostic.static("Strategist executive_summary too short.")
    focus_dimensions = briefing.get("focus_dimensions")
    if not isinstance(focus_dimensions, list) or not focus_dimensions:
        return False, Diagnostic.static("Strategist briefing missing focus_dimensions.")
    return True, None


def _validate_reflect_stage(stages: dict) -> tuple[bool, Diagnostic | None]:
    """Validate recorded reflect-stage content."""
    if "reflect" not in stages:
        return False, Diagnostic.static("Reflect stage not recorded.")
    report = coerce_mapping(stages["reflect"]).get("report", "")
    if len(report) < 100:
        return False, Diagnostic.from_template(
            "Reflect report too short ({length} chars, need 100+).",
            length=len(report),
        )
    for field_name, label in (
        ("missing_issue_ids", "unaccounted for"),
        ("duplicate_issue_ids", "duplicates"),
    ):
        ids = coerce_mapping(stages["reflect"]).get(field_name, [])
        if ids:
            return False, Diagnostic.from_template(
                "Reflect report {label} {count} issue(s).",
                label=label,
                count=len(ids),
            )
    # Persisted plan data: ``int()`` raised ``ValueError`` on ``"abc"``/``NaN``
    # and ``OverflowError`` on ``inf`` out of the reflect confirmation.
    reflect_count = coerce_count(coerce_mapping(stages["reflect"]).get("issue_count"))
    issue_count = 0 if reflect_count is None else reflect_count
    cited = coerce_mapping(stages["reflect"]).get("cited_ids", [])
    if issue_count > 0 and len(cited) < issue_count:
        return False, Diagnostic.from_template(
            "Reflect report cites only {count}/{total} issue(s). "
            "A reflect blueprint must account for every open review issue.",
            count=len(cited),
            total=issue_count,
        )
    skip_failures = validate_reflect_skip_evidence(report)
    blocking_skips = [failure for failure in skip_failures if failure.blocking]
    if blocking_skips:
        return False, Diagnostic.from_pair(blocking_skips[0].message, blocking_skips[0].display_message)
    return True, None


def _organize_stage_warnings(plan: dict) -> list[Diagnostic]:
    """Collect advisory organize-stage warnings with raw/display pairs."""
    warnings: list[Diagnostic] = []
    overlaps = _cluster_file_overlaps(plan)
    if overlaps:
        raw_names = ", ".join(name for name, _, _ in overlaps)
        warnings.append(Diagnostic.from_template(
            "{count} cluster pair(s) share files without dependencies",
            count=len(overlaps),
            names=raw_names,
        ))
    scattered = _clusters_with_directory_scatter(plan)
    if scattered:
        names = ", ".join(name for name, _, _ in scattered)
        warnings.append(Diagnostic.from_template(
            "Theme-grouped clusters (5+ dirs): {names}",
            names=names,
        ))
    high_ratio = _clusters_with_high_step_ratio(plan)
    if high_ratio:
        names = ", ".join(name for name, _, _, _ in high_ratio)
        warnings.append(Diagnostic.from_template(
            "More steps than issues: {names}",
            names=names,
        ))
    clusters = coerce_mapping(plan.get("clusters"))
    orphaned = [
        name for name, cluster in clusters.items()
        if not cluster.get("auto") and not cluster_issue_ids(cluster) and cluster.get("action_steps")
    ]
    if orphaned:
        warnings.append(Diagnostic.from_template(
            "Orphaned clusters (steps, no issues): {names}",
            names=", ".join(orphaned),
        ))
    return warnings

def _validate_organize_stage(plan: dict, state: dict, stages: dict) -> tuple[bool, Diagnostic | None]:
    """Validate recorded organize-stage content."""
    if "organize" not in stages:
        return False, Diagnostic.static("Organize stage not recorded.")
    triage_scope = active_triage_issue_scope(plan, state)
    open_review_ids = (
        triage_open_review_ids_from_state(plan, state)
        if triage_scope is None
        else triage_scope
    )
    manual = scoped_manual_clusters_with_issues(plan, state)
    if not open_review_ids and not manual:
        report = coerce_mapping(stages["organize"]).get("report", "")
        if len(report) < 100:
            return False, Diagnostic.from_template(
                "Organize report too short ({length} chars, need 100+).",
                length=len(report),
            )
        return True, None
    if not manual:
        return False, Diagnostic.static("No manual clusters with issues exist.")
    gaps = unenriched_clusters(plan, state)
    if gaps:
        return False, Diagnostic.from_template(
            "Unenriched clusters: {names}",
            names=", ".join(name for name, _ in gaps),
        )
    unclustered = unclustered_review_issues(plan, state)
    if unclustered:
        return False, Diagnostic.from_template(
            "{count} review issue(s) not in any cluster.",
            count=len(unclustered),
        )
    report = coerce_mapping(stages["organize"]).get("report", "")
    cluster_ref_failures = validate_report_references_clusters(report, manual)
    blocking_refs = [failure for failure in cluster_ref_failures if failure.blocking]
    if blocking_refs:
        return False, Diagnostic.from_pair(blocking_refs[0].message, blocking_refs[0].display_message)
    reflect_ts = coerce_mapping(stages.get("reflect")).get("timestamp", "")
    if reflect_ts:
        activity = count_log_activity_since(plan, reflect_ts)
        cluster_ops = sum(
            activity.get(key, 0)
            for key in ("cluster_create", "cluster_add", "cluster_update", "cluster_remove")
        )
        min_ops = max(3, len(manual))
        if cluster_ops < min_ops:
            return False, Diagnostic.from_template(
                "Only {count} cluster op(s) logged since reflect (need {minimum}+). "
                "Run cluster create/add/update commands.",
                count=cluster_ops,
                minimum=min_ops,
            )
    warnings = _organize_stage_warnings(plan)
    if warnings:
        raw_message = "Advisory: " + "; ".join(diagnostic.raw for diagnostic in warnings)
        display_message = "Advisory: " + "; ".join(diagnostic.display for diagnostic in warnings)
        return True, Diagnostic(raw=raw_message, display=display_message)
    return True, None


def _validate_enrich_stage(
    plan: dict,
    state: dict,
    repo_root: Path,
    stages: dict,
) -> tuple[bool, Diagnostic | None]:
    """Validate recorded enrich-stage content."""
    if "enrich" not in stages:
        return False, Diagnostic.static("Enrich stage not recorded.")
    failures = run_enrich_quality_checks(
        plan,
        repo_root,
        phase_label="enrich",
        triage_issue_ids=active_triage_issue_scope(plan, state),
    )
    if failures:
        return False, Diagnostic.from_pair(failures[0].message, failures[0].display_message)
    return True, None


def _validate_sense_check_stage(
    plan: dict,
    state: dict,
    repo_root: Path,
    stages: dict,
    *,
    triage_input: TriageInput | None = None,
) -> tuple[bool, Diagnostic | None]:
    """Validate recorded sense-check-stage content (includes value decisions)."""
    if "sense-check" not in stages:
        return False, Diagnostic.static("Sense-check stage not recorded.")
    report = coerce_mapping(stages["sense-check"]).get("report", "")
    if len(report) < 100:
        return False, Diagnostic.from_template(
            "Sense-check report too short ({length} chars, need 100+).",
            length=len(report),
        )
    manual_clusters = scoped_manual_clusters_with_issues(plan, state)
    triage_scope = active_triage_issue_scope(plan, state)
    triage_issue_ids = triage_scope
    open_review_ids = open_review_ids_from_state(state) if triage_scope is None else triage_scope
    if not open_review_ids and not manual_clusters:
        return True, None
    failures = run_enrich_quality_checks(
        plan,
        repo_root,
        phase_label="sense-check",
        triage_issue_ids=triage_issue_ids,
    )
    if failures:
        return False, Diagnostic.from_pair(failures[0].message, failures[0].display_message)
    path_failures = validate_report_has_file_paths(report)
    blocking_pf = [failure for failure in path_failures if failure.blocking]
    if blocking_pf:
        return False, Diagnostic.from_pair(blocking_pf[0].message, blocking_pf[0].display_message)
    cluster_failures = validate_report_references_clusters(report, manual_clusters)
    blocking_cf = [failure for failure in cluster_failures if failure.blocking]
    if blocking_cf:
        return False, Diagnostic.from_pair(blocking_cf[0].message, blocking_cf[0].display_message)
    # Decision Ledger validation (value subagent output)
    frozen_targets = None
    if isinstance(stages.get("sense-check"), dict):
        recorded_targets = coerce_mapping(stages["sense-check"]).get("value_targets")
        if isinstance(recorded_targets, list):
            frozen_targets = [target for target in recorded_targets if isinstance(target, str)]
    if frozen_targets is None and triage_input is not None:
        triage_targets = getattr(triage_input, "value_check_targets", None)
        if isinstance(triage_targets, list):
            frozen_targets = [target for target in triage_targets if isinstance(target, str)]
    targets = frozen_targets if frozen_targets is not None else value_check_targets(plan, state)
    if targets:
        parsed = parse_value_check_decision_ledger(report)
        if not parsed.entries:
            return False, Diagnostic.static(
                "Sense-check report missing `## Decision Ledger` entries.",
            )
        if parsed.duplicates:
            return False, Diagnostic.from_template(
                "Sense-check report duplicates decision targets: {targets}",
                targets=", ".join(parsed.duplicates[:5]),
            )
        missing = [target for target in targets if target not in parsed.entries]
        if missing:
            return False, Diagnostic.from_template(
                "Sense-check report missing decision(s) for: {targets}",
                targets=", ".join(missing[:5]),
            )
        extras = [target for target in parsed.entries if target not in targets]
        if extras:
            return False, Diagnostic.from_template(
                "Sense-check report references non-live target(s): {targets}",
                targets=", ".join(extras[:5]),
            )
    return True, None


def validate_stage_diagnostic(
    stage: str,
    plan: dict,
    state: dict,
    repo_root: Path,
    *,
    triage_input: TriageInput | None = None,
) -> tuple[bool, Diagnostic | None]:
    """Check a recorded stage and return raw/display validation diagnostics."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    validators = {
        "strategize": lambda: _validate_strategize_stage(plan, stages),
        "observe": lambda: _validate_observe_stage(
            stages=stages,
            triage_input=triage_input,
        ),
        "reflect": lambda: _validate_reflect_stage(stages),
        "organize": lambda: _validate_organize_stage(plan, state, stages),
        "enrich": lambda: _validate_enrich_stage(plan, state, repo_root, stages),
        "sense-check": lambda: _validate_sense_check_stage(
            plan,
            state,
            repo_root,
            stages,
            triage_input=triage_input,
        ),
    }
    validator = validators.get(stage)
    if validator is None:
        return False, Diagnostic.from_template("Unknown stage: {stage}", stage=stage)
    return validator()

def validate_stage(
    stage: str,
    plan: dict,
    state: dict,
    repo_root: Path,
    *,
    triage_input: TriageInput | None = None,
) -> tuple[bool, str]:
    """Check subagent completed stage correctly. Returns (ok, raw error_msg)."""
    ok, diagnostic = validate_stage_diagnostic(
        stage,
        plan,
        state,
        repo_root,
        triage_input=triage_input,
    )
    return ok, diagnostic.raw if diagnostic is not None else ""


def validate_completion(
    plan: dict,
    state: dict,
    repo_root: Path,
) -> tuple[bool, str]:
    """Validate plan is ready for triage completion. Returns (ok, error_msg)."""
    _ = repo_root
    readiness = evaluate_completion_readiness(
        plan,
        state,
        require_confirmed_stages=True,
    )
    return readiness.ok, readiness.message


def build_auto_attestation(
    stage: str,
    plan: dict,
    triage_input: TriageInput,
) -> str:
    """Generate valid 80+ char attestation referencing real dimensions/cluster names."""
    review_issues = getattr(triage_input, "review_issues", getattr(triage_input, "open_issues", {}))
    if stage == "observe":
        _by_dim, dim_names = observe_dimension_breakdown(triage_input)
        top_dims = dim_names[:3]
        dims_str = ", ".join(top_dims)
        return (
            f"I have thoroughly analysed {len(review_issues)} issues "
            f"across dimensions including {dims_str}, identifying themes, "
            f"root causes, and contradictions across the codebase."
        )

    if stage == "reflect":
        _by_dim, dim_names = observe_dimension_breakdown(triage_input)
        top_dims = dim_names[:3]
        dims_str = ", ".join(top_dims)
        return (
            f"My strategy accounts for {len(review_issues)} issues "
            f"across dimensions including {dims_str}, comparing against "
            f"resolved history and forming priorities for execution."
        )

    if stage == "organize":
        cluster_names = scoped_manual_clusters_with_issues(plan)
        if not cluster_names:
            return (
                "I verified there are zero open review issues in this organize batch, "
                "so no manual clusters or issue assignments were needed before continuing."
            )
        names_str = ", ".join(cluster_names[:3])
        return (
            f"I have organized all review issues into clusters including "
            f"{names_str}, with descriptions, action steps, and clear "
            f"priority ordering based on root cause analysis."
        )

    if stage == "enrich":
        cluster_names = scoped_manual_clusters_with_issues(plan)
        if not cluster_names:
            return (
                "I verified there are zero open review issues in this enrich batch, "
                "so there were no action steps to elaborate before advancing."
            )
        names_str = ", ".join(cluster_names[:3])
        return (
            f"Steps in clusters including {names_str} are executor-ready with "
            f"detail, file paths, issue refs, and effort tags, verified "
            f"against the actual codebase."
        )

    if stage == "sense-check":
        cluster_names = scoped_manual_clusters_with_issues(plan)
        if not cluster_names:
            return (
                "I verified there are zero open review issues in this sense-check batch, "
                "so no cluster content or file-path evidence needed additional review."
            )
        names_str = ", ".join(cluster_names[:3])
        return (
            f"Content, structure and value verified for clusters including {names_str}. "
            f"All step details are factually accurate, cross-cluster dependencies "
            f"are safe, enrich-level checks pass, and value decisions are recorded."
        )

    return f"Stage {stage} completed with thorough analysis of all available data and verified against codebase."


__all__ = [
    "EnrichQualityFailure",
    "build_auto_attestation",
    "run_enrich_quality_checks",
    "validate_completion",
    "validate_stage",
    "validate_stage_diagnostic",
]
