"""Decision core for the triage completion/confirm boundary.

The engine owns the decisions — is completion ready, which stage blocks it,
which strategy/note/attestation is acceptable — and the wording that explains
them.  Terminal rendering belongs to the application layer, so this core emits
:class:`DecisionMessage` values instead of writing to stdout; the app shell
renders them and stdout stays byte-identical.

App-only facilities (the plan summary renderer, the stage confirmation
routine, the "new issues since last triage" renderer and the attestation
length) are injected as keyword-only seams so the core keeps no dependency on
the application layer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema.constants import TRIAGE_PRE_COMMIT_STAGE_NAMES

from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import safe_display
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.triage.parsing import extract_issue_citations
from amussis.engine._plan.triage.playbook import (
    TRIAGE_CMD_ORGANIZE,
    TRIAGE_STAGE_LABELS,
    compute_triage_progress,
)
from amussis.engine._plan.triage.snapshot import (
    manual_clusters_with_issues,
    triage_coverage,
)
from amussis.engine._plan.triage.coverage import triage_open_review_ids_from_state
from amussis.engine._plan.triage.stages.helpers import (
    active_triage_issue_scope,
    scoped_manual_clusters_with_issues,
    triage_scoped_plan,
    unclustered_review_issues,
    unenriched_clusters,
)
from amussis.engine._plan.triage.validation.enrich_checks import underspecified_steps

from .decision_messages import DecisionMessage


@dataclass(frozen=True)
class _CoverageCounts:
    organized: int
    total: int


@dataclass(frozen=True)
class CompletionReadiness:
    """Single completion-boundary verdict shared by command and runner paths."""

    ok: bool
    message: str = ""
    open_review_ids: frozenset[str] = frozenset()
    manual_clusters: tuple[str, ...] = ()
    organized: int = 0
    total: int = 0
    stage_gate_failed: bool = False


@dataclass(frozen=True)
class AutoConfirmStageRequest:
    """Configuration for one fold-confirm stage auto-confirmation."""

    stage_name: str
    stage_label: str
    blocked_heading: str
    confirm_cmd: str
    inline_hint: str
    dimensions: list[str] | None = None
    cluster_names: list[str] | None = None


_COMPLETE_AUTO_CONFIRM_STAGE_CONFIG = {
    "organize": {
        "label": "Organize",
        "blocked_heading": "Cannot complete: organize stage not confirmed.",
        "confirm_cmd": "amussis plan triage --confirm organize",
        "inline_hint": "Or pass --attestation to auto-confirm organize inline.",
    },
    "enrich": {
        "label": "Enrich",
        "blocked_heading": "Cannot complete: enrich stage not confirmed.",
        "confirm_cmd": "amussis plan triage --confirm enrich",
        "inline_hint": "Or pass --attestation to auto-confirm enrich inline.",
    },
    "sense-check": {
        "label": "Sense-check",
        "blocked_heading": "Cannot complete: sense-check stage not confirmed.",
        "confirm_cmd": "amussis plan triage --confirm sense-check",
        "inline_hint": "Or pass --attestation to auto-confirm sense-check inline.",
    },
}


def resolve_strategy_input(
    strategy: str | None,
    *,
    meta: dict,
    has_only_additions: bool = False,
    emit: Callable[[DecisionMessage], None],
) -> str | None:
    if strategy:
        return strategy
    if has_only_additions:
        return "same"
    emit(DecisionMessage(text="  --strategy is required.", color="red"))
    existing = meta.get("strategy_summary", "")
    if existing:
        emit(DecisionMessage(text=f"  Current strategy: {safe_display(existing, limit=0)}", color="dim"))
        emit(DecisionMessage(text='  Use --strategy "same" to keep it, or provide a new summary.', color="dim"))
    else:
        emit(
            DecisionMessage(
                text='  Provide --strategy "execution plan describing priorities, ordering, and verification approach"',
                color="dim",
            )
        )
    return None


def strategy_valid_or_error(
    strategy: str,
    *,
    include_guidance: bool,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    if strategy.strip():
        return True
    emit(
        DecisionMessage(
            text="  --strategy is required.",
            color="red",
        )
    )
    if include_guidance:
        emit(DecisionMessage(text="  The strategy should describe:", color="dim"))
        emit(DecisionMessage(text="    - Execution order and priorities", color="dim"))
        emit(DecisionMessage(text="    - What each cluster accomplishes", color="dim"))
        emit(DecisionMessage(text="    - How to verify the work is correct", color="dim"))
    return False


def completion_clusters_valid(
    plan: PlanModel,
    state: dict | None = None,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    return evaluate_completion_readiness(
        plan,
        state,
        require_confirmed_stages=False,
        emit=emit,
    ).ok


def required_completion_stages_valid(stages: dict) -> tuple[bool, str]:
    """Validate that the triage completion stages are present and confirmed.

    Strategize is the exception: recorded suffices, mirroring its
    ``StagePrerequisite`` (no ``require_confirmation``). Its confirmation
    is an optional explicit attestation via ``--confirm strategize``;
    recording the stage must not fabricate one.
    """
    for required in TRIAGE_PRE_COMMIT_STAGE_NAMES:
        if required not in stages:
            return False, f"Stage {required} not recorded."
        if required != "strategize" and not coerce_mapping(stages[required]).get("confirmed_at"):
            return False, f"Stage {required} not confirmed."
    return True, ""


def validate_cluster_dependency_cycles(clusters: dict) -> tuple[bool, str]:
    """Reject self-referential cluster dependencies."""
    for name, cluster in clusters.items():
        deps = cluster.get("depends_on_clusters", [])
        if name in deps:
            return False, f"Cluster {safe_display(name, limit=0)} depends on itself."
    return True, ""


def find_all_trivial_clusters(clusters: dict) -> list[str]:
    """Return manual clusters whose action steps are all marked trivial."""
    trivial_clusters: list[str] = []
    for name, cluster in clusters.items():
        if cluster.get("auto") or not cluster_issue_ids(cluster):
            continue
        steps = cluster.get("action_steps") or []
        if steps and all(
            isinstance(step, dict) and step.get("effort") == "trivial"
            for step in steps
        ):
            trivial_clusters.append(name)
    return trivial_clusters


def _completion_stage_gate(stages: dict, require_confirmed_stages: bool) -> CompletionReadiness | None:
    if not require_confirmed_stages:
        return None
    ok, message = required_completion_stages_valid(stages)
    return None if ok else CompletionReadiness(ok=False, message=message, stage_gate_failed=True)


def _resolve_open_review_ids(plan: PlanModel, state: dict | None) -> tuple[set[str], CompletionReadiness | None]:
    triage_scope = active_triage_issue_scope(plan, state)
    if state is not None and triage_scope is None:
        in_scope_open_ids = triage_open_review_ids_from_state(plan, state)
    else:
        in_scope_open_ids = triage_scope or set()
    # An explicitly frozen-empty scope must never short-circuit to
    # ready while live open review work exists outside it. Empty freeze
    # and missing freeze are unified at the writers (no key); a legacy
    # persisted ``[]`` still reaches here, so completeness falls back to
    # the live open set instead of declaring victory over nothing.
    if state is not None and not in_scope_open_ids:
        live_open = triage_open_review_ids_from_state(plan, state)
        if live_open:
            return live_open, None
        return in_scope_open_ids, CompletionReadiness(ok=True)
    return in_scope_open_ids, None


def _ready_readiness(in_scope_open_ids: set[str], manual_clusters: list[str], coverage: _CoverageCounts, message: str = "") -> CompletionReadiness:
    return CompletionReadiness(ok=True, message=message, open_review_ids=frozenset(in_scope_open_ids), manual_clusters=tuple(manual_clusters), organized=coverage.organized, total=coverage.total)


def _no_clusters_readiness(plan: PlanModel, manual_clusters: list[str], emit: Callable[[DecisionMessage], None]) -> CompletionReadiness | None:
    if manual_clusters:
        return None
    any_clusters = [name for name, cluster in coerce_mapping(plan["clusters"]).items()
        if cluster_issue_ids(cluster)]
    if any_clusters:
        return None
    emit(DecisionMessage(text="  Cannot complete: no clusters with issues exist.", color="red"))
    emit(DecisionMessage(text='  Create clusters: amussis plan cluster create <name> --description "..."', color="dim"))
    return CompletionReadiness(ok=False, message="No clusters with issues exist.")


def _enrichment_gaps_readiness(plan: PlanModel, state: dict | None, emit: Callable[[DecisionMessage], None]) -> CompletionReadiness | None:
    gaps = unenriched_clusters(plan, state)
    if not gaps:
        return None
    emit(DecisionMessage(text=f"  Cannot complete: {len(gaps)} cluster(s) still need enrichment.", color="red"))
    for name, missing in gaps:
        emit(DecisionMessage(text=f"    {safe_display(name, limit=0)}: missing {', '.join(missing)}", color="yellow"))
    emit(DecisionMessage(text="  Consolidated steps in small clusters (<5 issues) must link every member with --issue-refs.", color="dim"))
    emit(DecisionMessage(text='  Fix: amussis plan cluster update <name> --description "..." --steps "step1" "step2"', color="dim"))
    return CompletionReadiness(ok=False, message=f"{len(gaps)} cluster(s) still need enrichment.")


def _unclustered_readiness(plan: PlanModel, state: dict | None, emit: Callable[[DecisionMessage], None]) -> CompletionReadiness | None:
    unclustered = unclustered_review_issues(plan, state)
    if not unclustered:
        return None
    emit(DecisionMessage(text=f"  Cannot complete: {len(unclustered)} review issue(s) have no action plan.", color="red"))
    for fid in unclustered[:5]:
        short = fid.rsplit("::", 2)[-2] if "::" in fid else fid
        emit(DecisionMessage(text=f"    {safe_display(short, limit=0)}", color="yellow"))
    if len(unclustered) > 5:
        emit(DecisionMessage(text=f"    ... and {len(unclustered) - 5} more", color="yellow"))
    emit(DecisionMessage(text="  Add to a cluster or wontfix each unclustered issue.", color="dim"))
    return CompletionReadiness(ok=False, message=f"{len(unclustered)} review issue(s) not in any cluster.")


def _cluster_readiness_issues(plan: PlanModel, state: dict | None, manual_clusters: list[str], emit: Callable[[DecisionMessage], None]) -> CompletionReadiness | None:
    readiness = _no_clusters_readiness(plan, manual_clusters, emit)
    if readiness is not None:
        return readiness
    readiness = _enrichment_gaps_readiness(plan, state, emit)
    if readiness is not None:
        return readiness
    return _unclustered_readiness(plan, state, emit)


def _final_completion_readiness(plan: PlanModel, state: dict | None, in_scope_open_ids: set[str], manual_clusters: list[str]) -> CompletionReadiness:
    scoped_clusters = triage_scoped_plan(plan, state).get("clusters", {})
    ok, message = validate_cluster_dependency_cycles(scoped_clusters)
    if not ok:
        return CompletionReadiness(ok=False, message=message)
    organized, total, _ = triage_coverage(plan, open_review_ids=in_scope_open_ids)
    coverage = _CoverageCounts(organized, total)
    trivial_clusters = find_all_trivial_clusters(scoped_clusters)
    if trivial_clusters:
        names = ", ".join(safe_display(name, limit=0) for name in sorted(trivial_clusters))
        return _ready_readiness(
            in_scope_open_ids, manual_clusters, coverage,
            message=f"Advisory: all action steps are marked trivial in cluster(s): {names}")
    return _ready_readiness(in_scope_open_ids, manual_clusters, coverage)


def evaluate_completion_readiness(
    plan: PlanModel,
    state: dict | None,
    *,
    require_confirmed_stages: bool = False,
    emit: Callable[[DecisionMessage], None],
) -> CompletionReadiness:
    """Evaluate whether triage completion is ready from one owned boundary."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))
    gate = _completion_stage_gate(stages, require_confirmed_stages)
    if gate is not None:
        return gate
    in_scope_open_ids, early = _resolve_open_review_ids(plan, state)
    if early is not None:
        return early
    manual_clusters = scoped_manual_clusters_with_issues(plan, state)
    early = _cluster_readiness_issues(plan, state, manual_clusters, emit)
    if early is not None:
        return early
    return _final_completion_readiness(plan, state, in_scope_open_ids, manual_clusters)


def resolve_completion_strategy(
    strategy: str | None,
    *,
    meta: dict,
    emit: Callable[[DecisionMessage], None],
) -> str | None:
    return resolve_strategy_input(strategy, meta=meta, emit=emit)


def completion_strategy_valid(
    strategy: str,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    return strategy_valid_or_error(strategy, include_guidance=True, emit=emit)


def require_prior_strategy_for_confirm(
    meta: dict,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    if meta.get("strategy_summary", ""):
        return True
    emit(
        DecisionMessage(
            text="  Cannot confirm existing: no prior triage has been completed.",
            color="red",
        )
    )
    emit(
        DecisionMessage(
            text="  The full OBSERVE → REFLECT → ORGANIZE → COMMIT flow is required the first time.",
            color="dim",
        )
    )
    emit(DecisionMessage(text=f"  Create and enrich clusters, then: {TRIAGE_CMD_ORGANIZE}", color="dim"))
    return False


def confirm_existing_stages_valid(
    *,
    stages: dict,
    has_only_additions: bool,
    si,
    emit: Callable[[DecisionMessage], None],
    print_new_issues_since_last_fn: Callable[[object], None],
) -> bool:
    if has_only_additions:
        print_new_issues_since_last_fn(si)
        return True
    if "strategize" not in stages:
        emit(
            DecisionMessage(
                text="  Cannot confirm existing: strategize stage not complete.",
                color="red",
            )
        )
        emit(DecisionMessage(text="  You must review cross-cycle history first.", color="dim"))
        emit(
            DecisionMessage(
                text='  Run: amussis plan triage --stage strategize --report "{...}"',
                color="dim",
            )
        )
        return False
    if "observe" not in stages:
        emit(DecisionMessage(text="  Cannot confirm existing: observe stage not complete.", color="red"))
        emit(DecisionMessage(text="  You must read issues first.", color="dim"))
        emit(
            DecisionMessage(
                text='  Run: amussis plan triage --stage observe --report "..."',
                color="dim",
            )
        )
        return False
    if "reflect" not in stages:
        emit(DecisionMessage(text="  Cannot confirm existing: reflect stage not complete.", color="red"))
        emit(DecisionMessage(text="  You must compare against completed work first.", color="dim"))
        emit(
            DecisionMessage(
                text='  Run: amussis plan triage --stage reflect --report "..."',
                color="dim",
            )
        )
        return False
    return True


def confirm_note_valid(
    note: str | None,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    if not note or not note.strip():
        emit(DecisionMessage(text="  --note is required for confirm-existing.", color="red"))
        emit(DecisionMessage(text="  Explain why the existing plan is still valid.", color="dim"))
        return False
    return True


def resolve_confirm_existing_strategy(
    strategy: str | None,
    *,
    has_only_additions: bool,
    meta: dict,
    emit: Callable[[DecisionMessage], None],
) -> str | None:
    return resolve_strategy_input(
        strategy,
        meta=meta,
        has_only_additions=has_only_additions,
        emit=emit,
    )


def confirm_strategy_valid(
    strategy: str,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    return strategy_valid_or_error(strategy, include_guidance=False, emit=emit)


def confirmed_text_or_error(
    *,
    plan: PlanModel,
    state: dict,
    confirmed: str | None,
    emit: Callable[[DecisionMessage], None],
    show_plan_summary_fn: Callable[[PlanModel, dict], None],
) -> str | None:
    if confirmed and confirmed.strip():
        return confirmed.strip()
    emit(DecisionMessage(text="  Current plan:", color="bold"))
    show_plan_summary_fn(plan, state)
    emit(DecisionMessage(text='\n  Add --confirmed "I validate this plan..." to proceed.', color="dim"))
    return None


def note_cites_new_issues_or_error(
    note: str,
    si,
    *,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    new_ids = si.new_since_last
    if not new_ids:
        return True
    review_issues = si.review_issues
    valid_ids = set(review_issues.keys())
    cited = extract_issue_citations(note, valid_ids)
    new_cited = cited & new_ids
    if new_cited:
        return True
    emit(DecisionMessage(text="  Note must cite at least 1 new/changed issue.", color="red"))
    emit(DecisionMessage(text=f"  {len(new_ids)} new issue(s) since last triage:", color="dim"))
    for fid in sorted(new_ids)[:5]:
        emit(DecisionMessage(text=f"    {safe_display(fid, limit=0)}", color="dim"))
    if len(new_ids) > 5:
        emit(DecisionMessage(text=f"    ... and {len(new_ids) - 5} more", color="dim"))
    return False


def manual_cluster_names(plan: PlanModel) -> list[str]:
    return [name for name, cluster in coerce_mapping(plan["clusters"]).items() if not cluster.get("auto")]


def first_missing_recorded_stage(stages: dict, *, through_stage: str) -> str | None:
    progress = compute_triage_progress(stages)
    recorded = {stage.name: stage.recorded for stage in progress.stages}
    for stage_name, _label in TRIAGE_STAGE_LABELS:
        if not recorded.get(stage_name, False):
            return stage_name
        if stage_name == through_stage:
            return None
    return None


def auto_confirm_stage_for_complete(
    *,
    plan: PlanModel,
    stages: dict,
    stage: str,
    attestation: str | None,
    save_plan_fn=None,
    confirm_stage_fn: Callable[..., bool],
) -> bool:
    stage_record = stages.get(stage)
    if not isinstance(stage_record, dict):
        return False

    config = _COMPLETE_AUTO_CONFIRM_STAGE_CONFIG[stage]
    return confirm_stage_fn(
        plan=plan,
        stage_record=stage_record,
        attestation=attestation,
        request=AutoConfirmStageRequest(
            stage_name=stage,
            stage_label=config["label"],
            blocked_heading=config["blocked_heading"],
            confirm_cmd=config["confirm_cmd"],
            inline_hint=config["inline_hint"],
            cluster_names=manual_cluster_names(plan),
        ),
        save_plan_fn=save_plan_fn,
    )


def require_enrich_stage_for_complete(
    *,
    plan: PlanModel,
    meta: dict,
    stages: dict,
    underspec: list[tuple[str, int, int]] | None = None,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    missing = first_missing_recorded_stage(stages, through_stage="enrich")
    if missing is None:
        return True
    if missing != "enrich":
        return require_organize_stage_for_complete(plan=plan, meta=meta, stages=stages, emit=emit)

    if underspec is None:
        underspec = underspecified_steps(plan)
    if underspec:
        emit(DecisionMessage(text="  Cannot complete: enrich stage not done.", color="red"))
        emit(
            DecisionMessage(
                text=f"  {len(underspec)} cluster(s) have underspecified steps (missing detail or issue_refs):",
                color="yellow",
            )
        )
        for name, bare, total in underspec[:5]:
            emit(
                DecisionMessage(
                    text=f"    {safe_display(name, limit=0)}: {bare}/{total} steps need enrichment",
                    color="yellow",
                )
            )
        emit(
            DecisionMessage(
                text='  Fix: amussis plan cluster update <name> --update-step N --detail "sub-details"',
                color="dim",
            )
        )
        emit(
            DecisionMessage(
                text='  Then: amussis plan triage --stage enrich --report "..."',
                color="dim",
            )
        )
    else:
        emit(DecisionMessage(text="  Cannot complete: enrich stage not recorded.", color="red"))
        emit(DecisionMessage(text="  Steps look enriched. Record the stage:", color="dim"))
        emit(
            DecisionMessage(
                text='    amussis plan triage --stage enrich --report "..."',
                color="dim",
            )
        )
    return False


def auto_confirm_enrich_for_complete(
    *,
    plan: PlanModel,
    stages: dict,
    attestation: str | None,
    save_plan_fn=None,
    underspec: list[tuple[str, int, int]] | None = None,
    emit: Callable[[DecisionMessage], None],
    confirm_stage_fn: Callable[..., bool],
) -> bool:
    if "enrich" not in stages:
        return False

    if underspec is None:
        underspec = underspecified_steps(plan)
    if underspec:
        total_bare = sum(n for _, n, _ in underspec)
        emit(
            DecisionMessage(
                text=f"  Cannot auto-confirm enrich: {total_bare} step(s) still lack detail or issue_refs.",
                color="red",
            )
        )
        for name, bare, total in underspec[:5]:
            emit(DecisionMessage(text=f"    {safe_display(name, limit=0)}: {bare}/{total} steps", color="yellow"))
        emit(
            DecisionMessage(
                text='  Fix: amussis plan cluster update <name> --update-step N --detail "sub-details"',
                color="dim",
            )
        )
        return False

    return auto_confirm_stage_for_complete(
        plan=plan,
        stages=stages,
        stage="enrich",
        attestation=attestation,
        save_plan_fn=save_plan_fn,
        confirm_stage_fn=confirm_stage_fn,
    )


def require_sense_check_stage_for_complete(
    *,
    plan: PlanModel,
    meta: dict,
    stages: dict,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    missing = first_missing_recorded_stage(stages, through_stage="sense-check")
    if missing is None:
        return True
    if missing != "sense-check":
        return require_enrich_stage_for_complete(plan=plan, meta=meta, stages=stages, emit=emit)

    emit(DecisionMessage(text="  Cannot complete: sense-check stage not recorded.", color="red"))
    emit(
        DecisionMessage(
            text='  Run: amussis plan triage --stage sense-check --report "..."',
            color="dim",
        )
    )
    return False


def require_organize_stage_for_complete(
    *,
    plan: PlanModel,
    meta: dict,
    stages: dict,
    emit: Callable[[DecisionMessage], None],
) -> bool:
    missing = first_missing_recorded_stage(stages, through_stage="organize")
    if missing is None:
        return True
    if missing == "strategize":
        emit(DecisionMessage(text="  Cannot complete: strategize stage not done yet.", color="red"))
        emit(
            DecisionMessage(
                text='  Start with: amussis plan triage --stage strategize --report "{...}"',
                color="dim",
            )
        )
        return False
    if missing == "observe":
        emit(DecisionMessage(text="  Cannot complete: no stages done yet.", color="red"))
        emit(
            DecisionMessage(
                text='  Start with: amussis plan triage --stage observe --report "..."',
                color="dim",
            )
        )
        return False

    emit(DecisionMessage(text="  Cannot complete: organize stage not done.", color="red"))
    gaps = unenriched_clusters(plan)
    if gaps:
        emit(DecisionMessage(text=f"  {len(gaps)} cluster(s) still need enrichment:", color="yellow"))
        for name, unfilled in gaps:
            emit(
                DecisionMessage(
                    text=f"    {safe_display(name, limit=0)}: missing {', '.join(unfilled)}",
                    color="yellow",
                )
            )
        emit(
            DecisionMessage(
                text='  Fix: amussis plan cluster update <name> --description "..." --steps "step1" "step2"',
                color="dim",
            )
        )
        emit(DecisionMessage(text=f"  Then: {TRIAGE_CMD_ORGANIZE}", color="dim"))
    else:
        manual = manual_clusters_with_issues(plan)
        if manual:
            emit(DecisionMessage(text="  Clusters are enriched. Record the organize stage first:", color="dim"))
            emit(DecisionMessage(text=f"    {TRIAGE_CMD_ORGANIZE}", color="dim"))
        else:
            emit(DecisionMessage(text="  Create enriched clusters first, then record organize:", color="dim"))
            emit(DecisionMessage(text=f"    {TRIAGE_CMD_ORGANIZE}", color="dim"))
    if meta.get("strategy_summary"):
        emit(
            DecisionMessage(
                text='  Or fast-track: --confirm-existing --note "why plan is still valid" --strategy "..."',
                color="dim",
            )
        )
    return False


__all__ = [
    "AutoConfirmStageRequest",
    "CompletionReadiness",
    "auto_confirm_enrich_for_complete",
    "auto_confirm_stage_for_complete",
    "completion_clusters_valid",
    "completion_strategy_valid",
    "confirm_existing_stages_valid",
    "confirm_note_valid",
    "confirm_strategy_valid",
    "confirmed_text_or_error",
    "first_missing_recorded_stage",
    "find_all_trivial_clusters",
    "manual_cluster_names",
    "note_cites_new_issues_or_error",
    "require_enrich_stage_for_complete",
    "require_organize_stage_for_complete",
    "require_prior_strategy_for_confirm",
    "require_sense_check_stage_for_complete",
    "required_completion_stages_valid",
    "resolve_completion_strategy",
    "resolve_confirm_existing_strategy",
    "resolve_strategy_input",
    "strategy_valid_or_error",
    "validate_cluster_dependency_cycles",
    "evaluate_completion_readiness",
]
