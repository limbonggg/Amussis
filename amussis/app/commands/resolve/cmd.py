"""Resolve command handlers."""

from __future__ import annotations

import argparse
from typing import NamedTuple

from amussis.base.coercions import coerce_mapping
from amussis.engine._state.schema import work_items_of
import amussis.intelligence.narrative.core as narrative_mod
from amussis.app.commands.helpers.attestation import (
    show_note_length_requirement,
    validate_note_length,
)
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
from amussis.engine._state.resolution import coerce_assessment_score
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns

from .apply import _resolve_all_patterns, _write_resolve_query_entry
from .living_plan import update_living_plan_after_resolve
from .messages import no_match_message, print_fixed_next_user_message
from .plan_load import load_resolve_plan_access
from .queue_guard import _check_queue_order_guard
from .render import (
    _print_next_command,
    _print_resolve_summary,
    _print_subjective_reset_hint,
    render_commit_guidance,
)
from .selection import (
    ResolveQueryContext,
    _previous_score_snapshot,
    _validate_resolve_inputs,
)


def _validate_fixed_note(args: argparse.Namespace) -> bool:
    if args.status != "fixed":
        return True
    note = getattr(args, "note", None)
    if validate_note_length(note):
        return True
    show_note_length_requirement(note)
    return False


def _run_guards(
    state: dict,
    args: argparse.Namespace,
    *,
    plan_access,
) -> None:
    """Refuse the resolve against the *locked* document, before any mutation.

    Both refusals raise rather than returning ``None``: a caller that gets
    ``None`` back has no way to tell "nothing to do" from "refused", and the
    bare ``return`` this used to have exited 0 on both. A short note is a usage
    error (``2``); a queue-order guard is a gate refusal (``3``).

    The guards read the document the write door just loaded under the lock, so
    they cannot approve a queue head that a concurrent command already changed.
    """
    if args.status == "fixed":
        _refuse_protected_targets(state, args, plan_access=plan_access)
    if not getattr(args, "force_resolve", False):
        if _check_queue_order_guard(
            state,
            args.patterns,
            args.status,
            plan_access=plan_access,
        ):
            raise PlanGateBlockedError(
                "Queue order guard refused the resolve; clear the queue head first."
            )

    if args.status == "fixed":
        require_triage_current_or_exit(
            state=state,
            plan=plan_access.plan if isinstance(plan_access.plan, dict) and not plan_access.degraded else None,
            patterns=args.patterns,
            bypass=bool(getattr(args, "force_resolve", False)),
            attest=getattr(args, "attest", "") or "",
        )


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
    """Guards, snapshot, and resolve patterns — the locked half of the command.

    ``mutate_state`` persists the document it hands us, so everything here
    mutates ``state`` in place. Rendering runs afterwards against this object,
    which is the document that actually reached disk.
    """
    _run_guards(state, args, plan_access=plan_access)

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
            f"{protection_refusal_detail(exc.detail)}"
        )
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
        # The message travels on the exception: stdout carries nothing for a
        # plain refusal, and `plan resolve` already prints its own red line.
        raise PlanGateBlockedError(
            "Protected review item(s) cannot be resolved: "
            + ", ".join(protected_targets)
        )


def cmd_resolve(args: argparse.Namespace) -> None:
    """Resolve issue(s) matching one or more patterns."""
    attestation = getattr(args, "attest", None)
    _validate_resolve_inputs(args, attestation)
    if not _validate_fixed_note(args):
        raise CommandError(
            "--status fixed requires --note describing the fix.",
            exit_code=EXIT_USAGE,
        )

    state_file = state_path(args)
    plan_access = load_resolve_plan_access()
    outcome = mutate_state_or_exit(
        lambda state: _apply_resolve(
            state,
            args,
            attestation=attestation,
            plan_access=plan_access,
        ),
        state_file,
    )
    if not outcome.all_resolved:
        # Fail loudly, like `plan skip` (#674): a zero-match resolve used to
        # print a warning and exit 0, so a script driving a fix loop could not
        # tell "resolved it" from "your pattern matched nothing" and would keep
        # the finding open while reporting success. An unknown pattern is exit 2
        # (reference/cli.md#exit-codes) -- fix the pattern and retry.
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
                == "auto_resolved"
            )
        )
        if args.status == "fixed"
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

    next_command = _print_next_command(state)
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


__all__ = ["_check_queue_order_guard", "_refuse_protected_targets", "cmd_resolve"]
