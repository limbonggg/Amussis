"""Resolve command handlers."""

from __future__ import annotations

import argparse
from typing import NamedTuple

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.state_io import work_items_of
import amussis.intelligence.narrative.core as narrative_mod
from amussis.app.commands.helpers.guardrails import require_triage_current_or_exit
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.state_persistence import mutate_state_or_exit
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.app.commands.helpers.state import state_path
from amussis.base.exception_sets import (
    CommandError,
    EXIT_USAGE,
    PlanGateBlockedError,
    UsageError,
)
from amussis.base.output.terminal import colorize
from amussis.engine.state_api import (
    FORBIDDEN_CALLER_EVIDENCE_FIELDS,
    coerce_assessment_score,
    normalize_operator_verdict,
    normalize_resolution_status,
    normalize_verdict_reason,
)
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns

from .apply import _resolve_all_patterns, _write_resolve_query_entry
from .living_plan import update_living_plan_after_resolve
from .messages import no_match_message, print_fixed_next_user_message
from .plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
    load_resolve_plan_access,
)
from .queue_guard import _check_queue_order_guard
from .render import (
    _print_next_command,
    _print_resolve_summary,
    _print_subjective_reset_hint,
    render_commit_guidance,
)
from .selection import (
    ResolveOutcome,
    ResolveQueryContext,
    _previous_score_snapshot,
    _validate_resolve_inputs,
)


def _validate_verdict_inputs(args: argparse.Namespace) -> None:
    """Fail closed on caller-stamped evidence and untyped verdicts.

    A namespace carrying reconciliation-only fields is an injection
    attempt, not input. When the typed verdict pair is present both
    halves must be exact tokens (normalized in place so every later
    reader sees canonical values); otherwise the legacy ``status``
    still passes the one state-boundary normalization, which rejects
    merger-owned and unrecognized statuses before any state loads.
    """
    injected = sorted(
        field
        for field in FORBIDDEN_CALLER_EVIDENCE_FIELDS
        if getattr(args, field, None) is not None
    )
    if injected:
        raise UsageError(
            "Caller-supplied reconciliation evidence is not accepted: "
            + ", ".join(injected)
            + ". Only a covering scan may write those fields."
        )
    verdict_raw = getattr(args, "verdict", None)
    reason_raw = getattr(args, "verdict_reason", None)
    try:
        if verdict_raw is not None or reason_raw is not None:
            verdict = normalize_operator_verdict(verdict_raw)
            reason = normalize_verdict_reason(reason_raw)
            args.verdict = verdict
            args.verdict_reason = reason
            args.status = verdict
        else:
            args.status = normalize_resolution_status(
                getattr(args, "status", Status.FIXED)
            )
    except ValueError as exc:
        raise UsageError(str(exc)) from exc


def _validate_fixed_note(args: argparse.Namespace) -> bool:
    """A ``fixed`` resolve needs a non-empty operator note (presence only)."""
    if args.status != Status.FIXED:
        return True
    note = getattr(args, "note", None)
    return bool(isinstance(note, str) and note.strip())


def _run_guards(
    state: dict,
    args: argparse.Namespace,
    *,
    plan_access,
    bypass_events: list[str] | None = None,
) -> None:
    """Refuse the resolve against the *locked* document, before any mutation.

    Both refusals raise rather than returning ``None``: a caller that gets
    ``None`` back has no way to tell "nothing to do" from "refused", and the
    bare ``return`` this used to have exited 0 on both. A short note is a usage
    error (``2``); a queue-order guard is a gate refusal (``3``).

    The guards read the document the write door just loaded under the lock, so
    they cannot approve a queue head that a concurrent command already changed.
    A gate that ``--force-resolve`` steps over is recorded in *bypass_events*
    instead of refusing.
    """
    if args.status == Status.FIXED:
        _refuse_protected_targets(state, args, plan_access=plan_access)
    force = bool(getattr(args, "force_resolve", False))
    remedies: list[str] = []
    out_of_order = _check_queue_order_guard(
        state,
        args.patterns,
        args.status,
        plan_access=plan_access,
        announce=not force,
        remedy_out=remedies,
    )
    if out_of_order and not force:
        raise PlanGateBlockedError(
            "Queue order guard refused the resolve; clear the queue head first.",
            details={"gate": "queue_order", "remedy": "".join(remedies).strip()},
        )
    if out_of_order:
        bypass_events.append("queue_order")

    if args.status == Status.FIXED:
        require_triage_current_or_exit(
            state=state,
            plan=plan_access.plan if isinstance(plan_access.plan, dict) and not plan_access.degraded else None,
            patterns=args.patterns,
            bypass=bool(getattr(args, "force_resolve", False)),
            attest=getattr(args, "attest", "") or "",
            note=getattr(args, "note", "") or "",
            bypass_events=bypass_events,
        )


def preflight_resolve_guards(
    state: dict,
    *,
    patterns: list[str],
    status: str,
    plan: dict,
    force_resolve: bool,
    attest: str,
    note: str,
) -> None:
    """Raise when the resolve guards would refuse, mutating nothing.

    ``plan resolve`` runs this for the real half of a mixed batch before it
    commits the synthetic half, against a plan copy that already carries the
    synthetic purge, so a refusal leaves the project byte-identical.
    """
    _run_guards(
        state,
        argparse.Namespace(
            status=status,
            patterns=patterns,
            force_resolve=force_resolve,
            attest=attest,
            note=note,
        ),
        plan_access=ResolvePlanAccess(
            plan=plan,
            degraded=False,
            error_kind=None,
            warning_state=DegradedPlanWarningState(),
        ),
        bypass_events=[],
    )


class _AppliedResolve(NamedTuple):
    """Post-mutation document plus the pre-mutation context needed to render."""

    state: dict
    prev: object
    prev_subjective_scores: dict[str, float]
    all_resolved: list[str]
    bypassed_gates: list[str]


def _apply_resolve(
    state: dict,
    args: argparse.Namespace,
    *,
    attestation: str | None,
    plan_access,
) -> _AppliedResolve:
    """Guards, snapshot, and resolve patterns — the locked half of the command.

    ``mutate_state`` persists the document it hands us, so everything here
    mutates ``state`` in place. Rendering runs afterwards against this object,
    which is the document that actually reached disk.
    """
    bypassed_gates: list[str] = []
    _run_guards(
        state, args, plan_access=plan_access, bypass_events=bypassed_gates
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
    )
    return _AppliedResolve(
        state=state,
        prev=prev,
        prev_subjective_scores=prev_subjective_scores,
        all_resolved=all_resolved,
        bypassed_gates=bypassed_gates,
    )


def _refuse_protected_targets(
    state: dict,
    args: argparse.Namespace,
    *,
    plan_access,
) -> None:
    """Refuse a resolve that names a protected review item, before mutation.

    ``plan resolve`` refuses the same set at the gate (exit 3) rather than
    silently dropping the protected id and reporting the rest as success.
    ``_resolve_all_patterns`` still skips protected ids, so the guard here is
    what makes the batch all-or-nothing and names the held ids.
    """
    plan = plan_access.plan if isinstance(plan_access.plan, dict) else None
    try:
        protected = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Protected review holds are unreadable; nothing was resolved. "
            f"{protection_refusal_detail(exc.detail)}",
            details={"gate": "protected_review"},
        ) from exc
    if not protected:
        return
    protected_targets = sorted(
        set(
            resolve_ids_from_patterns(
                state, args.patterns, plan=plan, status_filter="all"
            )
        )
        & protected
    )
    if protected_targets:
        raise PlanGateBlockedError(
            "Protected review item(s) cannot be resolved: "
            + ", ".join(protected_targets),
            details={"gate": "protected_review"},
        )


def resolve_with_outcome(args: argparse.Namespace) -> ResolveOutcome:
    """Resolve issue(s) and return the actual mutation outcome.

    ``plan resolve`` attaches ``args.plan_save_transaction`` when its
    synthetic half already saved the plan in this invocation; the living-plan
    save then joins that transaction instead of rotating ``.bak`` again.
    """
    _validate_verdict_inputs(args)
    attestation = getattr(args, "attest", None)
    _validate_resolve_inputs(args, attestation)
    if not _validate_fixed_note(args):
        raise CommandError(
            "--status fixed requires --note describing the fix.",
            exit_code=EXIT_USAGE,
        )

    state_file = state_path(args)
    plan_access = load_resolve_plan_access()
    save_transaction = getattr(args, "plan_save_transaction", None)
    outcome = mutate_state_or_exit(
        lambda state: _apply_resolve(
            state,
            args,
            attestation=attestation,
            plan_access=plan_access,
        ),
        state_file,
        rotate_backup=not (
            save_transaction is not None
            and save_transaction.rotated_at(state_file)
        ),
    )
    if not outcome.all_resolved:
        raise UsageError(no_match_message(args))

    state = outcome.state
    prev = outcome.prev
    prev_subjective_scores = outcome.prev_subjective_scores
    all_resolved = outcome.all_resolved

    plan, cluster_ctx = update_living_plan_after_resolve(
        args=args,
        all_resolved=all_resolved,
        attestation=attestation,
        state=state,
        state_file=state_file,
        save_transaction=getattr(args, "plan_save_transaction", None),
    )
    mid_cluster = (
        cluster_ctx.cluster_name is not None and not cluster_ctx.cluster_completed
    )

    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    reattributed_count = (
        sum(
            1
            for issue_id in all_resolved
            if (
                coerce_mapping(work_items.get(issue_id, {}).get("resolution_attestation"))
                .get("previous_status")
                == Status.AUTO_RESOLVED
            )
        )
        if args.status == Status.FIXED
        else 0
    )
    _print_resolve_summary(
        status=args.status,
        all_resolved=all_resolved,
        reattributed_count=reattributed_count,
    )
    show_score_with_plan_context(state, prev)
    if not mid_cluster:
        render_commit_guidance(state, plan, all_resolved, args.status)
    _print_subjective_reset_hint(
        args=args,
        state=state,
        all_resolved=all_resolved,
        prev_subjective_scores=prev_subjective_scores,
    )

    lang = resolve_lang(args)
    lang_name = lang.name if lang else None
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=lang_name, command="resolve"),
    )
    if narrative.get("milestone"):
        print(colorize(f"  → {narrative['milestone']}", "green"))

    next_command = _print_next_command(state, plan) or "amussis next"
    _write_resolve_query_entry(
        ResolveQueryContext(
            patterns=args.patterns,
            status=args.status,
            resolved=all_resolved,
            next_command=next_command,
            prev_overall=prev.overall,
            prev_objective=prev.objective,
            prev_strict=prev.strict,
            prev_verified=prev.verified,
            attestation=attestation,
            narrative=narrative,
            state=state,
        )
    )
    print_fixed_next_user_message(
        args=args,
        plan=plan,
        next_command=next_command,
        mid_cluster=mid_cluster,
        cluster_ctx=cluster_ctx,
    )
    return ResolveOutcome(
        resolved=tuple(all_resolved),
        next_command=next_command,
        bypassed_gates=tuple(dict.fromkeys(outcome.bypassed_gates)),
    )


def cmd_resolve(args: argparse.Namespace) -> None:
    """Resolve issue(s) matching one or more patterns."""
    resolve_with_outcome(args)


__all__ = [
    "_check_queue_order_guard",
    "_refuse_protected_targets",
    "cmd_resolve",
    "preflight_resolve_guards",
    "resolve_with_outcome",
]
