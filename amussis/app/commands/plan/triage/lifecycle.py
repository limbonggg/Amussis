"""Shared triage lifecycle helpers used by command and runner entrypoints."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from amussis.engine.plan_state import PlanModel
from amussis.engine.contracts.plan_types import EpicTriageMeta
from amussis.engine.plan_triage import (
    TRIAGE_STAGE_IDS,
    SubjectiveVisibility,
    TriageStartDecision,
    compute_subjective_visibility,
    decide_triage_start,
)
from amussis.base.output.terminal import colorize
from amussis.state_io import StateModel
from amussis.base.coercions import coerce_mapping

from amussis.engine.plan_triage import ensure_triage_meta
from amussis.engine.plan_triage import ensure_active_triage_issue_ids
from .services import TriageServices
from amussis.engine.plan_triage import has_triage_in_queue, inject_triage_stages

TriageStartStatus = Literal["started", "blocked", "already_active"]


@dataclass(frozen=True)
class TriageStartOutcome:
    """Lifecycle result for triage-start attempts."""

    status: TriageStartStatus
    reason: str


@dataclass(frozen=True)
class TriageLifecycleDeps:
    """Dependency seams for triage lifecycle starts (for tests/callers)."""

    has_triage_in_queue: Callable[[PlanModel], bool] = has_triage_in_queue
    inject_triage_stages: Callable[[PlanModel], None] = inject_triage_stages
    decide_triage_start: Callable[..., TriageStartDecision] = decide_triage_start
    colorize: Callable[[str, str], str] = colorize


def _print_triage_start_block(reason: str, *, deps: TriageLifecycleDeps) -> None:
    """Render reason-specific guard guidance for triage auto-start attempts."""
    if reason == "unfinished_triage_stage_records":
        print(
            deps.colorize(
                "  Cannot start triage while previous stage reports are still unconfirmed.",
                "red",
            )
        )
        print(
            deps.colorize(
                "  Confirm or complete the current triage stages first, or pass --attestation "
                "to override explicitly.",
                "dim",
            )
        )
        return

    print(deps.colorize("  Triage is pending behind the current objective backlog.", "red"))
    print(
        deps.colorize(
            "  Finish current objective work first, or pass --attestation "
            "to override this guard explicitly.",
            "dim",
        )
    )


def _resolve_triage_policy(
    policy: SubjectiveVisibility | None,
    state: StateModel | None,
    *,
    plan: PlanModel,
) -> SubjectiveVisibility | None:
    if policy is not None:
        return policy
    if state is None:
        return None
    return compute_subjective_visibility(state, plan=plan)


def _mark_triage_already_active(
    plan: PlanModel,
    state: StateModel | None,
    meta: EpicTriageMeta,
    services: TriageServices,
) -> None:
    if state is not None:
        ensure_active_triage_issue_ids(plan, state)
        services.save_plan(plan)
    meta.pop("triage_start_blocked", None)


def _block_triage_start(
    plan: PlanModel,
    meta: EpicTriageMeta,
    decision: TriageStartDecision,
    services: TriageServices,
    *,
    deps: TriageLifecycleDeps,
) -> TriageStartOutcome:
    meta["triage_start_blocked"] = decision.reason
    services.save_plan(plan)
    _print_triage_start_block(decision.reason, deps=deps)
    return TriageStartOutcome(status="blocked", reason=decision.reason)


def _finalize_triage_start(
    plan: PlanModel,
    state: StateModel | None,
    meta: EpicTriageMeta,
    *,
    services: TriageServices,
    log_action: str | None,
    log_actor: str,
    log_detail: Mapping[str, object] | None,
    start_message: str | None,
    start_message_style: str,
    deps: TriageLifecycleDeps,
) -> None:
    meta.pop("triage_start_blocked", None)
    meta["triage_stages"] = coerce_mapping(meta.get("triage_stages"))
    if state is not None:
        ensure_active_triage_issue_ids(plan, state)

    if log_action:
        detail = dict(log_detail or {})
        detail.setdefault("injected_stage_ids", list(TRIAGE_STAGE_IDS))
        services.append_log_entry(
            plan,
            log_action,
            actor=log_actor,
            detail=detail,
        )

    services.save_plan(plan)
    if start_message:
        print(deps.colorize(start_message, start_message_style))


def ensure_triage_started(
    plan: PlanModel,
    *,
    services: TriageServices,
    state: StateModel | None = None,
    policy: SubjectiveVisibility | None = None,
    attestation: str | None = None,
    log_action: str | None = None,
    log_actor: str = "system",
    log_detail: Mapping[str, object] | None = None,
    start_message: str | None = None,
    start_message_style: str = "cyan",
    deps: TriageLifecycleDeps | None = None,
) -> TriageStartOutcome:
    """Ensure triage stages are injected or return a blocked/already-active outcome.

    The caller must hold the plan lock and must pass the document it loaded
    under that lock: this mutates ``plan`` in place and saves it on several
    paths.
    """
    resolved_deps = deps or TriageLifecycleDeps()
    meta = ensure_triage_meta(plan)
    resolved_policy = _resolve_triage_policy(policy, state, plan=plan)

    if resolved_deps.has_triage_in_queue(plan):
        _mark_triage_already_active(plan, state, meta, services)
        return TriageStartOutcome(status="already_active", reason="already_active")

    decision = resolved_deps.decide_triage_start(
        plan,
        state,
        policy=resolved_policy,
        explicit_start=True,
        attested_override=bool(attestation and attestation.strip()),
    )
    if decision.action == "defer":
        return _block_triage_start(
            plan,
            meta,
            decision,
            services,
            deps=resolved_deps,
        )

    resolved_deps.inject_triage_stages(plan)
    _finalize_triage_start(
        plan,
        state,
        meta,
        services=services,
        log_action=log_action,
        log_actor=log_actor,
        log_detail=log_detail,
        start_message=start_message,
        start_message_style=start_message_style,
        deps=resolved_deps,
    )
    return TriageStartOutcome(status="started", reason=decision.reason)


__all__ = [
    "TriageLifecycleDeps",
    "TriageStartOutcome",
    "ensure_triage_started",
]
