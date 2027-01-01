"""Resolve command handlers."""

from __future__ import annotations

import argparse
import copy
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from amussis.app.commands.helpers.guardrails import require_triage_current_or_exit
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.app.commands.helpers.state import state_path
from amussis.app.commands.helpers.state_persistence import mutate_state_or_exit
from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.exception_sets import (
    CommandError,
    ForwardIncompatibleWriteRefused,
    LockTimeoutError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine.state_api import (
    coerce_assessment_score,
    forward_incompatible_refusal,
    load_state_preview,
    load_state_preview_for_mutation,
)

from .apply import (
    _locked_protected_ids,
    _resolve_all_patterns,
    _state_plan_access,
    preflight_resolve_state,
)
from .living_plan import (
    emit_living_plan_after_commit,
    mutate_living_plan_in_memory,
    update_living_plan_after_resolve,
)
from .messages import no_match_message
from .output import (
    _emit_resolve_completion,
    _emit_resolve_summary,
    _mid_cluster_context,
)
from .plan_load import load_resolve_plan_access
from .queue_guard import _check_queue_order_guard
from .selection import _previous_score_snapshot
from .validation import validate_resolve_request


def _locked_plan_for_guard(locked_plan_access) -> dict | None:
    if isinstance(locked_plan_access.plan, dict) and not locked_plan_access.degraded:
        return locked_plan_access.plan
    return None


def _run_queue_order_guard(
    state: dict,
    args: argparse.Namespace,
    locked_plan_access,
    *,
    read_only_config: bool = False,
) -> None:
    if getattr(args, "force_resolve", False):
        return
    if _check_queue_order_guard(
        state,
        args.patterns,
        args.status,
        plan_access=locked_plan_access,
        read_only_config=read_only_config,
    ):
        raise PlanGateBlockedError(
            "Queue order guard refused the resolve; clear the queue head first."
        )


def _run_triage_guard(
    state: dict, args: argparse.Namespace, locked_plan_access
) -> None:
    if args.status != Status.FIXED:
        return
    require_triage_current_or_exit(
        state=state,
        plan=_locked_plan_for_guard(locked_plan_access),
        patterns=args.patterns,
        bypass=bool(getattr(args, "force_resolve", False)),
        attest=getattr(args, "attest", "") or "",
        note=getattr(args, "note", "") or "",
    )


def _run_guards(
    state: dict,
    args: argparse.Namespace,
    *,
    plan_access,
    protected_ids: set[str],
    read_only_config: bool = False,
) -> None:
    """Refuse the resolve against the *locked* document, before any mutation."""
    locked_plan_access = _state_plan_access(state, plan_access)
    if args.status == Status.FIXED:
        _refuse_protected_targets(
            state, args, plan_access=locked_plan_access, protected_ids=protected_ids
        )
    _run_queue_order_guard(
        state,
        args,
        locked_plan_access,
        read_only_config=read_only_config,
    )
    if args.status == Status.FIXED:
        _run_triage_guard(state, args, locked_plan_access)


class _ResolveOutcome(NamedTuple):
    """Post-mutation document plus the pre-mutation context needed to render."""

    state: dict
    prev: object
    prev_subjective_scores: dict[str, float]
    all_resolved: list[str]


def _apply_resolve(
    state: dict,
    args: argparse.Namespace,
    *,
    attestation: str | None,
    plan_access,
) -> _ResolveOutcome:
    """Guards, snapshot, and resolve patterns — the locked half of the command."""
    protected_ids = _locked_protected_ids(state, plan_access=plan_access)
    _run_guards(
        state,
        args,
        plan_access=plan_access,
        protected_ids=protected_ids,
        read_only_config=True,
    )

    prev = _previous_score_snapshot(state)
    prev_subjective_scores = {
        str(dim): (coerce_assessment_score(payload) or 0.0)
        for dim, payload in (coerce_mapping(state.get("subjective_assessments"))).items()
        if isinstance(dim, str)
    }
    all_resolved = _resolve_all_patterns(
        state,
        args,
        attestation=attestation,
        plan_access=plan_access,
        protected_ids=protected_ids,
    )
    return _ResolveOutcome(
        state=state,
        prev=prev,
        prev_subjective_scores=prev_subjective_scores,
        all_resolved=all_resolved,
    )


def _refuse_protected_targets(
    state: dict,
    args: argparse.Namespace,
    *,
    plan_access,
    protected_ids: set[str],
) -> None:
    """Refuse a resolve that names a protected review item, before mutation."""
    if not protected_ids:
        return
    locked_plan = _state_plan_access(state, plan_access).plan
    plan = locked_plan if isinstance(locked_plan, dict) else None
    protected_targets = sorted(
        set(
            resolve_ids_from_patterns(
                state, args.patterns, plan=plan, status_filter="all"
            )
        )
        & protected_ids
    )
    if protected_targets:
        raise PlanGateBlockedError(
            "Protected review item(s) cannot be resolved: "
            + ", ".join(protected_targets)
        )


def _refuse_forward_incompatible_state(state: dict, state_file: Path) -> None:
    """Refuse a previewed document written by a newer amussis version."""
    plan = state.get("plan")
    plan_marker = (
        plan.get("_forward_incompatible") if isinstance(plan, dict) else None
    )
    if not (state.get("_forward_incompatible") or plan_marker):
        return
    message, details = forward_incompatible_refusal(state, state_file)
    raise ForwardIncompatibleWriteRefused(message, details=details)


def preflight_real_resolve(
    state: dict,
    args: argparse.Namespace,
) -> None:
    """Run every real-resolve refusal check without writing to disk."""
    attestation = validate_resolve_request(args)
    _refuse_forward_incompatible_state(state, state_path(args))
    preflight_resolve_state(
        state,
        args,
        attestation=attestation,
        run_guards=_run_guards,
        plan_access=load_resolve_plan_access(),
    )


def _rotate_resolve_backup(save_transaction, state_file: Path) -> bool:
    return not (
        save_transaction is not None and save_transaction.rotated_at(state_file)
    )


def _preflight_on_disk_state(
    state_file: Path,
    args: argparse.Namespace,
    attestation: str | None,
    plan_access,
) -> None:
    preview = load_state_preview(state_file)
    _refuse_forward_incompatible_state(preview, state_file)
    preflight_resolve_state(
        preview,
        args,
        attestation=attestation,
        run_guards=_run_guards,
        plan_access=plan_access,
    )


def _execute_resolve_state(
    args: argparse.Namespace,
    attestation: str | None,
    *,
    state_file: Path,
    plan_access,
) -> _ResolveOutcome:
    save_transaction = getattr(args, "plan_save_transaction", None)
    _preflight_on_disk_state(state_file, args, attestation, plan_access)

    def apply_or_refuse(state: dict) -> _ResolveOutcome:
        outcome = _apply_resolve(
            state,
            args,
            attestation=attestation,
            plan_access=plan_access,
        )
        if not outcome.all_resolved:
            raise UsageError(no_match_message(args))
        return outcome

    return mutate_state_or_exit(
        apply_or_refuse,
        state_file,
        rotate_backup=_rotate_resolve_backup(save_transaction, state_file),
        preview_loader=load_state_preview_for_mutation,
    )


def _emit_after_commit(
    args: argparse.Namespace,
    *,
    outcome: _ResolveOutcome,
    plan: dict | None,
    cluster_ctx,
    attestation: str | None,
) -> None:
    mid_cluster = _mid_cluster_context(cluster_ctx)
    _emit_resolve_summary(
        args,
        state=outcome.state,
        prev=outcome.prev,
        plan=plan,
        mid_cluster=mid_cluster,
        all_resolved=outcome.all_resolved,
        prev_subjective_scores=outcome.prev_subjective_scores,
    )
    _emit_resolve_completion(
        args,
        state=outcome.state,
        prev=outcome.prev,
        plan=plan,
        cluster_ctx=cluster_ctx,
        mid_cluster=mid_cluster,
        all_resolved=outcome.all_resolved,
        attestation=attestation,
    )


def mutate_state_and_plan_or_exit(
    fn,
    state_file: Path | None,
    *,
    rotate_backup: bool = True,
    preview_loader=None,
):
    from amussis.state_io import mutate_state_and_plan

    try:
        return mutate_state_and_plan(
            fn,
            state_file,
            rotate_backup=rotate_backup,
            preview_loader=preview_loader,
        )
    except LockTimeoutError:
        raise
    except OSError as exc:
        raise CommandError(f"could not save state: {exc}") from exc


def cmd_resolve(args: argparse.Namespace) -> None:
    """Resolve issue(s) matching one or more patterns."""
    attestation = validate_resolve_request(args)
    state_file = state_path(args)
    plan_access = load_resolve_plan_access()
    outcome = _execute_resolve_state(
        args, attestation, state_file=state_file, plan_access=plan_access
    )
    state = outcome.state
    plan, cluster_ctx = update_living_plan_after_resolve(
        args=args,
        all_resolved=outcome.all_resolved,
        attestation=attestation,
        state=state,
        state_file=state_file,
        save_transaction=getattr(args, "plan_save_transaction", None),
    )
    _emit_after_commit(
        args,
        outcome=outcome,
        plan=plan,
        cluster_ctx=cluster_ctx,
        attestation=attestation,
    )


def _preflight_atomic(
    preview: dict,
    args: argparse.Namespace,
    before_real: Callable[[dict, dict], Callable[[], None]],
) -> None:
    """Preflight the real half without mutating *preview*.

    ``before_real`` mutates the synthetic plan in place and real resolve
    execution loads the state before applying that mutation, so the
    preflight copy mirrors that order.
    """
    simulated = copy.deepcopy(preview)
    embedded = simulated.get("plan")
    simulated_plan = embedded if isinstance(embedded, dict) else {}
    simulated["plan"] = simulated_plan
    before_real(simulated, simulated_plan)
    preflight_real_resolve(simulated, args)


def cmd_resolve_atomic(
    args: argparse.Namespace,
    *,
    before_real: Callable[[dict, dict], Callable[[], None]],
) -> None:
    """Resolve the synthetic and real halves in one state+plan transaction."""
    attestation = validate_resolve_request(args)
    state_file = state_path(args)
    preview = load_state_preview(state_file)
    _refuse_forward_incompatible_state(preview, state_file)
    _preflight_atomic(preview, args, before_real)

    def apply_atomic(state: dict, plan: dict) -> tuple:
        _refuse_forward_incompatible_state(state, state_file)
        after_commit = before_real(state, plan)
        outcome = _apply_resolve(
            state,
            args,
            attestation=attestation,
            plan_access=load_resolve_plan_access(),
        )
        if not outcome.all_resolved:
            raise UsageError(no_match_message(args))
        mutation = mutate_living_plan_in_memory(
            plan,
            args=args,
            all_resolved=outcome.all_resolved,
            attestation=attestation,
            state=state,
            state_file=state_file,
        )
        return outcome, after_commit, mutation

    outcome, after_commit, mutation = mutate_state_and_plan_or_exit(
        apply_atomic,
        state_file,
        rotate_backup=True,
        preview_loader=load_state_preview_for_mutation,
    )
    after_commit()
    emit_living_plan_after_commit(
        mutation,
        plan=outcome.state["plan"],
        state=outcome.state,
        all_resolved=outcome.all_resolved,
        emit_steps=True,
        emit_purge=True,
    )
    _emit_after_commit(
        args,
        outcome=outcome,
        plan=outcome.state["plan"],
        cluster_ctx=mutation.ctx,
        attestation=attestation,
    )


__all__ = [
    "_check_queue_order_guard",
    "_refuse_protected_targets",
    "cmd_resolve",
    "cmd_resolve_atomic",
    "preflight_real_resolve",
]
