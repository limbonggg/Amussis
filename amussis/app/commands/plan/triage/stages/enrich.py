"""Enrich stage command flow."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from amussis.base.output.terminal import colorize, safe_display
from amussis.base.output.agent_guidance import print_agent_guidance
from amussis.engine.plan_triage import (
    compute_triage_progress,
    steps_with_bad_paths,
    steps_without_effort,
    underspecified_steps,
)

from amussis.engine.plan_triage import triage_open_review_ids_from_state
from amussis.engine.plan_triage import record_enrich_stage, resolve_reusable_report
from amussis.engine.plan_triage import active_triage_issue_scope
from amussis.engine.plan_triage import evaluate_enrich_quality
from ..validation.enrich_rendering import (
    _enrich_report_or_error,
    _require_organize_stage_for_enrich,
)
from ..validation.refusals import refuse_blocked
from amussis.engine.plan_triage import ensure_execution_log
from amussis.engine.plan_triage import ensure_triage_meta
from amussis.engine.plan_triage import has_triage_in_queue
from ..display.primitives import print_cascade_clear_feedback
from ..services import (
    TriageServices,
    default_triage_services,
    plan_lock_scope,
    save_plan_with_log,
)
from amussis.base.coercions import coerce_mapping

ColorizeFn = Callable[[str, str], str]


class RecordEnrichStageFn(Protocol):
    """Contract for recording the enrich stage into triage stages."""

    def __call__(
        self,
        stages: dict,
        *,
        report: str,
        shallow_count: int,
        existing_stage: dict | None,
        is_reuse: bool,
    ) -> list[str]: ...


class AutoConfirmOrganizeForCompleteFn(Protocol):
    """Contract for auto-confirming the organize stage during enrichment."""

    def __call__(
        self,
        *,
        plan: dict,
        stages: dict,
        stage: str,
        attestation: str | None,
        save_plan_fn: Callable[[dict], None] | None = None,
    ) -> bool: ...


_ORGANIZE_UNCONFIRMED = (
    "Cannot enrich: organize stage not confirmed.\n"
    "  Run: amussis plan triage --confirm organize\n"
    "  Or pass --attestation to auto-confirm organize inline."
)

_STEP_ENRICH_KINDS = frozenset({"add_step", "update_step", "set_steps"})


def _is_mutating_cluster_update_op(op: object) -> bool:
    return (
        isinstance(op, dict)
        and op.get("kind") in _STEP_ENRICH_KINDS
        and op.get("changed") is True
    )


def _cluster_update_detail_counts(detail: object) -> bool:
    if not isinstance(detail, dict) or (
        "ops" not in detail and "changed" not in detail
    ):
        return True
    ops = detail.get("ops")
    if detail.get("changed") is not True or not isinstance(ops, list):
        return False
    return any(_is_mutating_cluster_update_op(op) for op in ops)


def _entry_timestamp_and_action(raw_entry: dict) -> tuple[str, str] | None:
    if "timestamp" not in raw_entry or "action" not in raw_entry:
        return None
    timestamp = raw_entry["timestamp"]
    action = raw_entry["action"]
    if not isinstance(timestamp, str) or not isinstance(action, str):
        return None
    return timestamp, action


def _is_countable_cluster_update_entry(
    raw_entry: dict,
    since: str | None,
) -> bool:
    identity = _entry_timestamp_and_action(raw_entry)
    if identity is None:
        return False
    timestamp, action = identity
    if since is not None and timestamp < since:
        return False
    if action != "cluster_update":
        return False
    return _cluster_update_detail_counts(raw_entry.get("detail"))


def _count_mutating_cluster_updates_since(plan: dict, since: str | None) -> int:
    """Count ``cluster_update`` entries that provably mutated step content.

    Post-F2 entries carry per-op records; only a changed
    add/update/set-steps op counts, so no-op churn (re-setting identical
    detail, metadata-only updates) cannot satisfy the anti-shallow gate.
    Legacy entries whose detail predates the mutation marker carry no ops
    evidence either way and still count, so in-flight plans are not stranded.
    """
    count = 0
    for raw_entry in ensure_execution_log(plan):
        if _is_countable_cluster_update_entry(raw_entry, since):
            count += 1
    return count


@dataclass(frozen=True)
class EnrichStageDeps:
    has_triage_in_queue: Callable[[dict], bool] = has_triage_in_queue
    require_organize_stage_for_enrich: Callable[[dict], bool] = _require_organize_stage_for_enrich
    underspecified_steps: Callable[[dict], list[tuple[str, int, int]]] = underspecified_steps
    steps_with_bad_paths: Callable[[dict, Path], list[tuple[str, int, list[str]]]] = steps_with_bad_paths
    steps_without_effort: Callable[[dict], list[tuple[str, int, int]]] = steps_without_effort
    enrich_report_or_error: Callable[[str | None], str] = _enrich_report_or_error
    resolve_reusable_report: Callable[[str | None, dict | None], tuple[str | None, bool]] = (
        resolve_reusable_report
    )
    record_enrich_stage: RecordEnrichStageFn = record_enrich_stage
    count_mutating_cluster_updates_since: Callable[[dict, str | None], int] = (
        _count_mutating_cluster_updates_since
    )
    colorize: ColorizeFn = colorize
    print_agent_guidance: Callable[[str], None] = print_agent_guidance
    print_cascade_clear_feedback: Callable[[list[str], dict], None] = print_cascade_clear_feedback
    default_triage_services: Callable[[], TriageServices] = default_triage_services
    get_project_root: Callable[[], Path] | None = None
    auto_confirm_organize_for_complete: AutoConfirmOrganizeForCompleteFn | None = None


_DEFAULT_ENRICH_DEPS = EnrichStageDeps()


def _resolve_enrich_stage_context(
    *,
    args: argparse.Namespace,
    services: TriageServices | None,
    deps: EnrichStageDeps,
) -> tuple[TriageServices, dict, dict, dict, str | None, str | None]:
    report: str | None = getattr(args, "report", None)
    attestation: str | None = getattr(args, "attestation", None)
    resolved_services = services or deps.default_triage_services()
    plan = resolved_services.load_plan()
    state = resolved_services.command_runtime(args).state
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    return resolved_services, plan, state, stages, report, attestation


def _require_confirmed_organize_stage(
    *,
    plan: dict,
    stages: dict,
    attestation: str | None,
    services: TriageServices,
    deps: EnrichStageDeps,
) -> bool:
    progress = compute_triage_progress(stages)
    if coerce_mapping(stages.get("organize")).get("confirmed_at"):
        return True
    if progress.current_stage != "enrich" and progress.blocked_reason:
        lines = [progress.blocked_reason]
        if progress.next_command:
            lines.append(f"  Run: {progress.next_command}")
        raise refuse_blocked("\n".join(lines))
    if not attestation:
        raise refuse_blocked(_ORGANIZE_UNCONFIRMED)

    auto_confirm_organize_for_complete = deps.auto_confirm_organize_for_complete
    if auto_confirm_organize_for_complete is None:
        from ..validation.completion_stages import _auto_confirm_stage_for_complete

        auto_confirm_organize_for_complete = _auto_confirm_stage_for_complete
    if not auto_confirm_organize_for_complete(
        plan=plan,
        stages=stages,
        stage="organize",
        attestation=attestation,
        save_plan_fn=services.save_plan,
    ):
        raise refuse_blocked(
            "Cannot enrich: organize stage not recorded.\n"
            '  Run: amussis plan triage --stage organize --report "..."'
        )
    return True


def _require_cluster_update_activity(
    *,
    plan: dict,
    state: dict,
    stages: dict,
    attestation: str | None,
    deps: EnrichStageDeps,
) -> bool:
    organize_ts = coerce_mapping(stages.get("organize")).get("timestamp", "")
    if not organize_ts:
        return True
    update_ops = deps.count_mutating_cluster_updates_since(plan, organize_ts)
    if update_ops != 0 or not triage_open_review_ids_from_state(plan, state):
        return True
    if attestation and attestation.strip():
        print(
            deps.colorize(
                "  Note: 0 mutating cluster_update ops logged since organize. "
                "Proceeding with attestation override.",
                "yellow",
            )
        )
        return True
    raise refuse_blocked(
        "Cannot enrich: no mutating cluster_update operations logged since organize.\n"
        "  Enriching steps requires cluster updates that change step content.\n"
        '  e.g. amussis plan cluster update <name> --update-step N --detail "..."\n'
        '  Override: pass --attestation "reason why no update ops".'
    )


def _refuse_underspecified_steps(
    underspec: list[tuple[str, int, int]],
    *,
    deps: EnrichStageDeps,
) -> None:
    """Refuse enrich while cluster steps still lack detail or issue_refs."""
    total_bare = sum(n for _, n, _ in underspec)
    rows = "\n".join(
        f"    {safe_display(name, limit=0)}: {bare}/{total} steps need enrichment"
        for name, bare, total in underspec
    )
    raise refuse_blocked(
        f"Cannot enrich: {total_bare} step(s) across {len(underspec)} cluster(s)"
        " lack detail or issue_refs:\n"
        f"{rows}\n"
        "\n"
        "  Every step needs --detail (sub-points) or --issue-refs (for auto-completion).\n"
        "  Fix:\n"
        '    amussis plan cluster update <name> --update-step N --detail "sub-details"\n'
        "  You can also still reorganize: add/remove clusters, reorder, etc."
    )


def _print_enrich_warnings(
    *,
    report,
    deps: EnrichStageDeps,
) -> None:
    bad_paths = report.warning("bad_paths")
    if bad_paths:
        print(
            deps.colorize(
                f"  Warning: {bad_paths.total} file path(s) in step details don't exist on disk:",
                "yellow",
            )
        )
        for name, step_num, paths in bad_paths.rows[:5]:
            paths_str = ", ".join(safe_display(path, limit=0) for path in paths[:3])
            print(deps.colorize(f"    {safe_display(name, limit=0)} step {step_num}: {paths_str}", "yellow"))
        print(
            deps.colorize(
                "  Fix paths before confirming enrich (confirmation will block on bad paths).",
                "dim",
            )
        )

    untagged = report.warning("missing_effort")
    if untagged:
        print(deps.colorize(f"  Note: {untagged.total} step(s) have no effort tag.", "yellow"))
        print(
            deps.colorize(
                "  Consider: amussis plan cluster update <name> --update-step N --effort small",
                "dim",
            )
        )


def _validate_enrich_request(
    *,
    resolved_deps: EnrichStageDeps,
    resolved_services: TriageServices,
    plan: dict,
    state: dict,
    stages: dict,
    report: str | None,
    attestation: str | None,
) -> tuple[str | None, bool, dict]:
    if not resolved_deps.has_triage_in_queue(plan):
        raise refuse_blocked("No planning stages in the queue — nothing to enrich.")
    existing_stage = coerce_mapping(stages.get("enrich"))
    report, is_reuse = resolved_deps.resolve_reusable_report(report, existing_stage)
    resolved_deps.require_organize_stage_for_enrich(stages)
    _require_confirmed_organize_stage(
        plan=plan,
        stages=stages,
        attestation=attestation,
        services=resolved_services,
        deps=resolved_deps,
    )
    if not is_reuse:
        _require_cluster_update_activity(
            plan=plan,
            state=state,
            stages=stages,
            attestation=attestation,
            deps=resolved_deps,
        )
    return report, is_reuse, existing_stage


def _project_root_getter(deps: EnrichStageDeps) -> Callable[[], Path]:
    if deps.get_project_root is not None:
        return deps.get_project_root
    from amussis.base.discovery.paths import get_project_root as _default_project_root

    return _default_project_root


def _evaluate_enrich_stage(
    *,
    plan: dict,
    state: dict,
    report: str | None,
    deps: EnrichStageDeps,
) -> tuple[str, int]:
    get_project_root = _project_root_getter(deps)
    triage_ids = active_triage_issue_scope(plan, state)
    quality_report = evaluate_enrich_quality(
        plan,
        get_project_root(),
        phase_label="enrich",
        bad_paths_severity="warning",
        missing_effort_severity="warning",
        include_missing_issue_refs=False,
        include_vague_detail=False,
        stale_issue_refs_severity=None,
        triage_issue_ids=triage_ids,
    )
    underspec = quality_report.failure("underspecified")
    total_bare = underspec.total if underspec else 0
    if underspec:
        _refuse_underspecified_steps(underspec.rows, deps=deps)
    print(deps.colorize("  All steps have detail or issue_refs.", "green"))
    _print_enrich_warnings(report=quality_report, deps=deps)
    return deps.enrich_report_or_error(report), total_bare


def _record_enrich_outcome(
    *,
    resolved_deps: EnrichStageDeps,
    resolved_services: TriageServices,
    plan: dict,
    report: str,
    total_bare: int,
    existing_stage: dict,
    is_reuse: bool,
) -> tuple[list[str], dict]:
    meta = ensure_triage_meta(plan)
    stages = coerce_mapping(meta.get("triage_stages"))
    meta["triage_stages"] = stages
    cleared = resolved_deps.record_enrich_stage(
        stages,
        report=report,
        shallow_count=total_bare,
        existing_stage=existing_stage,
        is_reuse=is_reuse,
    )
    save_plan_with_log(
        resolved_services,
        plan,
        "triage_enrich",
        detail={"shallow_count": total_bare, "reuse": is_reuse},
    )
    return cleared, stages


def _print_enrich_recorded(
    *,
    deps: EnrichStageDeps,
    total_bare: int,
    is_reuse: bool,
    cleared: list[str],
    stages: dict,
) -> None:
    print(
        deps.colorize(
            f"  Enrich stage recorded: {total_bare} step(s) still without detail.",
            "green",
        )
    )
    if is_reuse:
        print(deps.colorize("  Enrich data preserved (no changes).", "dim"))
        if cleared:
            deps.print_cascade_clear_feedback(cleared, stages)
    else:
        print(deps.colorize("  Now confirm the enrichment.", "yellow"))
        print(deps.colorize("    amussis plan triage --confirm enrich", "dim"))


def run_stage_enrich(
    args: argparse.Namespace,
    *,
    services: TriageServices | None,
    deps: EnrichStageDeps | None = None,
) -> None:
    """Record the ENRICH stage with validation and optional auto-confirm."""
    resolved_deps = deps or _DEFAULT_ENRICH_DEPS
    resolved_services, plan, state, stages, report, attestation = _resolve_enrich_stage_context(
        args=args,
        services=services,
        deps=resolved_deps,
    )
    report, is_reuse, existing_stage = _validate_enrich_request(
        resolved_deps=resolved_deps,
        resolved_services=resolved_services,
        plan=plan,
        state=state,
        stages=stages,
        report=report,
        attestation=attestation,
    )
    report, total_bare = _evaluate_enrich_stage(
        plan=plan,
        state=state,
        report=report,
        deps=resolved_deps,
    )
    cleared, stages = _record_enrich_outcome(
        resolved_deps=resolved_deps,
        resolved_services=resolved_services,
        plan=plan,
        report=report,
        total_bare=total_bare,
        existing_stage=existing_stage,
        is_reuse=is_reuse,
    )
    _print_enrich_recorded(
        deps=resolved_deps,
        total_bare=total_bare,
        is_reuse=is_reuse,
        cleared=cleared,
        stages=stages,
    )
    resolved_deps.print_agent_guidance(
        "Enrich recorded. Before confirming — check the subagent's"
        " work. Could a developer who has never seen this code"
        " execute every step without asking a question? Every step"
        " needs: file path, specific location, specific action."
        " 'Refactor X' fails. 'Extract lines 45-89 into Y' passes."
    )


def cmd_stage_enrich(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for enrich stage recording."""
    resolved_services = services or default_triage_services()
    with plan_lock_scope(resolved_services):
        run_stage_enrich(args, services=resolved_services)


__all__ = ["ColorizeFn", "EnrichStageDeps", "cmd_stage_enrich", "run_stage_enrich"]
